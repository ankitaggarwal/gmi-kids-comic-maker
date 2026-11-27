"""Thin async clients for GMI Cloud: chat LLM (OpenAI-compatible) and the media request queue."""
import asyncio
import base64
import io
import json
import logging
import re
import time

import httpx
from openai import AsyncOpenAI
from PIL import Image

from . import config

log = logging.getLogger(__name__)

_llm = AsyncOpenAI(base_url=config.LLM_BASE_URL, api_key=config.GMI_API_KEY or "missing",
                   timeout=75.0, max_retries=1)  # one retry on connection errors / 5xx, then fallback model
_http = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=15.0))


class GMIError(RuntimeError):
    pass


# ---------------------------------------------------------------- LLM

async def chat(messages, model=None, temperature=0.3, max_tokens=4000, fallback=None, timeout=None) -> str:
    """Chat completion; on timeout/server error retries once on a fallback model.

    Requests that contain images fall back to a vision-capable model (VISION_FALLBACK_MODEL).
    `timeout` (seconds) gives a short per-attempt limit with no client retry, for calls that
    are normally fast, so a hung model switches to the fallback quickly.
    """
    has_images = any(isinstance(m.get("content"), list) and
                     any(part.get("type") == "image_url" for part in m["content"]) for m in messages)
    fallback = fallback or (config.VISION_FALLBACK_MODEL if has_images else config.LLM_FALLBACK_MODEL)
    models = [model or config.LLM_MODEL]
    if fallback not in models:
        models.append(fallback)
    client = _llm.with_options(timeout=timeout, max_retries=0) if timeout else _llm
    last = None
    for m in models:
        try:
            resp = await client.chat.completions.create(
                model=m, messages=messages, temperature=temperature, max_tokens=max_tokens,
            )
            text = resp.choices[0].message.content or ""
            # Reasoning models sometimes inline their thinking.
            return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
        except Exception as e:
            log.warning("LLM %s failed (%s), trying fallback", m, str(e)[:150])
            last = e
    raise last


def extract_json(text: str):
    """Parse the first JSON object in an LLM reply (tolerates ```json fences and chatter)."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError(f"No JSON object in reply: {text[:200]}")
    return json.loads(text[start : end + 1])


async def chat_json(messages, **kw):
    return extract_json(await chat(messages, **kw))


# ---------------------------------------------------------------- Images

def _image_payload(model: str, prompt: str, refs: list[str]) -> dict:
    """Map our generic request onto each model family's payload fields (4:3 landscape panels)."""
    m = model.lower()
    if m.startswith("seedream"):
        p = {"prompt": prompt, "size": "2304x1728", "watermark": False}
        if refs:
            p["image"] = refs
        return p
    if m.startswith("gemini"):
        # 1K at 4:3 is ~1200x896, which matches our 1200x900 page panels.
        p = {"prompt": prompt, "aspect_ratio": "4:3", "image_size": "1K"}
        if refs:
            p["image"] = refs
        return p
    # Generic fallback; works for models that take just a prompt.
    p = {"prompt": prompt}
    if refs:
        p["image"] = refs
    return p


async def generate_image(prompt: str, refs: list[str] | None = None, model: str | None = None,
                         timeout_s: int = 300) -> str:
    """Generate one image and return its URL. Handles both sync replies and queued requests."""
    model = model or config.IMAGE_MODEL
    headers = {"Authorization": f"Bearer {config.GMI_API_KEY}"}
    body = {"model": model, "payload": _image_payload(model, prompt, refs or [])}

    r = await _http.post(f"{config.MEDIA_BASE_URL}/requests", json=body, headers=headers)
    if r.status_code >= 400:
        raise GMIError(f"Image submit failed ({r.status_code}): {r.text[:300]}")
    data = r.json()

    deadline = time.monotonic() + timeout_s
    while True:
        status = data.get("status")
        if status == "success":
            urls = [m["url"] for m in (data.get("outcome") or {}).get("media_urls", []) if m.get("url")]
            if not urls:
                raise GMIError(f"Success but no image URL: {json.dumps(data)[:300]}")
            return urls[0]
        if status in ("failed", "cancelled"):
            raise GMIError(f"Image generation {status}: {json.dumps(data)[:400]}")
        if time.monotonic() > deadline:
            raise GMIError(f"Image generation timed out (last status: {status})")
        await asyncio.sleep(3)
        req_id = data.get("request_id")
        if not req_id:
            raise GMIError(f"No request_id in reply: {json.dumps(data)[:300]}")
        r = await _http.get(f"{config.MEDIA_BASE_URL}/requests/{req_id}", headers=headers)
        if r.status_code >= 400:
            raise GMIError(f"Polling failed ({r.status_code}): {r.text[:300]}")
        data = r.json()


async def download(url: str) -> bytes:
    r = await _http.get(url, follow_redirects=True)
    r.raise_for_status()
    return r.content


async def data_url(url: str, max_side: int = 768) -> str:
    """GMI's vision models reject http links, so images are inlined as small base64 JPEGs."""
    img = Image.open(io.BytesIO(await download(url))).convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


async def list_models() -> dict:
    headers = {"Authorization": f"Bearer {config.GMI_API_KEY}"}
    out = {}
    r = await _http.get(f"{config.LLM_BASE_URL}/models", headers=headers)
    out["llm"] = r.json() if r.status_code < 400 else f"HTTP {r.status_code}: {r.text[:200]}"
    r = await _http.get("https://console.gmicloud.ai/api/v1/apikey/models", headers=headers)
    out["media"] = r.json() if r.status_code < 400 else f"HTTP {r.status_code}: {r.text[:200]}"
    return out
