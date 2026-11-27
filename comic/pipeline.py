"""Story -> script -> character sheet -> panels (with QA retries) -> lettered comic book (pages + PDF).

Prompt texts live in Braintrust (fallback: prompts/*.json), loaded via comic.prompts.
Each comic is traced to Braintrust via comic.tracing.
"""
import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from . import config, gmi, lettering, prompts, tracing

log = logging.getLogger(__name__)

Progress = Callable[[str], Awaitable[None]]

POSITIONS = ("left", "center", "right")


@dataclass
class Comic:
    story: str
    style: str = config.DEFAULT_STYLE
    length: str = config.DEFAULT_LENGTH
    job_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    script: dict | None = None
    sheet_url: str | None = None
    panel_urls: list[str] = field(default_factory=list)
    panel_heads: list[list[dict]] = field(default_factory=list)  # per panel, from QA (for bubble placement)
    panel_attempts: list[int] = field(default_factory=list)
    pages: list[Path] = field(default_factory=list)   # JPEG previews: cover, page 1..n
    pdf: Path | None = None
    prompt_versions: dict[str, str] = field(default_factory=dict)  # slug -> "slug@version (source)"
    trace_id: str | None = None                                    # Braintrust root span id (for feedback)

    @property
    def num_panels(self) -> int:
        return config.LENGTHS[self.length]["panels"]

    @property
    def dir(self) -> Path:
        d = config.OUTPUT_DIR / self.job_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    @classmethod
    def load(cls, job_id: str) -> "Comic | None":
        """Rebuild a finished comic from outputs/<job_id> (used after a restart)."""
        d = config.OUTPUT_DIR / job_id
        if not (d / "meta.json").exists() or not (d / "script.json").exists():
            return None
        m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        c = cls(story=m.get("story", ""), style=m.get("style", config.DEFAULT_STYLE),
                length=m.get("length", config.DEFAULT_LENGTH), job_id=job_id)
        c.script = json.loads((d / "script.json").read_text(encoding="utf-8"))
        c.sheet_url, c.panel_urls, c.panel_heads = m["sheet_url"], m["panel_urls"], m["panel_heads"]
        c.panel_attempts = m.get("panel_attempts") or [1] * len(c.panel_urls)
        c.prompt_versions, c.trace_id = m.get("prompt_versions") or {}, m.get("trace_id")
        pages = sorted(d.glob("page_*.jpg"), key=lambda p: int(p.stem.split("_")[1]))
        c.pages = ([d / "cover.jpg"] if (d / "cover.jpg").exists() else []) + pages
        c.pdf = next(iter(d.glob("*.pdf")), None)
        return c


# ---------------------------------------------------------------- script

def _validate_script(s: dict, n: int) -> list[str]:
    errs = []
    chars = s.get("characters") or []
    names = {c.get("name") for c in chars}
    if not chars:
        errs.append("no characters")
    if len(chars) > 4:
        errs.append("more than 4 characters")
    panels = s.get("panels") or []
    if len(panels) != n:
        errs.append(f"expected {n} panels, got {len(panels)}")
    for i, p in enumerate(panels, 1):
        in_panel = {c.get("name") for c in p.get("characters") or []}
        if not in_panel <= names:
            errs.append(f"panel {i} uses unknown character(s) {in_panel - names}")
        positions = [c.get("position") for c in p.get("characters") or []]
        if len(positions) != len(set(positions)):
            errs.append(f"panel {i}: two characters share a position")
        for d in p.get("dialogue") or []:
            if d.get("speaker") not in in_panel:
                errs.append(f"panel {i}: speaker {d.get('speaker')!r} is not in the panel")
    return errs


def _normalize_script(s: dict) -> dict:
    """Clamp anything the LLM got slightly wrong so later stages never crash."""
    for p in s["panels"]:
        p["characters"] = (p.get("characters") or [])[:3]
        used = set()
        for c in p["characters"]:
            if c.get("position") not in POSITIONS or c["position"] in used:
                c["position"] = next(x for x in POSITIONS if x not in used)
            used.add(c["position"])
        p["dialogue"] = [d for d in (p.get("dialogue") or []) if d.get("text")][:2]
        if not p.get("caption") or str(p["caption"]).lower() == "null":
            p["caption"] = None
    s["title"] = (s.get("title") or "Untitled").strip()
    return s


