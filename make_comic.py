"""Generate a comic from the terminal (no website needed). Usage:
    python make_comic.py "story text" [style] [short|medium|long]
    python make_comic.py --file story.txt [style] [short|medium|long]
"""
import asyncio
import logging
import sys
from pathlib import Path

from comic import config, tracing
from comic.pipeline import Comic, generate

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)


async def main():
    args = sys.argv[1:]
    if not args:
        raise SystemExit(__doc__)
    if args[0] == "--file":
        story = Path(args[1]).read_text(encoding="utf-8")
        args = args[2:]
    else:
        story = args[0]
        args = args[1:]
    style = args[0] if args else config.DEFAULT_STYLE
    length = args[1] if len(args) > 1 else config.DEFAULT_LENGTH

    async def progress(msg):
        print(">>", msg, flush=True)

    comic = await generate(Comic(story=story, style=style, length=length), progress)
    print("\nDone:", *comic.pages, comic.pdf, sep="\n  ")
    print("Prompts:", *comic.prompt_versions.values(), sep="\n  ")
    tracing.flush()


asyncio.run(main())
