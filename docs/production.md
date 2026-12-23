# Production

Paths in backticks such as `core/db.py` are inside the `table_judge/` package.

Production uses Supabase for the database and files, and the same `Dockerfile`. To host it on Render, see [Deploy on Render](#deploy-on-render). Elsewhere:

1. Set up Supabase, create the tables and bucket, and add the built-in Ludo with `scripts/seed_ludo.py` ([Supabase setup](#supabase-setup)).
2. Build the image: `docker build -t table-judge .`
3. Run it with the variables in `.env.example` set on the host. The app won't start without `AUTH_SECRET_KEY` and `CHAINLIT_AUTH_SECRET`. The image listens on port 8000 and has a health check at `/healthz`.
4. Put it behind HTTPS. Set `FORWARDED_ALLOW_IPS` to your proxy's address so the app knows requests arrived over HTTPS and marks the login cookie as Secure.

Run one instance with one worker: open chats and pages are held in that process's memory.

**After pulling changes,** run `scripts/setup_db.py` before starting the new version.

## Without Docker

With [uv](https://docs.astral.sh/uv/) you can run the app directly. It then uses whatever `.env` points to, **including your production Supabase project**:

```bash
uv sync
uv run python scripts/setup_db.py      # create or update the database tables
uv run python scripts/setup_storage.py # create the private Storage bucket, or update its settings
uv run python scripts/seed_ludo.py     # add Ludo, the built-in game, if it isn't there
uv run uvicorn table_judge.web.main:app --reload
```

## Deploy on Render

`render.yaml` is a Render Blueprint for one web service on the **free** plan, in Frankfurt, near the Supabase project. The image's command runs `setup_db.py`, `setup_storage.py` and `seed_ludo.py` before the app on every start, because the free plan has no pre-deploy step. Leave the service's **Docker Command** setting empty.

1. Set up a Supabase project (next section). You don't need to run the scripts: each start does.
2. Push the repo to GitHub.
3. In Render, choose **New → Blueprint** and pick the repo. Fill in the values it asks for, from your `.env` (use the Supabase **session pooler** URI). Render generates `AUTH_SECRET_KEY` and `CHAINLIT_AUTH_SECRET` itself.
4. In LangSmith, make sure both agents have a `production` environment, or traces won't appear.

Each push to the main branch deploys again. Values Render asked for are only asked once: change them later under the service's **Environment** tab.

On the free plan:
- The app sleeps after about 15 minutes without visitors and takes about a minute to wake. Open chats are cut off then; saved chats are kept.
- It has 512 MB of memory. The app uses about 230 MB, so converting a large PDF can run out. For more, change `plan:` in `render.yaml` (for example `starter`).
- There are no cron jobs, so run `scripts/delete_old_guests.py` by hand now and then.
- Guests can chat without limits, and every question costs model credits. Consider a spending limit on your OpenRouter key.

## Supabase setup

For production only. Accounts, chats, games, rulebooks, chunks and embeddings are stored in Supabase Postgres, and uploaded PDFs, their Markdown and page images in Supabase Storage. Set these:

| Variable | Where to find it |
|---|---|
| `SUPABASE_DB_URL` | Project → **Connect** → **Session pooler** → URI, with your database password (details below) |
| `SUPABASE_URL` | Project Settings → API → Project URL (`https://<project-ref>.supabase.co`) |
| `SUPABASE_SECRET_KEY` | Project Settings → API Keys → a **secret** key (`sb_secret_…`), or the legacy `service_role` key. It's server-side only, because it bypasses RLS. |
| `SUPABASE_STORAGE_BUCKET` | The bucket name, `rulebooks` by default |

You also need to set up a few things in Supabase. The two scripts do all of it:

1. **pgvector:** `scripts/setup_db.py` runs `create extension if not exists vector with schema extensions`, which the `postgres` role is allowed to do. You can also turn it on under Database → Extensions → `vector`.
2. **Tables:** `scripts/setup_db.py` creates them (see the [data model](data-model.md)).
3. **Storage bucket:** `scripts/setup_storage.py` creates a **private** `rulebooks` bucket that accepts PDF and Markdown files up to 50 MB. You can also create it under Storage → New bucket with "Public" turned off.
4. **Built-in game:** `uv run python scripts/seed_ludo.py` adds Ludo. It needs `OPENAI_API_KEY` for the embeddings.

### Connecting to Postgres

1. **Get the connection string.** In the Supabase dashboard, open your project and choose **Connect**, then **Session pooler**, and copy the URI. Put your database password into it and set it as `SUPABASE_DB_URL` in `.env`:
   ```
   SUPABASE_DB_URL=postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:5432/postgres?sslmode=require
   ```
   - Use the session pooler. The **Direct connection** host (`db.<project-ref>.supabase.co`) is IPv6-only, so it doesn't work on many networks.
   - The transaction pooler (port 6543) also works, because the app turns off prepared statements.
   - The variable isn't called `DATABASE_URL` because Chainlit reads that name for its own chat-history storage.
   - If your password contains special characters such as `@`, `:` or `/`, URL-encode them.
2. **Create the tables:**
   ```bash
   uv run python scripts/setup_db.py
   ```
   It runs `schema.sql`, in which everything is `if not exists`, so it's safe to re-run. If the tables are missing, the app logs an error at startup telling you to run it.

**Changing the schema:** to add a table, column or index, add it to `schema.sql` with `if not exists` (`add column if not exists` for a column). It's applied on the next start. To rename or remove something, also run a one-off SQL statement on each database (in Supabase's SQL Editor, and locally with `docker compose exec db psql -U postgres tablejudge`).

Row-level security is enabled on every table, with no policies. Supabase exposes tables in the `public` schema through its REST API using the project's public anon key, and RLS keeps password hashes and rulebook content out of that API. The app connects as the `postgres` role, which bypasses RLS.

## LangSmith tracing

Every agent run is traced to LangSmith in the environment `LANGSMITH_AGENT_ENVIRONMENT` (`local`, `development`, `staging` or `production`). Chat runs go to the agent `LANGSMITH_AGENT_ID` and ingestion runs to `LANGSMITH_INGESTION_AGENT_ID`, both under the same API key. Set each deployment's environment in its own `.env`.

Before the first run, create both agents in LangSmith. Agents must exist before they can receive traces. This step needs a key that can create projects, and it's safe to re-run:

```bash
docker compose run --rm setup python scripts/create_langsmith_agents.py   # or, without Docker: uv run python scripts/create_langsmith_agents.py
```

Agent environments are a LangSmith beta feature and must be enabled for your workspace. Don't also set `LANGSMITH_PROJECT`, because LangSmith stops tracing when both are set. Set `LANGSMITH_API_KEY` to send traces, or `LANGSMITH_TRACING=false` to turn tracing off.

## Monitoring

Set `SENTRY_DSN` to send errors and response times to [Sentry](https://sentry.io); without it, errors only go to the log. Entries say what failed or how long it took, and where in the code. They leave out messages, request contents, cookies, query strings and variables (`core/monitoring.py`).

- **Response times (p50, p95 and so on)** are in Sentry's performance and trace pages. Each request is listed by its route, and each chat question as **Chat answer**, from sending it to the finished answer. Health checks, page files and the chat's open connection aren't timed. For the time each model call and search takes, use LangSmith.
- **`SENTRY_TRACES_SAMPLE_RATE`** is the share that is timed: `1` (the default) is all of them, `0.1` is one in ten.
- **`LOG_LEVEL`** is `DEBUG`, `INFO` (the default, includes every request), `WARNING` or `ERROR`. Libraries only log warnings and errors at any level, because their detailed logs can contain what players write.

Restart the app after changing these.
