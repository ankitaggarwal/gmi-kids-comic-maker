"""ComicCraft internal HTTP API. This service does all the generation work.

Only reachable inside the server's Docker network (no published port). Every endpoint except
/v1/health requires `Authorization: Bearer <token>`, where valid tokens are listed in API_TOKENS
("name:token,..."). The GMI and Braintrust keys live only in this service.

Callers identify the end user with `X-User-Ref` (e.g. the website's anonymous visitor id) and may
pass `X-Client-IP` for per-IP limits. Comics are owned by (client, user_ref). Other users get 404.

    POST /v1/comics                          start a comic           {story, style, length}
    GET  /v1/comics                          the user's comics (newest first)
    GET  /v1/comics/{id}                     status, progress, live panels, script texts, result
    GET  /v1/comics/{id}/files/{name}        cover.jpg, page_N.jpg, panel_N.jpg, character_sheet.jpg, <title>.pdf
    POST /v1/comics/{id}/panels/{n}/redo     redraw one panel
    PUT  /v1/comics/{id}/text                edit title / captions / bubble texts (re-lettered, no image cost)
    POST /v1/comics/{id}/feedback            thumbs up/down          {rating: 0|1, comment?}
    GET  /v1/usage                           panels used/left today
    GET  /v1/health                          liveness (no auth)

Run: uvicorn api:app --host 0.0.0.0 --port 8000
"""
import asyncio
import datetime as dt
import hmac
import logging
import re
import sqlite3
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from comic import config, tracing
from comic.pipeline import Comic, generate, redo_panel, update_text

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("api")

JOB_ID = re.compile(r"^[0-9a-f]{10}$")
FILE_NAME = re.compile(r"^(cover\.jpg|page_\d{1,2}\.jpg|panel_\d{1,2}\.jpg|character_sheet\.jpg|[\w\- ']{1,80}\.pdf)$")
USER_REF = re.compile(r"^[\w\-.:]{1,100}$")


# ---------------------------------------------------------------- auth & identity

@dataclass
class Caller:
    client: str
    user: str          # "<client>:<user_ref>", the owner key
    ip: str | None


def caller(authorization: str = Header(default=""), x_user_ref: str = Header(default=""),
           x_client_ip: str = Header(default="")) -> Caller:
    scheme, _, token = authorization.partition(" ")
    client = None
    if scheme.lower() == "bearer" and token:
        for valid, name in config.API_TOKENS.items():
            if hmac.compare_digest(valid.encode(), token.encode()):
                client = name
    if client is None:
        raise HTTPException(401, "Invalid or missing API token", headers={"WWW-Authenticate": "Bearer"})
    if not USER_REF.match(x_user_ref):
        raise HTTPException(400, "Missing or invalid X-User-Ref header")
    ip = x_client_ip.strip()[:64] or None
    return Caller(client, f"{client}:{x_user_ref}", ip)


# ---------------------------------------------------------------- storage (SQLite, survives restarts)