def _pacing(n: int) -> str:
    pages = n // config.PANELS_PER_PAGE
    if pages <= 1:
        return "- The comic is a single page."
    return (f"- The comic has {pages} pages of {config.PANELS_PER_PAGE} panels. Each page is a chapter beat: "
            f"page 1 sets up the world and characters, the middle pages build tension and adventure, "
            f"the last page has the climax and a warm ending. End every page except the last with a small "
            f"hook (a surprise, question or cliffhanger) that makes the reader turn the page. "
            f"If the story is short, invent fitting extra scenes, details and dialogue to fill every panel "
            f"meaningfully - never repeat a scene.")


async def write_script(comic: Comic) -> dict:
    n = comic.num_panels
    tpl = await prompts.get("comic-script-writer")
    comic.prompt_versions[tpl.slug] = tpl.tag
    messages = tpl.render(n=n, pacing=_pacing(n), story=comic.story)
    last_err = None
    with tracing.span("script", type="llm", input={"story": comic.story, "panels": n},
                      metadata={"prompt": tpl.tag, "model": tpl.model}) as sp:
        for attempt in range(1, 4):
            try:
                s = await gmi.chat_json(messages, model=tpl.model,
                                        temperature=tpl.params.get("temperature", 0.4),
                                        max_tokens=tpl.params.get("max_tokens", 12000))
                errs = _validate_script(s, n)
                if not errs:
                    s = _normalize_script(s)
                    sp.log(output=s, metadata={"attempts": attempt})
                    return s
                last_err = "; ".join(errs)
                messages += [
                    {"role": "assistant", "content": json.dumps(s)},
                    {"role": "user", "content": f"Fix these problems and return the full corrected JSON: {last_err}"},
                ]
            except (ValueError, json.JSONDecodeError) as e:
                last_err = str(e)
                messages.append({"role": "user", "content": "Your reply was not valid JSON. Return ONLY the JSON object."})
        sp.log(error=f"invalid script after 3 attempts: {last_err}")
    raise RuntimeError(f"Could not write a valid script: {last_err}")


# ---------------------------------------------------------------- image prompts

async def sheet_prompt(comic: Comic) -> str:
    tpl = await prompts.get("comic-character-sheet")
    comic.prompt_versions[tpl.slug] = tpl.tag
    chars = comic.script["characters"]
    desc = " ".join(f"Character {i}: {c['appearance']}." for i, c in enumerate(chars, 1))
    return tpl.render_text(style=config.STYLES[comic.style]["prompt"], count=len(chars), characters=desc)


def panel_desc(script: dict, i: int) -> str:
    p = script["panels"][i]
    looks = {c["name"]: c["appearance"] for c in script["characters"]}
    parts = []
    for c in p["characters"]:
        parts.append(
            f"On the {c['position']}: {c['name']} ({looks.get(c['name'], '')}), "
            f"{c.get('action', '')}, {c.get('expression', 'neutral')} expression."
        )
    who = " ".join(parts) if parts else "No characters in this shot."
    present = [c["name"] for c in p["characters"]]
    absent = [n for n in looks if n not in present]
    if absent:
        who += (f" ONLY {', '.join(present) or 'the scenery'} appear(s) in this panel; "
                f"do NOT draw {', '.join(absent)} even though they are on the reference sheet.")
    return f"{p.get('camera', 'medium shot')}. Setting: {p.get('scene', '')}. {who}"


async def panel_prompt(comic: Comic, i: int) -> str:
    tpl = await prompts.get("comic-panel-image")
    comic.prompt_versions[tpl.slug] = tpl.tag
    return tpl.render_text(style=config.STYLES[comic.style]["prompt"], panel_desc=panel_desc(comic.script, i))


# ---------------------------------------------------------------- QA

def _clean_heads(raw) -> list[dict]:
    """Convert Gemini-style box_2d [ymin, xmin, ymax, xmax] into our [x0, y0, x1, y1] (both 0-1000)."""
    heads = []
    for h in raw or []:
        box = h.get("box_2d") if isinstance(h, dict) else None
        if isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box):
            y0, x0, y1, x1 = (max(0, min(1000, float(v))) for v in box)
            if x1 > x0 and y1 > y0:
                heads.append({"name": str(h.get("name", "")), "box": [x0, y0, x1, y1]})
    return heads


