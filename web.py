"""ComicCraft public website: a thin backend-for-frontend in front of the internal API.

- Serves the single-page app in web/static.
- Gives every browser an anonymous visitor id in a signed, HttpOnly cookie. That id is how
  "My comics" and per-visitor limits work, with no accounts needed.
- Forwards a fixed set of /api/* routes to the internal API with the website's own API token,
  the visitor id and the client IP. The browser never sees the API or any key.
- Adds security headers (strict CSP, no framing, nosniff), a CSRF guard for state-changing calls
  and a per-IP rate limit on starting comics.

Run: uvicorn web:app --host 0.0.0.0 --port 8080   (in production, behind a reverse proxy that terminates HTTPS)
"""
import hashlib
import hmac
import logging
import re
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from comic import config

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("web")

STATIC = Path(__file__).resolve().parent / "web" / "static"
COOKIE = "cc_vid"
JOB_ID = re.compile(r"^[0-9a-f]{10}$")
FILE_NAME = re.compile(r"^(cover\.jpg|page_\d{1,2}\.jpg|panel_\d{1,2}\.jpg|character_sheet\.jpg|[\w\- ']{1,80}\.pdf)$")
CREATE_WINDOW_S, CREATE_MAX = 600, 6          # max comics started per IP per 10 minutes
_creates: dict[str, deque] = defaultdict(deque)

CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; font-src 'self'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'")

api = httpx.AsyncClient(base_url=config.API_URL, timeout=httpx.Timeout(60.0, connect=10.0),
                        headers={"Authorization": f"Bearer {config.API_TOKEN}"})


@asynccontextmanager
async def lifespan(_app):
    if len(config.WEB_SECRET) < 32 or not config.API_TOKEN:
        raise RuntimeError("WEB_SECRET (32+ chars) and API_TOKEN must be set")
    log.info("Website ready. API: %s | secure cookies: %s", config.API_URL, config.WEB_COOKIE_SECURE)
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.mount("/fonts", StaticFiles(directory=config.ROOT / "assets" / "fonts"), name="fonts")


# ---------------------------------------------------------------- visitor identity

def _sig(vid: str) -> str:
    return hmac.new(config.WEB_SECRET.encode(), vid.encode(), hashlib.sha256).hexdigest()[:32]


def _verify(cookie: str | None) -> str | None:
    if not cookie or "." not in cookie:
        return None
    vid, sig = cookie.rsplit(".", 1)
    return vid if re.fullmatch(r"[0-9a-f]{32}", vid) and hmac.compare_digest(sig, _sig(vid)) else None


def client_ip(request: Request) -> str:
    # Fly.io sets Fly-Client-IP itself, so a visitor cannot fake it (X-Forwarded-For can be faked).
    fly = request.headers.get("fly-client-ip", "").strip()
    if fly:
        return fly[:64]
    # Other reverse proxies set X-Forwarded-For to the real client address.
    fwd = request.headers.get("x-forwarded-for", "")
    return (fwd.split(",")[0].strip() or (request.client.host if request.client else "unknown"))[:64]


