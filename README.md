# table-judge
TableJudge is a mobile-friendly rules assistant. It answers board game rules questions with answers cited from the publisher's own rulebook, and publishers add their rulebooks through a reviewed ingestion flow.

[`submissions/`](submissions/) holds the AI Engineering Bootcamp Certification Challenge write-up, one file per task (`TASK1.md` to `TASK7.md`).

## Run it locally

You need [Docker](https://docs.docker.com/get-docker/) (Compose 2.24 or newer) and an [OpenRouter API key](https://openrouter.ai/keys).

```bash
cp .env.example .env        # then set OPENAI_API_KEY
docker compose up --build
```

Open http://localhost:8000, continue as a guest or sign up, and ask about Ludo, which is built in. To add your own game, sign up as a publisher and upload its rulebook. That's the whole setup: the tables and storage bucket are created for you, and it works without a Supabase account.

| Service | What it does |
|---|---|
| `app` | TableJudge (`Dockerfile`) |
| `setup` | Runs `scripts/setup_db.py`, `scripts/setup_storage.py` and `scripts/seed_ludo.py`, then exits. It runs on every start, so changes to `schema.sql` are applied. |
| `db` | Postgres 17 with pgvector |
| `storage` | Supabase's own [Storage server](https://github.com/supabase/storage), with the same API as in production, keeping files in a Docker volume |

- **Supabase is never touched.** Compose sets the database and storage addresses itself, whatever `.env` says.
- **Edit code live:** `docker compose up --build --watch` copies your edits into the running app, which restarts itself.
- **Your data is kept** between runs. `docker compose down` stops everything; `docker compose down -v` also **deletes** all local accounts, rulebooks and chats.
- **Port 8000 or 54329 is taken?** Set `APP_PORT` (the app) or `DB_PORT` (the database) in `.env`.
- **Look at the database:** `docker compose exec db psql -U postgres tablejudge`
- The keys and passwords in `docker-compose.yml` are for local use only. Don't deploy that file.

One server runs everything:

- `/chat`: the Chainlit rules chat for signed-in users (`web/chainlit_app.py`). `/` and `/chat` redirect to `/chat/`, where Chainlit is mounted.
- `/signin` and `/signup`: account pages (`web/auth_pages.py`). Opening the chat signed out leads here.
- `/publishers`: the publishing page (`web/publishers.py`), opened from the "I am a publisher" button. It needs a publisher account.

Answers come from a LangChain agent that calls a GPT mini model through the OpenAI SDK. By default it goes through OpenRouter. To use a different OpenAI-compatible endpoint or model, set `OPENAI_BASE_URL` and `OPENAI_MODEL` in `.env`. Each variable is described in `.env.example`.

The code is the `table_judge` package (`web` → `agent` → `knowledge` and `ingestion` → `core`). [AGENTS.md](AGENTS.md) maps every module.

## Production

Production uses Supabase for the database and files, and the same `Dockerfile`, hosted on Render with `render.yaml`. The image listens on port 8000 with a health check at `/healthz`. Run one instance with one worker, and run `scripts/setup_db.py` after pulling changes. See [docs/production.md](docs/production.md) for Render, Supabase, LangSmith and Sentry.

## Tests

```bash
docker compose up -d db
uv run pytest
```

The tests use a scripted model and a fake Tavily, so they cost nothing and need no keys. They use their own local database, `tablejudge_test`, and refuse to run against any other computer.

## Evals

Evals check the real models' answers with DeepEval. **Every run calls the real models and costs money.** Start the app once first, so Ludo is there.

```bash
docker compose up -d
make eval                                                              # everything, with an HTML report
uv run --with deepeval==4.3.7 deepeval test run evals -i -k <test-name>   # one test
```

See [evals/README.md](evals/README.md) for reports, the scoring model and how to write tests.

## Docs

- [docs/features.md](docs/features.md): accounts, rulebook ingestion, cited answers, chat history, variants, asking the publisher, where to buy, long chats
- [docs/production.md](docs/production.md): Render, Supabase, LangSmith tracing, monitoring
- [docs/data-model.md](docs/data-model.md): the database tables and Storage paths
- [evals/README.md](evals/README.md): running and writing evals

## Dependencies

To add a dependency, run `uv add <package>`. This updates `pyproject.toml` and `uv.lock`, and both files should be committed.
