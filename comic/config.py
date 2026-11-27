"""Central settings. Everything secret or tunable comes from .env."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

GMI_API_KEY = os.getenv("GMI_API_KEY", "").strip()

# GMI endpoints
LLM_BASE_URL = "https://api.gmi-serving.com/v1"
MEDIA_BASE_URL = "https://console.gmicloud.ai/api/v1/ie/requestqueue/apikey"

# Models (override in .env after running check_models.py)
LLM_MODEL = os.getenv("GMI_LLM_MODEL") or "google/gemini-3.8-flash"
VISION_MODEL = os.getenv("GMI_VISION_MODEL") or "google/gemini-3.8-flash"  # "off" = skip QA
LLM_FALLBACK_MODEL = os.getenv("GMI_LLM_FALLBACK_MODEL") or "deepseek-ai/DeepSeek-V4-Flash"
VISION_FALLBACK_MODEL = os.getenv("GMI_VISION_FALLBACK_MODEL") or "google/gemini-3.7-flash"
IMAGE_MODEL = os.getenv("GMI_IMAGE_MODEL") or "gemini-nano-banana-2.1"

# Comic shape
PANELS_PER_PAGE = 4
LENGTHS = {
    "short": {"label": "📄 Short · 4 panels", "panels": 4},
    "medium": {"label": "📖 Medium · 8 panels", "panels": 8},
    "long": {"label": "📚 Long · 12 panels", "panels": 12},
}
DEFAULT_LENGTH = "short"
QA_MAX_RETRIES = int(os.getenv("QA_MAX_RETRIES", "2"))
IMAGE_CONCURRENCY = int(os.getenv("IMAGE_CONCURRENCY", "4"))  # parallel image requests per comic

# API (internal service that does the actual generation)
API_TOKENS = {  # "name:token,name2:token2" -> {token: name}; empty = API refuses every request
    tok: name for name, _, tok in
    (item.strip().partition(":") for item in os.getenv("API_TOKENS", "").split(",") if ":" in item)
    if tok
}
API_URL = os.getenv("API_URL", "http://127.0.0.1:8000")   # used by the website backend
API_TOKEN = os.getenv("API_TOKEN", "").strip()            # the website's own API token

# Website
WEB_SECRET = os.getenv("WEB_SECRET", "").strip()          # signs visitor cookies; required for web.py
WEB_COOKIE_SECURE = os.getenv("WEB_COOKIE_SECURE", "true").lower() != "false"  # false only for local http

# Spend limits (enforced by the API, persisted across restarts)
DAILY_PANEL_LIMIT = int(os.getenv("DAILY_PANEL_LIMIT", "40"))                 # per user per day
GLOBAL_DAILY_PANEL_LIMIT = int(os.getenv("GLOBAL_DAILY_PANEL_LIMIT", "400"))  # all users; ~$25-40/day max
IP_DAILY_PANEL_LIMIT = int(os.getenv("IP_DAILY_PANEL_LIMIT", "160"))          # per network (offices share an IP)
MAX_ACTIVE_COMICS = int(os.getenv("MAX_ACTIVE_COMICS", "3"))                  # generated in parallel; rest queue
MAX_STORY_CHARS = 3000
DATA_DIR = Path(os.getenv("DATA_DIR") or ROOT / "data")

# Braintrust: prompt versioning + tracing (optional; without a key, prompts come from prompts/*.json)
BRAINTRUST_API_KEY = os.getenv("BRAINTRUST_API_KEY", "").strip()
BRAINTRUST_PROJECT = os.getenv("BRAINTRUST_PROJECT") or "ComicCraft"
BRAINTRUST_PROMPT_ENV = os.getenv("BRAINTRUST_PROMPT_ENV", "production").strip()  # "" = always latest
PROMPT_CACHE_SECONDS = int(os.getenv("PROMPT_CACHE_SECONDS", "60"))
PROMPTS_DIR = ROOT / "prompts"

OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR") or ROOT / "outputs")
FONT_DIALOGUE = ROOT / "assets" / "fonts" / "ComicNeue-Bold.ttf"
FONT_TITLE = ROOT / "assets" / "fonts" / "Bangers-Regular.ttf"

STYLES = {
    "american": {
        "label": "🦸 American comic",
        "prompt": "Vibrant American comic book art, bold black ink outlines, flat cel shading, "
        "saturated colors, dynamic composition",
    },
    "manga": {
        "label": "🌸 Manga",
        "prompt": "Japanese manga art in full color, clean fine ink lines, soft cel shading, "
        "expressive anime-style eyes",
    },
    "kids": {
        "label": "🖍️ Kids cartoon",
        "prompt": "Cute children's picture-book cartoon, soft rounded shapes, thick clean outlines, "
        "bright cheerful pastel colors",
    },
}
DEFAULT_STYLE = "american"
