# TableJudge app image. Used by docker-compose.yml locally and for production, where the
# host supplies the settings in .env.example as environment variables.
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim

# The virtual environment is outside /app so that syncing code never touches it.
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 1000 app && install -d -o app -g app /app
WORKDIR /app

# Dependencies first: this layer is rebuilt only when they change.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache

COPY --chown=app:app . .
USER app

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=60s --retries=6 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]

# Set up the tables, storage bucket and Ludo (all safe to re-run), then start the app with one
# worker: chat and page sessions live in this process's memory. docker-compose.yml replaces this.
CMD ["sh", "-c", "python scripts/setup_db.py && python scripts/setup_storage.py && python scripts/seed_ludo.py && exec uvicorn table_judge.web.main:app --host 0.0.0.0 --port 8000"]
