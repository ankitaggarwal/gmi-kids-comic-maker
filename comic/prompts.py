"""Prompt store: Braintrust is the live source, prompts/*.json in git is the fallback.

Lookup order for each prompt slug:
  1. Braintrust, version assigned to BRAINTRUST_PROMPT_ENV (e.g. "production")
  2. Braintrust, latest version (when no environment is set up / assigned yet)
  3. prompts/<slug>.json from the repo (Braintrust unreachable or no key)

Results are cached for PROMPT_CACHE_SECONDS, so a prompt promoted in Braintrust goes live
within about a minute, with no redeploy.
"""
import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass

from . import config

log = logging.getLogger(__name__)

_VAR = re.compile(r"\{\{\{\s*(\w+)\s*\}\}\}|\{\{\s*(\w+)\s*\}\}")


@dataclass
class LoadedPrompt:
    slug: str
    messages: list[dict]
    model: str | None
    params: dict
    version: str      # Braintrust version id, or "git"
    source: str       # "braintrust:<env>", "braintrust:latest" or "git"

    @property
    def tag(self) -> str:
        return f"{self.slug}@{self.version} ({self.source})"

    def render(self, **vars) -> list[dict]:
        """Fill {{var}} / {{{var}}} placeholders (no HTML escaping). Missing vars are an error."""
        def sub(m):
            name = m.group(1) or m.group(2)
            if name not in vars:
                raise KeyError(f"prompt {self.slug} needs variable {name!r}")
            return str(vars[name])
        return [{**msg, "content": _VAR.sub(sub, msg["content"])} for msg in self.messages]

    def render_text(self, **vars) -> str:
        """For image prompts: the rendered text of the (last) user message."""
        return [m for m in self.render(**vars) if m["role"] == "user"][-1]["content"]


def _from_git(slug: str) -> LoadedPrompt:
    p = json.loads((config.PROMPTS_DIR / f"{slug}.json").read_text(encoding="utf-8"))
    return LoadedPrompt(slug, p["messages"], p.get("model"), p.get("params") or {}, "git", "git")


def _from_braintrust(slug: str) -> LoadedPrompt:
    import braintrust

    env = config.BRAINTRUST_PROMPT_ENV
    attempts = [("braintrust:" + env, {"environment": env})] if env else []
    attempts.append(("braintrust:latest", {}))
    last = None
    for source, kw in attempts:
        try:
            p = braintrust.load_prompt(project=config.BRAINTRUST_PROJECT, slug=slug,
                                       api_key=config.BRAINTRUST_API_KEY, no_trace=True, **kw)
            block = p.prompt
            messages = [{"role": m.role, "content": m.content} for m in block.messages]
            opts = p.options or {}
            params = dict(opts.get("params") or {})
            return LoadedPrompt(slug, messages, opts.get("model"), params, str(p.version), source)
        except Exception as e:
            last = e
    raise last


_cache: dict[str, tuple[float, LoadedPrompt]] = {}
_lock = asyncio.Lock()


async def get(slug: str) -> LoadedPrompt:
    now = time.monotonic()
    hit = _cache.get(slug)
    if hit and now - hit[0] < config.PROMPT_CACHE_SECONDS:
        return hit[1]
    async with _lock:
        hit = _cache.get(slug)
        if hit and time.monotonic() - hit[0] < config.PROMPT_CACHE_SECONDS:
            return hit[1]
        prompt = None
        if config.BRAINTRUST_API_KEY:
            try:
                prompt = await asyncio.to_thread(_from_braintrust, slug)
            except Exception as e:
                log.warning("Braintrust prompt %s unavailable (%s); using git copy", slug, str(e)[:150])
        if prompt is None:
            prompt = _from_git(slug)
        if not hit or hit[1].version != prompt.version:
            log.info("prompt loaded: %s", prompt.tag)
        _cache[slug] = (time.monotonic(), prompt)
        return prompt
