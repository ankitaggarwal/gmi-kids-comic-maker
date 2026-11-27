"""List the models your GMI key can use (run once to pick models for .env)."""
import asyncio
import json

from comic import config, gmi


async def main():
    if not config.GMI_API_KEY:
        raise SystemExit("GMI_API_KEY missing in .env")
    res = await gmi.list_models()
    llm = res["llm"]
    if isinstance(llm, dict):
        ids = sorted(m.get("id") for m in llm.get("data", []))
        print(f"LLM models ({len(ids)}):")
        for i in ids:
            print("  ", i)
    else:
        print("LLM models:", llm)
    print("\nMedia models:")
    print(json.dumps(res["media"], indent=2)[:6000])


asyncio.run(main())
