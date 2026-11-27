"""Draw speech bubbles / captions onto panels and assemble the comic page.

All text is rendered here with a real font, so spelling is always exactly what the script says.
Bubble placement uses the head boxes found by the vision QA step, so bubbles avoid faces and
tails point at the actual speaker.
"""
import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageStat

from . import config

PANEL_W, PANEL_H = 1200, 900          # every panel is normalized to 4:3
GUTTER = 36
BORDER = 6
COLS = 2
TITLE_H = 150
INK = (15, 15, 15)
PAPER = (255, 255, 255)
CAPTION_BG = (255, 236, 150)
POS_X = {"left": 0.22, "center": 0.5, "right": 0.78}
MARGIN = 14


def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size)


def _wrap(draw, text, font, max_w):
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if draw.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _text_block(draw, text, font, max_w):
    lines = _wrap(draw, text, font, max_w)
    asc, desc = font.getmetrics()
    line_h = int((asc + desc) * 1.05)
    w = max(draw.textlength(l, font=font) for l in lines)
    return lines, int(w), line_h * len(lines), line_h


def _draw_lines(draw, lines, font, cx, top, line_h):
    for k, line in enumerate(lines):
        draw.text((cx, top + k * line_h), line, font=font, fill=INK, anchor="ma")


def _fit_font(draw, texts, max_w, max_h, start):
    """Largest font size where every bubble fits in the allowed area."""
    size = start
    while size > 18:
        f = _font(config.FONT_DIALOGUE, size)
        if all(_text_block(draw, t, f, max_w)[2] <= max_h for t in texts):
            return f
        size -= 2
    return _font(config.FONT_DIALOGUE, 18)


# ---------------------------------------------------------------- geometry helpers

def _overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def _trim_frame(img: Image.Image) -> tuple[int, int, int, int]:
    """Detect a drawn frame / blank margin the model added and return the inner crop box."""
    g = img.convert("L")
    w, h = g.size
    limit_x, limit_y = int(w * 0.08), int(h * 0.08)

    def flat(box):
        st = ImageStat.Stat(g.crop(box))
        return st.stddev[0] < 12  # nearly uniform strip = border/margin, not artwork

    left = 0
    while left < limit_x and flat((left, 0, left + 2, h)):
        left += 2
    right = w
    while w - right < limit_x and flat((right - 2, 0, right, h)):
        right -= 2
    top = 0
    while top < limit_y and flat((0, top, w, top + 2)):
        top += 2
    bottom = h
    while h - bottom < limit_y and flat((0, bottom - 2, w, bottom)):
        bottom -= 2
    return left, top, right, bottom


def _normalize(img: Image.Image, heads: list[dict]):
    """Trim frames, center-crop to 4:3, resize; map head boxes (0-1000) into panel pixels."""
    img = img.convert("RGB")
    W, H = img.size
    l, t, r, b = _trim_frame(img)
    cw, ch = r - l, b - t
    target = PANEL_W / PANEL_H
    if cw / ch > target:
        nw = int(ch * target)
        l, r = l + (cw - nw) // 2, l + (cw - nw) // 2 + nw
    else:
        nh = int(cw / target)
        t, b = t + (ch - nh) // 2, t + (ch - nh) // 2 + nh
    s = PANEL_W / (r - l)
    out = img.crop((l, t, r, b)).resize((PANEL_W, PANEL_H), Image.LANCZOS)
    mapped = []
    for hd in heads or []:
        x0, y0, x1, y1 = hd["box"]
        box = [(x0 / 1000 * W - l) * s, (y0 / 1000 * H - t) * s, (x1 / 1000 * W - l) * s, (y1 / 1000 * H - t) * s]
        box = [max(0, min(PANEL_W, box[0])), max(0, min(PANEL_H, box[1])),
               max(0, min(PANEL_W, box[2])), max(0, min(PANEL_H, box[3]))]
        if box[2] - box[0] > 4 and box[3] - box[1] > 4:
            mapped.append({"name": hd["name"], "box": box})
    return out, mapped


