FROM python:3.11-slim
LABEL app=comiccraft
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY comic/ comic/
COPY assets/ assets/
COPY prompts/ prompts/
COPY web/ web/
COPY api.py web.py make_comic.py check_models.py prompts_sync.py ./
# Run as an unprivileged user (uid 1000, the usual first user on Linux, so mounted folders stay writable).
RUN useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin app && mkdir -p outputs data && chown app:app outputs data
USER app
# Secrets come from the environment (see docker-compose.yml); nothing secret is baked into the image.
CMD ["uvicorn", "web:app", "--host", "0.0.0.0", "--port", "8080"]