@app.middleware("http")
async def guard(request: Request, call_next):
    vid = _verify(request.cookies.get(COOKIE))
    is_new = vid is None
    request.state.vid = vid or secrets.token_hex(16)

    # CSRF: state-changing API calls must come from our own JS (custom header => CORS preflight elsewhere).
    if request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD"):
        if request.headers.get("x-requested-with") != "ComicCraft":
            return JSONResponse({"detail": "Forbidden"}, status_code=403)

    response = await call_next(request)
    if is_new:
        response.set_cookie(COOKIE, f"{request.state.vid}.{_sig(request.state.vid)}", max_age=400 * 86400,
                            httponly=True, secure=config.WEB_COOKIE_SECURE, samesite="lax", path="/")
    h = response.headers
    h["Content-Security-Policy"] = CSP
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "same-origin"
    h["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


# ---------------------------------------------------------------- forwarding

async def forward(request: Request, method: str, path: str, json=None, cache: str = "no-store") -> Response:
    headers = {"X-User-Ref": f"v{request.state.vid}", "X-Client-IP": client_ip(request)}
    try:
        r = await api.request(method, path, json=json, headers=headers)
    except httpx.HTTPError as e:
        log.error("API unreachable: %s", e)
        return JSONResponse({"detail": "The comic studio is offline for a moment. Please try again shortly."},
                            status_code=503)
    if r.status_code >= 500:
        log.error("API %s %s -> %s", method, path, r.status_code)
        return JSONResponse({"detail": "Something went wrong on our side. Please try again."}, status_code=502)
    resp = Response(content=r.content, status_code=r.status_code,
                    media_type=r.headers.get("content-type", "application/json"))
    resp.headers["Cache-Control"] = cache if r.status_code == 200 else "no-store"
    return resp


def _check_id(job_id: str):
    if not JOB_ID.match(job_id):
        raise HTTPException(404, "Comic not found")


@app.api_route("/", methods=["GET", "HEAD"])
async def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.api_route("/healthz", methods=["GET", "HEAD"])
async def healthz():
    return {"ok": True}


@app.get("/api/config")
async def site_config():
    return {
        "styles": [{"key": k, "label": v["label"]} for k, v in config.STYLES.items()],
        "lengths": [{"key": k, "label": v["label"], "panels": v["panels"]} for k, v in config.LENGTHS.items()],
        "max_story": config.MAX_STORY_CHARS,
    }


@app.get("/api/usage")
async def usage(request: Request):
    return await forward(request, "GET", "/v1/usage")


@app.get("/api/comics")
async def list_comics(request: Request):
    return await forward(request, "GET", "/v1/comics")


@app.post("/api/comics")
async def create_comic(request: Request):
    ip, now = client_ip(request), time.monotonic()
    q = _creates[ip]
    while q and now - q[0] > CREATE_WINDOW_S:
        q.popleft()
    if len(q) >= CREATE_MAX:
        return JSONResponse({"detail": "You're making comics very fast! Please wait a few minutes."}, status_code=429)
    body = await request.json()
    resp = await forward(request, "POST", "/v1/comics", json={k: body[k] for k in ("story", "style", "length") if body.get(k) is not None})
    if resp.status_code == 202:
        q.append(now)
    return resp


@app.get("/api/comics/{job_id}")
async def comic(job_id: str, request: Request):
    _check_id(job_id)
    return await forward(request, "GET", f"/v1/comics/{job_id}")


@app.get("/api/comics/{job_id}/files/{name}")
async def comic_file(job_id: str, name: str, request: Request):
    _check_id(job_id)
    if not FILE_NAME.match(name):
        raise HTTPException(404, "File not found")
    # Clients add ?v=<version> to URLs, so files can be cached privately in the browser.
    return await forward(request, "GET", f"/v1/comics/{job_id}/files/{name}", cache="private, max-age=86400")


@app.post("/api/comics/{job_id}/panels/{n}/redo")
async def redo(job_id: str, n: int, request: Request):
    _check_id(job_id)
    return await forward(request, "POST", f"/v1/comics/{job_id}/panels/{n}/redo")


@app.put("/api/comics/{job_id}/text")
async def edit_text(job_id: str, request: Request):
    _check_id(job_id)
    body = await request.json()
    return await forward(request, "PUT", f"/v1/comics/{job_id}/text",
                         json={k: body[k] for k in ("title", "panels") if k in body})


@app.post("/api/comics/{job_id}/feedback")
async def feedback(job_id: str, request: Request):
    _check_id(job_id)
    body = await request.json()
    return await forward(request, "POST", f"/v1/comics/{job_id}/feedback",
                         json={"rating": body.get("rating"), "comment": body.get("comment")})