def _speaker_head(name, heads, panel):
    for h in heads:
        if h["name"].strip().lower() == (name or "").strip().lower():
            return h["box"]
    # Fallback: approximate from the script's left/center/right position.
    pos = {c["name"]: c.get("position", "center") for c in panel.get("characters") or []}.get(name, "center")
    cx = POS_X.get(pos, 0.5) * PANEL_W
    return [cx - 60, PANEL_H * 0.45, cx + 60, PANEL_H * 0.6]


def _reading_order_ok(box, prev) -> bool:
    """Comic reading order: next bubble is lower than the previous one, or on the same row to its right."""
    if prev is None:
        return True
    ph = prev[3] - prev[1]
    if box[1] >= prev[1] + ph * 0.25:
        return True
    return box[1] >= prev[1] - ph * 0.3 and box[0] >= prev[2] - 20


def _best_spot(bw, bh, target, faces, blocked, prev):
    """Grid-search a bubble position. Returns (box, score).

    Hard rules: never overlap captions/earlier bubbles (`blocked`), keep reading order.
    Soft goals: don't cover faces, sit above and close to the speaker's head, prefer high in the panel.
    """
    tx, ty = (target[0] + target[2]) / 2, target[1]
    best, best_score = None, float("inf")
    fallback, fallback_score = None, float("inf")
    y_max = max(MARGIN, int(PANEL_H * 0.85) - bh)
    for y0 in range(MARGIN, y_max + 1, 12):
        for x0 in range(MARGIN, PANEL_W - bw - MARGIN + 1, 16):
            box = (x0, y0, x0 + bw, y0 + bh)
            score = sum(_overlap(box, o) for o in faces) * 50
            cx, by = x0 + bw / 2, y0 + bh
            score += math.hypot(cx - tx, max(0, by - ty + 20)) * 1.0 + y0 * 0.6
            if by > ty:  # bubble lower than the head top: tail would point up/sideways
                score += (by - ty) * 3
            hard = sum(_overlap(box, o) for o in blocked) * 1000 + (0 if _reading_order_ok(box, prev) else 1e6)
            if hard == 0 and score < best_score:
                best, best_score = box, score
            if score + hard < fallback_score:
                fallback, fallback_score = box, score + hard
    return (best, best_score) if best else (fallback, fallback_score)


def _draw_bubble(d, box, target, lines, font, th, lh):
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    rx, ry = (x1 - x0) / 2, (y1 - y0) / 2
    # Tail aims at the nearest edge of the speaker's head (top if bubble is above, chin if below),
    # and stops short of it so it never crosses the face.
    hx = min(max(cx, target[0] + 10), target[2] - 10)
    hy = min(max(cy, target[1]), target[3])
    ang = math.atan2(hy - cy, hx - cx)
    ex, ey = cx + rx * math.cos(ang), cy + ry * math.sin(ang)          # point on the ellipse edge
    dist = math.hypot(hx - ex, hy - ey)
    length = max(40, min(dist - 15, PANEL_H * 0.16))
    tip = (ex + math.cos(ang) * length, ey + math.sin(ang) * length)
    bx, by = cx + rx * 0.8 * math.cos(ang), cy + ry * 0.8 * math.sin(ang)  # tail base inside ellipse
    px, py = -math.sin(ang), math.cos(ang)
    half = 22
    base_a = (bx + px * half, by + py * half)
    base_b = (bx - px * half, by - py * half)

    d.polygon([base_a, tip, base_b], fill=PAPER, outline=INK, width=4)
    d.ellipse(box, fill=PAPER, outline=INK, width=4)
    # Erase the ellipse outline where the tail joins (inset so the tail's own outline survives).
    inset = 6
    d.polygon([
        (bx + px * (half - inset), by + py * (half - inset)),
        (tip[0] - math.cos(ang) * 10, tip[1] - math.sin(ang) * 10),
        (bx - px * (half - inset), by - py * (half - inset)),
    ], fill=PAPER)
    _draw_lines(d, lines, font, cx, y0 + ((y1 - y0) - th) / 2, lh)
    xs, ys = (base_a[0], base_b[0], tip[0]), (base_a[1], base_b[1], tip[1])
    return [min(xs), min(ys), max(xs), max(ys)]   # tail bounding box


