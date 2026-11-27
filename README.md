# GMI Kids Comic Maker

Turn a short story into a finished comic book. Write a few sentences, pick an art style and a length, and get
lettered comic pages plus a PDF. Built on AI models from [GMI Cloud](https://www.gmicloud.ai/).

**Try it:** https://gmi-kids-comic-maker.fly.dev

![A finished 4-panel comic page made by the app](docs/example-page.jpg)

*Made from one paragraph: "Priya and her grandpa build a cardboard rocket and fly to the moon." Story to PDF in
under 2 minutes, and all 4 panels passed the quality check on the first try.*

Part of [gmi-builds](https://github.com/ankitaggarwal/gmi-builds), a series of 30 projects on GMI Cloud.

---

## Why it exists

AI comics usually go wrong in two ways:

1. **The hero gets a new face in every panel.** Each image is drawn from scratch, so hair, clothes and age drift.
2. **The speech bubbles are misspelled.** Image models are bad at writing text inside a picture.

This project fixes both. It draws the cast once, first, and checks every panel against it. And it never asks the
image model to write: the bubbles are added afterwards by code.

## How it works

1. **Script.** An LLM turns the story into a comic script: characters, panels and dialogue.
2. **Cast.** The image model draws a character sheet first.
3. **Panels.** Each panel is drawn with the character sheet as a reference, so characters look the same in every
   panel. Panels contain no text.
4. **Quality check.** A vision model compares each panel with the script and the sheet. It rejects a changed face,
   a missing character, extra limbs or stray text, and the panel is redrawn (up to 2 retries).
5. **Lettering.** Speech bubbles and captions are drawn by code, placed away from the faces the vision model
   found. The words come from the script, not the image model, so they are spelled right.
6. **Book.** Panels are laid out 4 to a page with a cover, and saved as images and a PDF.

![The character sheet the app drew before any panel](docs/example-character-sheet.jpg)

## Architecture

```mermaid
flowchart LR
    U([Browser]) --> W["web.py<br/>website + visitor cookie"]
    W -->|"private token"| A["api.py<br/>jobs, limits, files"]
    A --> P["comic/pipeline.py"]
    P -->|"script, quality check"| LLM["GMI Cloud<br/>LLM + vision model"]
    P -->|"character sheet, panels"| IMG["GMI Cloud<br/>image model"]
    P --> L["comic/lettering.py<br/>bubbles, pages, PDF"]
    A --- DB[("SQLite<br/>usage + owners")]
    L --> F[("outputs/<br/>pages + PDF")]
```

Two small FastAPI apps:

| Part | What it does |
|---|---|
| `web.py`, `web/static/` | The website. Gives each visitor an anonymous signed cookie and forwards requests to the API. It never holds the GMI key. |
| `api.py` | The internal API. Runs jobs, enforces the daily limits, and only serves a comic's files to the visitor who made it. |
| `comic/pipeline.py` | The six steps above. |
| `comic/gmi.py` | Calls to GMI Cloud: an OpenAI-compatible chat endpoint for text and vision, and the request queue for images. |
| `comic/lettering.py` | Speech bubbles, captions, page layout and the PDF. |
| `prompts/` | The four prompts, as JSON. |

**Models** (defaults in `comic/config.py`, change them in `.env`):

| Job | Default model |
|---|---|
| Script and quality check | `google/gemini-3.8-flash` (falls back to `deepseek-ai/DeepSeek-V4-Flash`) |
| Character sheet and panels | `gemini-nano-banana-2.1` |

Run `python check_models.py` to see which models your GMI key can use.

**Cost:** one panel costs about $0.05-0.10 of GMI credits, including retries. A short comic has 4 panels plus the
character sheet.

---

## Tutorial: make your first comic

### On the website

1. Open https://gmi-kids-comic-maker.fly.dev.
2. Write the story in a few sentences. Name the characters and say what they look like (hair, clothes, colours).
   That is what keeps them consistent.

   ![The story form](docs/website.jpg)

3. Pick an art style (American comic, manga or kids cartoon) and a length (4, 8 or 12 panels), then press
   **Make my comic!**
4. Watch the progress: the script, then the character sheet, then each panel as it is drawn and checked.
5. When it is done, read it in the browser or download the PDF. You can also:
   - **Redraw** a single panel you don't like (uses 1 panel of your daily limit),
   - **Edit text** to change any bubble's words (free and instant, no new image),
   - find past comics under **My comics**. No account needed: they are tied to an anonymous cookie, so clearing
     cookies loses access to them.

The public demo has a small daily limit per visitor so the credits last. If it says the limit is reached, run your
own copy (below).

### On your own computer

You need a [GMI Cloud](https://www.gmicloud.ai/) API key and Docker.

```bash
git clone https://github.com/ankitaggarwal/gmi-kids-comic-maker.git
cd gmi-kids-comic-maker
cp .env.example .env          # add GMI_API_KEY and two random secrets (openssl rand -hex 32)
docker compose up --build     # then open http://localhost:8080
```

### Without the website

To try just the comic pipeline from the command line:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python make_comic.py "Your story here..." kids short
```

Styles are `american`, `manga` and `kids`. Lengths are `short` (4 panels), `medium` (8) and `long` (12). The
pages and PDF are saved in `outputs/`.

---

## Editing prompts

The prompts are in `prompts/*.json`. Edit them and restart the app.

Optionally, set `BRAINTRUST_API_KEY` to manage the prompts in [Braintrust](https://www.braintrust.dev/) instead:

1. Run `python prompts_sync.py push` once to upload them.
2. Edit and version them in the Braintrust UI, then assign a version to the `production` environment. The app
   picks it up within a minute.

Every comic is also logged there with its quality scores and thumbs-up or thumbs-down feedback.

## Spend limits

All limits are counted in panels and reset daily. Set them in `.env` (or `fly.toml`):

| Variable | Meaning |
|---|---|
| `DAILY_PANEL_LIMIT` | Per visitor |
| `IP_DAILY_PANEL_LIMIT` | Per IP address, so clearing cookies doesn't reset it |
| `GLOBAL_DAILY_PANEL_LIMIT` | For the whole site |
| `MAX_ACTIVE_COMICS` | Comics drawn at the same time; the rest wait in a queue |

## Deploy (Fly.io)

Every push to `main` deploys to Fly.io through `.github/workflows/fly-deploy.yml` (needs the `FLY_API_TOKEN` repo
secret). `fly.toml` runs the API and the website on one machine, keeps comics and usage counts on a volume, and
sets the spend limits. Secrets are set once with `fly secrets set`; see `.env.example` for the names.

## License

Code: MIT, see [LICENSE](LICENSE). Fonts in `assets/fonts/` keep their own SIL Open Font License, included next to
each font.
