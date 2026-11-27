"""Sync prompts between the repo (prompts/*.json) and Braintrust.

    python prompts_sync.py status   # compare git copies with Braintrust latest
    python prompts_sync.py push     # git -> Braintrust (new version only where content changed)
    python prompts_sync.py pull     # Braintrust latest -> git (back up UI edits; then commit)
"""
import json
import sys

import httpx

from comic import config

API = "https://api.braintrust.dev/v1"


def _client():
    if not config.BRAINTRUST_API_KEY:
        raise SystemExit("BRAINTRUST_API_KEY missing in .env")
    return httpx.Client(headers={"Authorization": f"Bearer {config.BRAINTRUST_API_KEY}"}, timeout=30)


def _project_id(c) -> str:
    r = c.get(f"{API}/project", params={"project_name": config.BRAINTRUST_PROJECT})
    r.raise_for_status()
    objs = r.json()["objects"]
    if objs:
        return objs[0]["id"]
    r = c.post(f"{API}/project", json={"name": config.BRAINTRUST_PROJECT})
    r.raise_for_status()
    return r.json()["id"]


def _local():
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(config.PROMPTS_DIR.glob("*.json"))}


def _remote(c, pid, slug):
    r = c.get(f"{API}/prompt", params={"project_id": pid, "slug": slug})
    r.raise_for_status()
    objs = r.json()["objects"]
    return objs[0] if objs else None


def _same(local, remote) -> bool:
    if not remote:
        return False
    pd = remote.get("prompt_data") or {}
    msgs = [{"role": m["role"], "content": m["content"]} for m in (pd.get("prompt") or {}).get("messages", [])]
    opts = pd.get("options") or {}
    return (msgs == local["messages"] and opts.get("model") == local.get("model")
            and (opts.get("params") or {}) == (local.get("params") or {}))


def push(c, pid):
    for slug, p in _local().items():
        if _same(p, _remote(c, pid, slug)):
            print(f"  = {slug} (unchanged)")
            continue
        body = {
            "project_id": pid, "slug": slug, "name": p["name"], "description": p.get("description", ""),
            "prompt_data": {"prompt": {"type": "chat", "messages": p["messages"]},
                            "options": {"model": p.get("model"), "params": p.get("params") or {}}},
        }
        r = c.put(f"{API}/prompt", json=body)
        if r.status_code >= 400:
            raise SystemExit(f"push {slug} failed: {r.status_code} {r.text[:300]}")
        print(f"  ↑ {slug} -> version {r.json().get('_xact_id')}")


def pull(c, pid):
    for slug, p in _local().items():
        remote = _remote(c, pid, slug)
        if not remote:
            print(f"  ? {slug} not in Braintrust")
            continue
        if _same(p, remote):
            print(f"  = {slug} (unchanged)")
            continue
        pd = remote["prompt_data"]
        p["messages"] = [{"role": m["role"], "content": m["content"]} for m in pd["prompt"]["messages"]]
        p["model"] = (pd.get("options") or {}).get("model")
        p["params"] = (pd.get("options") or {}).get("params") or {}
        (config.PROMPTS_DIR / f"{slug}.json").write_text(json.dumps(p, indent=2, ensure_ascii=False) + "\n",
                                                         encoding="utf-8")
        print(f"  ↓ {slug} <- version {remote.get('_xact_id')} (review with git diff, then commit)")


def status(c, pid):
    for slug, p in _local().items():
        remote = _remote(c, pid, slug)
        state = "missing in Braintrust" if not remote else ("in sync" if _same(p, remote) else "DIFFERENT")
        print(f"  {slug:24} {state}" + (f"  (latest {remote.get('_xact_id')})" if remote else ""))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd not in ("status", "push", "pull"):
        raise SystemExit(__doc__)
    with _client() as c:
        pid = _project_id(c)
        print(f"Braintrust project {config.BRAINTRUST_PROJECT} ({pid}): {cmd}")
        {"status": status, "push": push, "pull": pull}[cmd](c, pid)