def letter_panel(img: Image.Image, panel: dict, heads: list[dict] | None = None) -> Image.Image:
    img, heads = _normalize(img, heads or [])
    d = ImageDraw.Draw(img)
    faces = [[h["box"][0] - 12, h["box"][1] - 12, h["box"][2] + 12, h["box"][3] + 12] for h in heads]
    blocked = []  # captions and bubbles already placed

    # --- caption box: the corner that covers the fewest faces
    if panel.get("caption"):
        cf = _font(config.FONT_DIALOGUE, 34)
        lines, tw, th, lh = _text_block(d, panel["caption"].upper(), cf, PANEL_W * 0.55)
        pad = 16
        bw, bh = tw + pad * 2, th + pad * 2
        corners = [(MARGIN, MARGIN), (PANEL_W - bw - MARGIN, MARGIN),
                   (MARGIN, PANEL_H - bh - MARGIN), (PANEL_W - bw - MARGIN, PANEL_H - bh - MARGIN)]
        boxes = [(x, y, x + bw, y + bh) for x, y in corners]
        box = min(boxes, key=lambda b: (sum(_overlap(b, o) for o in faces), boxes.index(b)))
        d.rectangle(box, fill=CAPTION_BG, outline=INK, width=4)
        _draw_lines(d, lines, cf, box[0] + pad + tw / 2, box[1] + pad, lh)
        blocked.append([box[0] - 10, box[1] - 10, box[2] + 10, box[3] + 10])

    # --- speech bubbles, in reading order
    dialogue = panel.get("dialogue") or []
    if not dialogue:
        return img
    texts = [x["text"].upper() for x in dialogue]
    font = _fit_font(d, texts, PANEL_W * 0.32, PANEL_H * 0.2, 40)

    prev = None
    for line, text in zip(dialogue, texts):
        target = _speaker_head(line.get("speaker"), heads, panel)
        # Try a few bubble shapes (wide/flat to narrow/tall) and keep the best-placed one.
        best = None
        for frac in (0.50, 0.40, 0.32, 0.25):
            lines, tw, th, lh = _text_block(d, text, font, PANEL_W * frac)
            bw, bh = int(tw * 1.18 + 70), int(th * 1.5 + 56)
            box, score = _best_spot(bw, bh, target, faces, blocked, prev)
            if best is None or score < best[0]:
                best = (score, box, lines, th, lh)
        _, box, lines, th, lh = best
        tail = _draw_bubble(d, box, target, lines, font, th, lh)
        blocked.append([box[0] - 10, box[1] - 10, box[2] + 10, box[3] + 10])
        blocked.append([tail[0] - 8, tail[1] - 8, tail[2] + 8, tail[3] + 8])  # later bubbles must not cover this tail
        prev = box
    return img


# ---------------------------------------------------------------- book assembly

ROWS = 2
FOOTER_H = 110
PAGE_W = COLS * PANEL_W + (COLS + 1) * GUTTER
PAGE_H = ROWS * PANEL_H + (ROWS + 1) * GUTTER + FOOTER_H


def _footer(d, text, size=56):
    d.text((PAGE_W / 2, PAGE_H - FOOTER_H / 2 - 6), text, font=_font(config.FONT_TITLE, size), fill=INK, anchor="mm")