class Store:
    def __init__(self):
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(config.DATA_DIR / "usage.db", check_same_thread=False)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS usage (day TEXT, user_ref TEXT, panels INTEGER, PRIMARY KEY (day, user_ref));
            CREATE TABLE IF NOT EXISTS comics (job_id TEXT PRIMARY KEY, owner TEXT, created REAL, title TEXT,
                                               style TEXT, length TEXT, status TEXT);
            CREATE INDEX IF NOT EXISTS comics_owner ON comics (owner, created);
        """)
        self.db.commit()

    # usage ------------------------------------------------------------
    @staticmethod
    def _today() -> str:
        return dt.datetime.now(dt.timezone.utc).date().isoformat()

    def used(self, key: str) -> int:
        row = self.db.execute("SELECT panels FROM usage WHERE day=? AND user_ref=?", (self._today(), key)).fetchone()
        return row[0] if row else 0

    def used_total(self) -> int:
        return self.db.execute("SELECT COALESCE(SUM(panels), 0) FROM usage WHERE day=? AND user_ref NOT LIKE 'ip:%'",
                               (self._today(),)).fetchone()[0]

    def add(self, key: str, panels: int):
        self.db.execute("INSERT INTO usage VALUES (?, ?, ?) ON CONFLICT(day, user_ref) "
                        "DO UPDATE SET panels = panels + excluded.panels", (self._today(), key, panels))
        self.db.commit()

    def reserve(self, who: Caller, panels: int):
        if self.used_total() + panels > config.GLOBAL_DAILY_PANEL_LIMIT:
            raise HTTPException(429, "The comic studio has reached today's capacity. Please try again tomorrow!")
        mine = self.used(who.user)
        if mine + panels > config.DAILY_PANEL_LIMIT:
            left = max(0, config.DAILY_PANEL_LIMIT - mine)
            raise HTTPException(429, f"Daily limit reached ({left} panels left today). "
                                     f"Try a shorter comic or come back tomorrow!")
        if who.ip and self.used(f"ip:{who.ip}") + panels > config.IP_DAILY_PANEL_LIMIT:
            raise HTTPException(429, "Too many comics from your network today. Please come back tomorrow!")
        self.add(who.user, panels)
        if who.ip:
            self.add(f"ip:{who.ip}", panels)

    def refund(self, who: Caller, panels: int):
        self.add(who.user, -panels)
        if who.ip:
            self.add(f"ip:{who.ip}", -panels)

    # comics -----------------------------------------------------------
    def save_comic(self, c: Comic, owner: str, status: str):
        title = c.script["title"] if c.script else None
        self.db.execute("INSERT INTO comics VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(job_id) DO UPDATE SET "
                        "title=COALESCE(excluded.title, title), status=excluded.status",
                        (c.job_id, owner, time.time(), title, c.style, c.length, status))
        self.db.commit()

    def owner_of(self, job_id: str) -> str | None:
        row = self.db.execute("SELECT owner FROM comics WHERE job_id=?", (job_id,)).fetchone()
        return row[0] if row else None

    def list_comics(self, owner: str, limit: int = 60) -> list[dict]:
        rows = self.db.execute("SELECT job_id, created, title, style, length, status FROM comics "
                               "WHERE owner=? ORDER BY created DESC LIMIT ?", (owner, limit)).fetchall()
        return [dict(zip(("id", "created", "title", "style", "length", "status"), r)) for r in rows]


store: Store | None = None


# ---------------------------------------------------------------- jobs

@dataclass
class Job:
    comic: Comic
    owner: str
    status: str = "queued"          # queued | running | done | failed
    progress: list[str] = field(default_factory=list)
    error: str | None = None


JOBS: dict[str, Job] = {}
ACTIVE_USERS: set[str] = set()
_slots: asyncio.Semaphore | None = None


def view(job: Job) -> dict:
    c = job.comic
    d = c.dir
    out = {"id": c.job_id, "status": job.status, "progress": job.progress, "error": job.error,
           "story": c.story, "style": c.style, "length": c.length, "panels": c.num_panels,
           "sheet_ready": (d / "character_sheet.jpg").exists(),
           "panels_ready": [i for i in range(1, c.num_panels + 1) if (d / f"panel_{i}.jpg").exists()]}
    if c.script:
        out["title"] = c.script["title"]
        out["script"] = [{"caption": p.get("caption"),
                          "dialogue": [{"speaker": x["speaker"], "text": x["text"]} for x in p.get("dialogue") or []]}
                         for p in c.script["panels"]]
    if job.status == "done":
        out["result"] = {"title": c.script["title"], "pages": [p.name for p in c.pages],
                         "pdf": c.pdf.name if c.pdf else None, "panel_attempts": c.panel_attempts,
                         "version": int(max((p.stat().st_mtime for p in c.pages if p.exists()), default=0))}
    return out


def get_job(job_id: str, who: Caller) -> Job:
    if not JOB_ID.match(job_id):
        raise HTTPException(404, "Comic not found")
    job = JOBS.get(job_id)
    if job is None:
        owner = store.owner_of(job_id)
        comic = Comic.load(job_id) if owner else None
        if comic is None:
            raise HTTPException(404, "Comic not found")
        job = JOBS[job_id] = Job(comic=comic, owner=owner, status="done")
    if not hmac.compare_digest(job.owner, who.user):
        raise HTTPException(404, "Comic not found")
    return job


async def run(job: Job, work, cost: int, who: Caller):
    async def progress(msg: str):
        job.progress.append(msg)

    try:
        if _slots.locked():
            await progress("⏳ Waiting for a free drawing slot...")
        async with _slots:
            job.status = "running"
            await work(job.comic, progress)
        job.status = "done"
        await progress("✅ Done!")
    except Exception as e:
        log.exception("job %s failed", job.comic.job_id)
        # A failed redo leaves the finished comic intact: keep it viewable and just report the error.
        job.status = "done" if job.comic.pages else "failed"
        job.error = str(e)[:300]
        store.refund(who, cost)
    finally:
        ACTIVE_USERS.discard(job.owner)
        store.save_comic(job.comic, job.owner, job.status)


def start(job: Job, work, cost: int, who: Caller):
    if job.owner in ACTIVE_USERS:
        raise HTTPException(409, "You already have a comic in progress. Please wait for it to finish!")
    store.reserve(who, cost)
    ACTIVE_USERS.add(job.owner)
    job.status, job.progress, job.error = "queued", [], None
    asyncio.create_task(run(job, work, cost, who))


# ---------------------------------------------------------------- app

@asynccontextmanager
async def lifespan(_app):
    global store, _slots
    store, _slots = Store(), asyncio.Semaphore(config.MAX_ACTIVE_COMICS)
    tracing.init()
    if not config.API_TOKENS:
        log.error("API_TOKENS is empty: every request will be rejected.")
    log.info("API ready. Clients: %s | limits: %d panels/user/day, %d/IP/day, %d/day total, %d comics in parallel",
             sorted(config.API_TOKENS.values()), config.DAILY_PANEL_LIMIT, config.IP_DAILY_PANEL_LIMIT,
             config.GLOBAL_DAILY_PANEL_LIMIT, config.MAX_ACTIVE_COMICS)
    yield
    tracing.flush()


app = FastAPI(title="ComicCraft API", version="2.0", lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)  # no docs surface


class NewComic(BaseModel):
    story: str = Field(min_length=20, max_length=config.MAX_STORY_CHARS)
    style: Literal[tuple(config.STYLES)] = config.DEFAULT_STYLE
    length: Literal[tuple(config.LENGTHS)] = config.DEFAULT_LENGTH


class Feedback(BaseModel):
    rating: Literal[0, 1]
    comment: str | None = Field(default=None, max_length=500)


class PanelText(BaseModel):
    caption: str | None = Field(default=None, max_length=300)
    dialogue: list[str] = Field(default_factory=list, max_length=3)


class TextEdit(BaseModel):
    title: str | None = Field(default=None, max_length=100)
    panels: dict[int, PanelText] = Field(default_factory=dict)   # 1-based panel number -> texts


@app.get("/v1/health")
async def health():
    return {"ok": True}


@app.post("/v1/comics", status_code=202)
async def create_comic(body: NewComic, who: Caller = Depends(caller)):
    comic = Comic(story=body.story.strip(), style=body.style, length=body.length)
    job = JOBS[comic.job_id] = Job(comic=comic, owner=who.user)
    start(job, generate, comic.num_panels, who)
    store.save_comic(comic, who.user, "running")
    log.info("comic %s started by %s ip=%s (%s, %s)", comic.job_id, who.user, who.ip, body.style, body.length)
    return view(job)


@app.get("/v1/comics")
async def my_comics(who: Caller = Depends(caller)):
    items = store.list_comics(who.user)
    for it in items:   # live status for jobs still in memory
        job = JOBS.get(it["id"])
        if job:
            it["status"] = job.status
            it["title"] = job.comic.script["title"] if job.comic.script else it["title"]
    return {"comics": items}


@app.get("/v1/comics/{job_id}")
async def comic_status(job_id: str, who: Caller = Depends(caller)):
    return view(get_job(job_id, who))


@app.get("/v1/comics/{job_id}/files/{name}")
async def comic_file(job_id: str, name: str, who: Caller = Depends(caller)):
    job = get_job(job_id, who)
    path = job.comic.dir / name
    if not FILE_NAME.match(name) or path.parent != job.comic.dir or not path.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(path)


@app.post("/v1/comics/{job_id}/panels/{n}/redo", status_code=202)
async def redo(job_id: str, n: int, who: Caller = Depends(caller)):
    job = get_job(job_id, who)
    if job.status != "done":
        raise HTTPException(409, "This comic is not finished yet.")
    if not 1 <= n <= len(job.comic.panel_urls):
        raise HTTPException(404, "No such panel")

    async def work(comic, progress):
        await progress(f"🔁 Redrawing panel {n}...")
        await redo_panel(comic, n - 1, progress)

    start(job, work, 1, who)
    return view(job)


@app.put("/v1/comics/{job_id}/text")
async def edit_text(job_id: str, body: TextEdit, who: Caller = Depends(caller)):
    job = get_job(job_id, who)
    if job.status != "done":
        raise HTTPException(409, "This comic is not finished yet.")
    edits = {n - 1: p.model_dump(exclude_unset=True) for n, p in body.panels.items()}
    try:
        await asyncio.to_thread(update_text, job.comic, body.title, edits)
    except ValueError as e:
        raise HTTPException(422, str(e))
    store.save_comic(job.comic, job.owner, "done")
    return view(job)


@app.post("/v1/comics/{job_id}/feedback")
async def feedback(job_id: str, body: Feedback, who: Caller = Depends(caller)):
    job = get_job(job_id, who)
    tracing.feedback(job.comic.trace_id, body.rating, comment=body.comment, user=who.user)
    return {"ok": True}


@app.get("/v1/usage")
async def usage_left(who: Caller = Depends(caller)):
    mine = store.used(who.user)
    return {"used_today": mine, "left_today": max(0, config.DAILY_PANEL_LIMIT - mine),
            "studio_left_today": max(0, config.GLOBAL_DAILY_PANEL_LIMIT - store.used_total())}
