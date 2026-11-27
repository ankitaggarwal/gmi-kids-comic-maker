# GMI Kids Comic Maker

Turn a short story into a finished comic book. Write a few sentences, pick an art style and a length,
and get lettered comic pages plus a PDF. Built on AI models from [GMI Cloud](https://www.gmicloud.ai/).

**Try it:** https://comics.46-225-173-254.sslip.io

## How it works

1. **Script.** An LLM turns the story into a comic script: characters, panels and dialogue.
2. **Characters.** The image model draws a character sheet first.
3. **Panels.** Each panel is drawn using the character sheet as a reference, so characters look the same in
   every panel. The panels contain no text.
4. **Quality check.** A vision model checks each panel for wrong characters, extra limbs or stray text, and
   bad panels are redrawn automatically.
5. **Lettering.** Speech bubbles and captions are drawn by code, so the spelling is always correct.
6. **Book.** The panels are laid out on pages with a cover and saved as images and a PDF.

On the website you can watch the panels appear live, redraw a single panel, edit any bubble's text,
and find past comics under "My comics".

```
Browser → web.py (website) → api.py (generation, holds the keys) → GMI Cloud
```

| Path | What it is |
|---|---|
| `web.py`, `web/static/` | the website |
| `api.py` | internal API: jobs, limits, files |
| `comic/pipeline.py` | the steps above |
| `comic/lettering.py` | speech bubbles and page layout |
| `prompts/` | the prompts |

## Run it

You need a [GMI Cloud](https://www.gmicloud.ai/) API key and Docker.

```bash
cp .env.example .env          # add GMI_API_KEY and the two random secrets
docker compose up --build     # then open http://localhost:8080
```

To try the comic pipeline without the website:

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
.venv/bin/python make_comic.py "Your story here..." kids short
```

Styles are `american`, `manga` and `kids`. Lengths are `short` (4 panels), `medium` (8) and `long` (12).

## Editing prompts

The prompts are in `prompts/*.json`. Edit them and restart the app.

Optionally, set `BRAINTRUST_API_KEY` to manage the prompts in [Braintrust](https://www.braintrust.dev/)
instead:

1. Run `python prompts_sync.py push` once to upload them.
2. Edit and version them in the Braintrust UI, then assign a version to the `production` environment.
   The app picks it up within a minute.

Every comic is also logged there with its quality scores and 👍/👎 feedback.

## License

Code: MIT, see [LICENSE](LICENSE). Fonts in `assets/fonts/` keep their own SIL Open Font License, included next to each font.

## Deploy (Fly.io)

Every push to `main` deploys to Fly.io through `.github/workflows/fly-deploy.yml` (needs the `FLY_API_TOKEN`
repo secret). `fly.toml` runs the API and the website on one machine, keeps comics and usage limits on a
volume, and sets the spend limits. Secrets are set once with `fly secrets set`; see `.env.example` for the names.