def _content_page(panels: list[Image.Image], page_no: int, total: int) -> Image.Image:
    page = Image.new("RGB", (PAGE_W, PAGE_H), PAPER)
    d = ImageDraw.Draw(page)
    for i, p in enumerate(panels):
        r, c = divmod(i, COLS)
        if r == ROWS - 1 and len(panels) % COLS and c == 0 and i == len(panels) - 1:
            x = (PAGE_W - PANEL_W) // 2   # a lone panel on the last row is centered
        else:
            x = GUTTER + c * (PANEL_W + GUTTER)
        y = GUTTER + r * (PANEL_H + GUTTER)
        page.paste(p, (x, y))
        d.rectangle((x - BORDER // 2, y - BORDER // 2, x + PANEL_W + BORDER // 2, y + PANEL_H + BORDER // 2),
                    outline=INK, width=BORDER)
    if page_no == total:
        _footer(d, "~ THE END ~", 72)
    else:
        _footer(d, f"{page_no} / {total}", 44)
    return page


def _cover(script: dict, sheet: Image.Image) -> Image.Image:
    page = Image.new("RGB", (PAGE_W, PAGE_H), PAPER)
    d = ImageDraw.Draw(page)
    m = GUTTER
    d.rectangle((m, m, PAGE_W - m, PAGE_H - m), outline=INK, width=BORDER * 2)

    # Title, as big as fits
    title = script.get("title", "").upper()
    tf = _font(config.FONT_TITLE, 190)
    while d.textlength(title, font=tf) > PAGE_W - 6 * m and tf.size > 60:
        tf = _font(config.FONT_TITLE, tf.size - 8)
    d.text((PAGE_W / 2, m + 170), title, font=tf, fill=INK, anchor="mm")

    # Character line-up from the reference sheet
    top, bottom = m + 320, PAGE_H - m - 230
    sheet = sheet.convert("RGB")
    k = min((PAGE_W - 8 * m) / sheet.width, (bottom - top) / sheet.height)
    sheet = sheet.resize((int(sheet.width * k), int(sheet.height * k)), Image.LANCZOS)
    x, y = (PAGE_W - sheet.width) // 2, top + (bottom - top - sheet.height) // 2
    page.paste(sheet, (x, y))
    d.rectangle((x - BORDER, y - BORDER, x + sheet.width + BORDER, y + sheet.height + BORDER), outline=INK, width=BORDER)

    names = " · ".join(c["name"].upper() for c in script.get("characters", []))
    sf = _font(config.FONT_TITLE, 84)
    while d.textlength(f"STARRING {names}", font=sf) > PAGE_W - 6 * m and sf.size > 36:
        sf = _font(config.FONT_TITLE, sf.size - 4)
    d.text((PAGE_W / 2, PAGE_H - m - 130), f"STARRING {names}", font=sf, fill=INK, anchor="mm")
    return page


def build_book(script: dict, panel_images: list[bytes], panel_heads: list[list[dict]] | None,
               sheet_image: bytes, out_dir: Path) -> tuple[list[Path], Path]:
    """Cover + pages of 4 lettered panels. Returns (JPEG page previews, PDF of the whole book)."""
    panel_heads = panel_heads or [[] for _ in panel_images]
    lettered = [letter_panel(Image.open(io.BytesIO(b)), p, h)
                for b, p, h in zip(panel_images, script["panels"], panel_heads)]
    per = COLS * ROWS
    chunks = [lettered[i:i + per] for i in range(0, len(lettered), per)]
    pages = [_cover(script, Image.open(io.BytesIO(sheet_image)))]
    pages += [_content_page(c, k, len(chunks)) for k, c in enumerate(chunks, 1)]

    previews = []
    for k, pg in enumerate(pages):
        path = out_dir / ("cover.jpg" if k == 0 else f"page_{k}.jpg")
        pg.save(path, "JPEG", quality=90)
        previews.append(path)
    safe = "".join(ch for ch in script.get("title", "comic") if ch.isalnum() or ch in " -_").strip() or "comic"
    pdf = out_dir / f"{safe}.pdf"
    pages[0].save(pdf, "PDF", resolution=200, save_all=True, append_images=pages[1:])
    return previews, pdf