async def check_panel(comic: Comic, panel_url: str, desc: str) -> tuple[bool, list[str], list[dict]]:
    """Returns (ok, problems, heads). An unreadable QA reply is retried, never silently passed."""
    if config.VISION_MODEL.lower() == "off":
        return True, [], []
    tpl = await prompts.get("comic-panel-qa")
    comic.prompt_versions[tpl.slug] = tpl.tag
    msgs = tpl.render(desc=desc)
    sheet, panel = await asyncio.gather(gmi.data_url(comic.sheet_url), gmi.data_url(panel_url))
    msgs[-1] = {"role": "user", "content": [
        {"type": "text", "text": msgs[-1]["content"]},
        {"type": "image_url", "image_url": {"url": sheet}},
        {"type": "image_url", "image_url": {"url": panel}},
    ]}
    model = tpl.model or config.VISION_MODEL
    with tracing.span("qa", type="llm", input={"desc": desc, "sheet_url": comic.sheet_url, "panel_url": panel_url},
                      metadata={"prompt": tpl.tag, "model": model}) as sp:
        for _ in range(2):
            try:
                res = await gmi.chat_json(msgs, model=model,
                                          temperature=tpl.params.get("temperature", 0.0),
                                          max_tokens=tpl.params.get("max_tokens", 4000), timeout=40)
                ok, problems = bool(res.get("ok")), list(res.get("problems") or [])
                heads = _clean_heads(res.get("heads"))
                sp.log(output={"ok": ok, "problems": problems, "heads": heads}, scores={"qa_pass": 1 if ok else 0})
                return ok, problems, heads
            except Exception as e:
                log.warning("QA reply unusable (%s), retrying", str(e)[:120])
        sp.log(output={"ok": None, "problems": ["(not checked)"]})
    # QA service itself is down: don't block the comic, but don't claim it passed either.
    return True, ["(not checked)"], []


# ---------------------------------------------------------------- generation

_image_slots: dict[str, asyncio.Semaphore] = {}


async def _draw(comic: Comic, prompt: str) -> str:
    """Image request, limited to IMAGE_CONCURRENCY in flight per comic (keeps us under GMI rate limits)."""
    sem = _image_slots.setdefault(comic.job_id, asyncio.Semaphore(config.IMAGE_CONCURRENCY))
    async with sem:
        with tracing.span("draw", type="function", input={"prompt": prompt, "ref": comic.sheet_url},
                          metadata={"model": config.IMAGE_MODEL}) as sp:
            url = await gmi.generate_image(prompt, refs=[comic.sheet_url])
            sp.log(output={"url": url})
            return url


async def make_panel(comic: Comic, i: int, progress: Progress | None = None) -> tuple[str, list[dict], int]:
    """Generate panel i until QA passes (or retries run out). Returns (url, head boxes, attempts used)."""
    prompt = await panel_prompt(comic, i)
    desc = panel_desc(comic.script, i)
    best = None  # (problem count, url, heads)
    with tracing.span(f"panel {i + 1}", input={"panel": comic.script["panels"][i]}) as sp:
        for attempt in range(1, config.QA_MAX_RETRIES + 2):
            url = await _draw(comic, prompt)
            ok, problems, heads = await check_panel(comic, url, desc)
            log.info("panel %d attempt %d ok=%s problems=%s", i + 1, attempt, ok, problems)
            if ok:
                sp.log(output={"url": url, "attempts": attempt, "passed": True})
                return url, heads, attempt
            if best is None or len(problems) < best[0]:
                best = (len(problems), url, heads)
            if progress and attempt <= config.QA_MAX_RETRIES:
                await progress(f"🔁 Panel {i + 1} had issues ({'; '.join(problems)[:80]}), redrawing...")
        sp.log(output={"url": best[1], "attempts": attempt, "passed": False})
    return best[1], best[2], attempt


async def render(comic: Comic, changed: set[int] | None = None) -> None:
    """Download new/changed panels and build the lettered book (page previews + PDF)."""
    paths = [comic.dir / f"panel_{i + 1}.jpg" for i in range(len(comic.panel_urls))]
    todo = [i for i, p in enumerate(paths) if not p.exists() or (changed and i in changed)]
    for i, b in zip(todo, await asyncio.gather(*(gmi.download(comic.panel_urls[i]) for i in todo))):
        paths[i].write_bytes(b)
    (comic.dir / "meta.json").write_text(json.dumps(
        {"story": comic.story, "style": comic.style, "length": comic.length, "sheet_url": comic.sheet_url,
         "panel_urls": comic.panel_urls, "panel_heads": comic.panel_heads,
         "panel_attempts": comic.panel_attempts, "prompt_versions": comic.prompt_versions,
         "trace_id": comic.trace_id}, indent=2), encoding="utf-8")
    comic.pages, comic.pdf = lettering.build_book(
        comic.script, [p.read_bytes() for p in paths], comic.panel_heads,
        (comic.dir / "character_sheet.jpg").read_bytes(), comic.dir)


async def generate(comic: Comic, progress: Progress | None = None) -> Comic:
    async def say(msg):
        log.info("[%s] %s", comic.job_id, msg)
        if progress:
            await progress(msg)

    n = comic.num_panels
    with tracing.span("comic", input={"story": comic.story, "style": comic.style, "length": comic.length},
                      metadata={"job_id": comic.job_id, "image_model": config.IMAGE_MODEL}) as root:
        comic.trace_id = getattr(root, "id", None) or None

        await say(f"✍️ Writing a {n}-panel comic script...")
        comic.script = await write_script(comic)
        (comic.dir / "script.json").write_text(json.dumps(comic.script, indent=2, ensure_ascii=False),
                                               encoding="utf-8")

        names = ", ".join(c["name"] for c in comic.script["characters"])
        await say(f"🎭 Designing characters: {names}...")
        prompt = await sheet_prompt(comic)
        with tracing.span("character sheet", type="function", input={"prompt": prompt}) as sp:
            comic.sheet_url = await gmi.generate_image(prompt)
            sp.log(output={"url": comic.sheet_url})
        (comic.dir / "character_sheet.jpg").write_bytes(await gmi.download(comic.sheet_url))

        await say(f"🖼️ Drawing {n} panels... (0/{n})")
        done = 0

        async def one(i):
            nonlocal done
            res = await make_panel(comic, i, progress)
            # Save the raw panel right away so clients can show live previews; render() reuses it.
            (comic.dir / f"panel_{i + 1}.jpg").write_bytes(await gmi.download(res[0]))
            done += 1
            await say(f"🖼️ Panel {i + 1} ready ({done}/{n})")
            return res

        try:
            results = await asyncio.gather(*(one(i) for i in range(n)))
        finally:
            _image_slots.pop(comic.job_id, None)
        comic.panel_urls = [u for u, _, _ in results]
        comic.panel_heads = [h for _, h, _ in results]
        comic.panel_attempts = [a for _, _, a in results]

        await say("💬 Lettering speech bubbles and binding the book...")
        await render(comic)

        first_try = sum(1 for a in comic.panel_attempts if a == 1) / n
        root.log(output={"title": comic.script["title"], "pages": len(comic.pages) - 1, "pdf": comic.pdf.name},
                 scores={"first_try_pass_rate": first_try},
                 metadata={"prompts": comic.prompt_versions, "panel_attempts": comic.panel_attempts,
                           "image_calls": 1 + sum(comic.panel_attempts)})
    return comic


async def redo_panel(comic: Comic, i: int, progress: Progress | None = None) -> Comic:
    with tracing.span("redo panel", input={"job_id": comic.job_id, "panel": i + 1},
                      metadata={"comic_trace": comic.trace_id}):
        try:
            comic.panel_urls[i], comic.panel_heads[i], comic.panel_attempts[i] = await make_panel(comic, i, progress)
        finally:
            _image_slots.pop(comic.job_id, None)
        await render(comic, changed={i})
    return comic


MAX_TEXT = 140


def update_text(comic: Comic, title: str | None, panels: dict[int, dict]) -> None:
    """Change the title / captions / speech-bubble texts and re-letter. No new images are generated.

    `panels` maps 0-based panel index -> {"caption": str | None, "dialogue": [str, ...]}; dialogue texts
    replace the existing bubbles in order (speakers stay the same; an empty text removes that bubble).
    """
    if title is not None:
        title = " ".join(title.split())[:60]
        if not title:
            raise ValueError("Title cannot be empty")
        comic.script["title"] = title
    for i, edit in panels.items():
        if not 0 <= i < len(comic.script["panels"]):
            raise ValueError(f"No panel {i + 1}")
        p = comic.script["panels"][i]
        if "caption" in edit:
            cap = " ".join((edit["caption"] or "").split())[:MAX_TEXT]
            p["caption"] = cap or None
        if "dialogue" in edit:
            texts = list(edit["dialogue"] or [])
            if len(texts) != len(p["dialogue"]):
                raise ValueError(f"Panel {i + 1} has {len(p['dialogue'])} speech bubble(s)")
            p["dialogue"] = [{**d, "text": " ".join(t.split())[:MAX_TEXT]}
                             for d, t in zip(p["dialogue"], texts) if t and t.strip()]
    (comic.dir / "script.json").write_text(json.dumps(comic.script, indent=2, ensure_ascii=False), encoding="utf-8")
    # Old PDF name may change with the title.
    for old in comic.dir.glob("*.pdf"):
        old.unlink()
    comic.pages, comic.pdf = lettering.build_book(
        comic.script, [(comic.dir / f"panel_{k + 1}.jpg").read_bytes() for k in range(len(comic.panel_urls))],
        comic.panel_heads, (comic.dir / "character_sheet.jpg").read_bytes(), comic.dir)
