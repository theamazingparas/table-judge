# table-judge
TableJudge is a mobile-friendly rules assistant. It answers board game rules questions with answers cited from the publisher's own rulebook, and publishers add their rulebooks through a reviewed ingestion flow.

## Certification submission

[`submissions/`](submissions/) holds the write-up for the AI Engineering Bootcamp Certification Challenge, one file per task:

- [Task 1: Discover](submissions/TASK1.md): the problem statement; why it's a problem (who has it, how they handle it today, why that isn't good enough, scale); the current-state workflow diagram; success criteria (quality bar, latency, cost, data sensitivity, human in the loop); the evaluation seed set (34 chat tests from `evals/seed/table_judge.yaml`, plus the ingestion checks); and a business metric.
- [Task 2: Design](submissions/TASK2.md): the solution in one sentence; which parts are a fixed workflow and which need an agent; the harness specification (models, framework, instructions, agent tools, context management, memory, control flow, human in the loop); the agent workflow diagram, a LangGraph agent with its tools and memory; the infrastructure diagram, with why each component was chosen and the alternatives considered; and the core requirements.
- [Task 3: Data](submissions/TASK3.md): the data sources (the Frootokri and FIDE chess rulebooks, Wikipedia's Ludo article, house-rule variants, publisher clarifications) and the live Tavily search for where to buy; how they work together in one request and when the agent uses each; the chunking and indexing strategy (one vision-model ingestion path with a publisher check, section-aware chunks with page ranges, `text-embedding-3-small` in pgvector); and data governance.
- [Task 4: Build](submissions/TASK4.md): the end-to-end agentic RAG prototype (agent, stack, models, memory, the Tavily tool and the features to try); the public deployment on Render, for phone and laptop; LangSmith traces of a chat turn and an upload, with screenshots in `submissions/images/`; and how the repo is ready for agents (README, AGENTS.md, no secrets, licence).

The other tasks will be added here as they're written.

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

## Code layout

The app is the `table_judge` package, laid out like LangGraph's agent templates with the web app around it. Paths in this README are inside `table_judge/`.

| Folder | What's in it |
|---|---|
| `web/` | The FastAPI app (`main.py`), the Chainlit chat (`chainlit_app.py`), citations, and the NiceGUI sign-in and publisher pages |
| `agent/` | The chat agent: `graph.py` builds it, `prompts.py`, `context.py` (who is asking), `context_limits.py`, and `tools/` (rulebooks, variants, clarifications, where to buy) |
| `knowledge/` | The LangGraph store for variants and publisher clarifications (`store.py`), embeddings and rulebook search |
| `ingestion/` | PDF → page images → Markdown (vision model) → chunks |
| `core/` | Settings (`config.py`), database, Storage, accounts, chat history, Sentry and logging |

Imports go one way only: `web` → `agent` → `knowledge` and `ingestion` → `core`. `scripts/`, `tests/` and `evals/` stay at the top, next to `schema.sql`.

## Production

Production uses Supabase for the database and files, and the same `Dockerfile`. To host it on Render, see [Deploy on Render](#deploy-on-render). Elsewhere:

1. Set up Supabase, create the tables and bucket, and add the built-in Ludo with `scripts/seed_ludo.py` (next section).
2. Build the image: `docker build -t table-judge .`
3. Run it with the variables in `.env.example` set on the host. The app won't start without `AUTH_SECRET_KEY` and `CHAINLIT_AUTH_SECRET`. The image listens on port 8000 and has a health check at `/healthz`.
4. Put it behind HTTPS. Set `FORWARDED_ALLOW_IPS` to your proxy's address so the app knows requests arrived over HTTPS and marks the login cookie as Secure.

Run one instance with one worker: open chats and pages are held in that process's memory.

**After pulling changes,** run `scripts/setup_db.py` before starting the new version.

### Without Docker

With [uv](https://docs.astral.sh/uv/) you can run the app directly. It then uses whatever `.env` points to, **including your production Supabase project**:

```bash
uv sync
uv run python scripts/setup_db.py      # create or update the database tables
uv run python scripts/setup_storage.py # create the private Storage bucket, or update its settings
uv run python scripts/seed_ludo.py     # add Ludo, the built-in game, if it isn't there
uv run uvicorn table_judge.web.main:app --reload
```

### Deploy on Render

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
2. **Tables:** `scripts/setup_db.py` creates them (see Data model).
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

### Data model

Our own tables have audit columns: `created_at`, `updated_at` (kept current by a trigger), `created_by` and `updated_by`. The last two point to `"User".account_id`. The tables whose names start with a capital are Chainlit's: it fixes their table and column names, so they need quotes in SQL.

| Table | What it holds |
|---|---|
| `"User"` | Accounts, in Chainlit's users table plus our columns. `account_id` is the number our other tables point to; `id` is Chainlit's own ID. `identifier` is the username, and `company_name` is set for publishers. `metadata` is sent to the browser, so never put anything private there. |
| `games` | One row per publisher and game name (`publisher_id → "User".account_id`). The company comes from the publisher's user row. |
| `rulebooks` | One row per uploaded PDF. It holds `game_id`, the original file name and size, and the bucket. It also holds `pdf_path`/`pdf_object_id` and `markdown_path`/`markdown_object_id` for the two files in Storage. `page_count` is the PDF's page count. Its `status` runs `uploading → rendering → converting → chunking → embedding → ready`, or `failed` with `error_message`. |
| `rulebook_pages` | One image per PDF page (`rulebook_id → rulebooks`, cascade): `page_number` (physical PDF page, first = 1), `storage_path`/`storage_object_id`, `mime_type`, `width`, `height`. Unique per rulebook and page. |
| `rulebook_chunks` | Section-aware chunks. `id` is the chunk ID. Each row has `game_id`, `game_name`, `chunk_index`, `section_path` (the heading trail), `content`, `page_start`/`page_end` (PDF pages, always within `1..page_count`, matching `rulebook_pages.page_number`), and `metadata`. |
| `chunk_embeddings` | One `vector(1536)` per chunk and model (`chunk_id → rulebook_chunks`), with `metadata` holding the chunk ID, game and pages. It has an HNSW index for cosine search. |
| `store`, `store_vectors` | Variants, in tables that LangGraph's Postgres store creates and upgrades itself (it also has `store_migrations` and `vector_migrations`). `prefix` is the namespace: `games.{game_id}.variant_names` holds each variant's `name` and creator (`created_by`), and `games.{game_id}.variants.{variant_id}` its rules (`fact`). There's no foreign key to `games`, so deleting a game must also clear its namespaces. |
| `"Thread"`, `"Step"`, `"Element"`, `"Feedback"` | Saved chats, written by Chainlit: one row per chat (`"userId" → "User".id`), its messages and tool steps, and the page images shown (their address, not a copy). `"Feedback"` stays empty. Deleting a chat deletes its rows. |
| `checkpoints`, `checkpoint_blobs`, `checkpoint_writes` | The agent's memory of each chat, in tables LangGraph creates and upgrades itself (it also has `checkpoint_migrations`). `thread_id` is the chat's `"Thread".id`. |

Files in Storage go to `games/{game_id}/rulebooks/{rulebook_id}/{name}.pdf` and `.md`, and page images to `…/{rulebook_id}/pages/0001.webp`, `0002.webp`, ….

## Accounts

- **Sign up** (`/signup`) asks for name, username and password. The name is shown to other players on variants the user creates. Ticking **I'm a publisher** also asks for a company name.
  - Usernames are 3–32 characters of lowercase letters, digits, `_` or `-`, and are unique.
  - Passwords need at least 8 characters, and are stored as Argon2 hashes.
- **Publishing needs an account.** Signed-out visitors on `/publishers` get **Sign in** and **Sign up as a publisher** buttons, and come back to `/publishers` afterwards. Players without a company can add one on `/publishers` to become publishers. Uploads are checked on the server, and the uploader is recorded as `created_by` on the game, rulebook, chunks and embeddings, and in the LangSmith trace.
- **The chat needs an account or a guest session.** Opening it signed out leads to `/signin` and back. The user's ID is added to chat traces.
- **Guests** choose **Continue as guest** on `/signin`. They can ask questions, use existing variants and get buying links, but can't create or change variants or publish. Each guest gets a `"User"` row called `guest:…` that nobody can sign in to again, so their chats can't be opened after they sign out or after 14 days. There's no limit yet on how many questions guests can ask, and each one uses paid model calls.
  - To delete guests older than 30 days, with their chats, run `scripts/delete_old_guests.py`. Nothing runs it for you, so schedule it (daily, for example) in production:

    ```bash
    docker compose run --rm setup python scripts/delete_old_guests.py   # or, without Docker: uv run python scripts/delete_old_guests.py
    ```
- **Signing out** is in the user menu at the top right of the chat. `public/custom.js` sends players from Chainlit's own login page to ours, and `public/custom.css` holds the phone layout and hides the feedback buttons and Chainlit's "Built with" line. `chainlit.md` is empty on purpose: any text in it brings back the Readme button.
- **There is one session** for the chat and all other pages: Chainlit's signed, HTTP-only login cookie, which our sign-in page issues. It lasts 14 days (`user_session_timeout` in `.chainlit/config.toml`) and holds only the username and name. It's signed with `CHAINLIT_AUTH_SECRET`, and changing that signs everyone out. `AUTH_SECRET_KEY` signs the one-time token that completes a sign-in. Generate each with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
- **The superuser**, `admin@tablejudge`, is created by `scripts/seed_ludo.py` and owns the built-in Ludo (`seed_data/`, a Wikipedia article: see `seed_data/NOTICE.md` for its licence). It's a publisher account with one extra power: on `/publishers` it sees every publisher's rulebooks and can delete any of them. Nobody can sign in to it until you set `SUPERUSER_PASSWORD`; run the script again (Docker does on every start) to apply a change.
- **Not included yet:** password reset, email verification and protection against repeated sign-in attempts.

## Rulebook ingestion

On `/publishers`, a signed-in publisher enters the game's name and uploads a rulebook PDF (up to 50 MB). The page shows each step of the pipeline (`ingestion/pipeline.py`) as it runs:

1. **Upload PDF to storage:** the original PDF is stored in the Supabase bucket.
2. **Capture page images** (`ingestion/page_images.py`): every page is rendered with [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) (PDFium, the engine in Chrome's PDF viewer: a pip wheel with no system dependencies, Apache/BSD licensed) at 144 dpi, capped at 1600 px wide, saved as WebP and uploaded next to the PDF. Each page gets a `rulebook_pages` row. A corrupt or password-protected PDF is rejected before anything is uploaded.
3. **Convert to Markdown:** a separate LangChain agent (`ingestion/vision.py`) sends the whole PDF to a vision model, `INGEST_VISION_MODEL` (default `openai/gpt-5`). It produces Markdown with headings that follow the rulebook's sections, a `<!-- page: N -->` marker for each page, and written descriptions of diagrams, icons and examples. This step usually takes a few minutes. The page then shows the Markdown in an editor: the publisher fixes anything the model got wrong and clicks **Continue**, and their version is what gets stored next to the PDF, split and indexed.
4. **Split into sections** (`ingestion/chunking.py`): LangChain's `MarkdownHeaderTextSplitter` splits at `#`–`####` headings. Sections over 1,500 characters are split again with `RecursiveCharacterTextSplitter`. Each chunk keeps its heading trail and its PDF page range, taken from the page markers. Ranges are fitted into the PDF's real pages, so every chunk maps to page images; pages with no marker (usually blank) are reported in the step's detail.
5. **Create embeddings** (`knowledge/embeddings.py`): `EMBEDDING_MODEL` (default `openai/text-embedding-3-small`, 1536 dimensions) embeds each chunk together with its heading trail. It uses the same endpoint as the chat by default; set `EMBEDDING_BASE_URL` and `EMBEDDING_API_KEY` to use another one.
6. **Save to database:** chunks and their vectors are written in one transaction, and the rulebook becomes `ready`.

If a step fails, the page shows the error, the rulebook is marked `failed`, and the PDF (and any page images) stay in storage.

**Your rulebooks:** below the upload, `/publishers` lists the publisher's rulebooks with their status, pages and sections. The delete button, after a confirmation, removes the rulebook with its sections, embeddings, page images and files in storage (`delete_rulebook` in `ingestion/pipeline.py`). When it's the game's last rulebook, the game and players' variants for it go too. Old chat answers keep their text, but their page images stop loading. Deleting the built-in Ludo only lasts until the next start, which adds it back.

**Traces:** each upload is one LangSmith trace under `LANGSMITH_INGESTION_AGENT_ID`. The PDF itself is left out of it, replaced by its size: a few MB of base64 made trace uploads time out.

**Search** (`knowledge/search.py`): `search_chunks(question, game_id, k)` embeds the question with the same model and returns the nearest chunks for that game by cosine distance. It uses pgvector's `<=>` operator through the HNSW index, with `hnsw.iterative_scan` so the game filter still returns `k` results. The chat agent reaches it through the `search_rulebook` tool (below). Keyword or BM25 search isn't included.

## Chat: grounded answers

The chat agent (`agent/graph.py`) answers from ingested rulebooks. Two tools in `agent/tools/rulebooks.py` cover the rulebooks:

- **`list_games()`**: every game, from any publisher, with at least one rulebook in `ready` status, with its `game_id`. All players can search every publisher's games.
- **`search_rulebook(game_id, query)`**: the top `RULEBOOK_SEARCH_TOP_K` passages (default 6) for the query in that game's rulebooks, each with a short `ref` (the first 8 hex digits of its chunk ID), section trail and pages.

The system prompt has the agent identify the game (asking if it's unclear), search before every rules answer (rephrasing up to 3 times), answer only from the returned passages keeping each rule's conditions, and cite each claim with the passage's ref as `[ref:a1b2c3d4]`. If the rulebook doesn't cover a question it says so instead of guessing.

**Citations with page images** (`web/citations.py`): when the answer has finished streaming, the app replaces each ref with a numbered footnote `[1]`, adds a **Sources** list (section and pages for each cited passage), and shows pictures of the cited PDF pages inline under the answer, in citation order, up to `CITATION_MAX_PAGES` (default 4). Refs the model made up are dropped. The app serves the images from the private bucket at `/rulebooks/{id}/pages/{n}`, to signed-in users only. If a page has no image, the answer and sources still show. In the chat, each tool call shows as a collapsible step with its query and what it found. Tool calls are part of the chat's LangSmith trace.

## Chat history

Signed-in users have a sidebar with their own past chats. They can search, rename and delete them, and reopen one to carry on where they left off. Two libraries do the saving, joined by the chat's thread ID (`core/chat_history.py`):

- **What's on screen** is saved by Chainlit's own `ChainlitDataLayer`. Our subclass changes three small things: it opens at most 3 database connections, deletes the agent's memory along with a chat, and stops a deleted chat from coming back when its tab closes.
- **What the agent remembers** is saved by LangGraph's `AsyncPostgresSaver`, so follow-up questions work in a reopened chat, even after a restart. If a player pressed Stop during a search, the unfinished tool call is closed before the next question, because models reject a conversation with an unanswered call.

Chainlit checks that a chat belongs to the user before opening, renaming or deleting it. Page images in saved chats use our own address, `/rulebooks/{id}/pages/{n}`, which needs a signed-in user and reads the image from storage, so they don't expire.

- Chats are kept until the user deletes them. Attached files aren't saved, and the agent doesn't read them.
- Chainlit logs `No storage client configured` for each page image. That's expected: the images are already in our storage.
- Chainlit is pinned in `pyproject.toml`. When upgrading it, check that its tables still match those in `schema.sql`, and whether `fix_reopening_on_page_load` is still needed.

## Variants

A variant is a player's own named set of rules for one game, such as *Friday Club Ludo*. Any signed-in player can make one by asking in chat, for example *"Create a variant of Ludo called Friday Club Ludo, where three sixes in a row don't end your turn."* Everyone can see and use it, with its creator's name on it. Only its creator can change it.

With a variant active, answers give the official ruling first, then the variant's rules that apply, labelled with its name. Without one, only official rules count. Each chat has at most one active variant, and keeps it when reopened.

| Tool (`agent/tools/variants.py`) | Who can use it |
|---|---|
| `list_variants`, `choose_variant`, `recall_game_facts` | Everyone |
| `create_variant` | Every signed-in player, up to 20 variants |
| `remember_game_facts`, `forget_game_facts` | The variant's creator, up to 50 rules of 500 characters. Without a variant, they save publisher clarifications (below). |

- **Storage** (`knowledge/store.py`): LangGraph's `AsyncPostgresStore`, on the app's own connection pool, with one namespace per variant and the same embedding model as the rulebooks. The active variant is part of the agent's memory of the chat.
- **Authorization:** the tools never take a user as an argument, because the model writes arguments and could be talked into a fake one. `web/chainlit_app.py` reads the session cookie on every message and passes the user as run context (`agent/context.py`), and the tools compare it with the variant's creator before writing.
- **Players' text can't pose as official:** links and the app's own citation codes are removed from names and rules when they're saved.
- **Limits and unique names are checked by the app, one save at a time.** The store can't do it, so this relies on running one instance.

## Asking the publisher

When neither the rulebook nor an earlier clarification settles a rule, the bot offers to send the question to the game's publisher. Anyone can send one, guests too, with up to 3 waiting per chat and 10 per account (`ask_publisher` in `agent/tools/clarifications.py`). Questions are saved in the `clarifications` table.

1. **Notification:** the publisher sees "N player questions" on `/publishers`, and a line in the chat greeting. Both lead to `/publishers/questions`, which lists their games' questions; the superuser sees everyone's.
2. **Clarify** (`/clarify/{id}` in `web/main.py`) opens a new chat attached to that question, using a short-lived signed cookie that `web/chainlit_app.py` reads when the chat starts. Once the question has a chat, the button becomes **Open chat** and goes back to it.
3. **In that chat** the publisher answers. The bot asks a follow-up when the answer is vague or conflicts with the rulebook, then saves the ruling with `remember_game_facts` (no variant) and marks the question answered with `finish_clarification`. Only the game's publisher or the superuser can save one; the tools check the signed-in user.
4. **From then on**, `recall_game_facts(game, query)` is called with every rules search. It returns the closest clarifications (all of them without a query) and the active variant's rules. Answers give a clarification right after the rulebook's ruling, as "**Publisher clarification:**".

Clarifications are stored like variant rules, under `("games", "<game_id>", "facts")` in the same LangGraph store, with the same embedding model. Deleting a game's last rulebook deletes its questions and clarifications too. The player who asked isn't notified; their next question on that rule gets the answer.

## Where to buy

When a player asks where to buy a game, the agent searches the websites you approve, using [Tavily](https://tavily.com), and links to the pages it finds. It never shows other websites, prices or stock. To turn it on:

1. **Set `TAVILY_API_KEY`** in `.env`.
2. **List the websites in `approved_websites.txt`,** one address per line. The list is the same for every game, so don't list games:
   ```
   # Lines starting with # are ignored
   https://www.example.com
   https://shop.example.org
   ```
   `https://www.example.com` also covers its other subdomains, such as `uk.example.com`.
3. **Restart the app.** The list is read once, at startup. With Docker, run `docker compose up --build`.

Lines that aren't valid addresses, or are there twice, are skipped with a message in the log. Without a key or any valid address, the agent says buying links aren't available, and nothing is searched.

`agent/tools/where_to_buy.py` uses Tavily's own LangChain tool, locked to your list. Each question makes one advanced search (2 Tavily credits), because basic ones miss many product pages. Every result is checked against the list again, and the agent never sees the page's text. It picks results by a code that the app turns into the link, and any other link in an answer is removed, including ones quoted from a rulebook. Links already shown in saved chats stay there if you later remove their website.

## Long chats

The model doesn't get the whole chat with every question (`agent/context_limits.py`, using LangChain's middleware):

- **Past `CONTEXT_EDIT_TOKENS`,** results of earlier questions' lookups are left out. The current question's are always sent in full.
- **Past `CONTEXT_SUMMARY_TOKENS`,** older messages are replaced by a short summary, and the last 20 are kept. If the summary fails, the question is answered without it.

Players see every message, and each ruling is looked up in the rulebook again. To compare costs with the feature on and off, run this. It asks a **paid** model 60 questions and reads the costs from LangSmith:

```bash
docker compose run --rm setup python scripts/measure_context_costs.py --game "Ludo"
```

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

## Tests

```bash
docker compose up -d db
uv run pytest
```

The tests use a scripted model and a fake Tavily, so they cost nothing and need no keys. They use their own local database, `tablejudge_test`, and refuse to run against any other computer.

For checks done by hand in the app (guests, memory, variants, refusals), see [TESTING.md](TESTING.md).

## Evals

Evals check the quality of the real models' work with [DeepEval](https://deepeval.com). **Every run calls the real models and costs money.** They use the local Docker database, never Supabase, and need `OPENAI_API_KEY` for OpenRouter. Start the app once first, so Ludo is there.

```bash
docker compose up -d
# everything, 4 at a time, with an HTML report
uv run --with deepeval==4.3.7 --with pytest-html==4.2.0 deepeval test run evals -i -n 4 --dist loadgroup \
  --html=evals/reports/report-$(date +%F-%H%M).html --self-contained-html
uv run --with deepeval==4.3.7 deepeval test run evals/test_ingestion.py -i        # one set
uv run --with deepeval==4.3.7 deepeval test run evals -i -k reopen-remembers      # one test
```

Each run prints a results table and saves a dated JSON file in `evals/reports/`, which git ignores. It holds every test's conversation or facts, the passages found, the scores and the reasons. `-i` keeps a test's other scores if the scoring model fails on one.

With `--html`, the run also writes an HTML report you can open in a browser. Filter it by passed or failed, and open a test to see its scores with the reasons, and its conversation: who asked, in which chat, the reply, how long it took and its LangSmith trace. A test that stops before scoring, such as one with a mistyped step or a missing PDF, appears there with its error, but not in the JSON.

**Latency and traces:** every reply's `metadata` in the JSON holds `user`, `chat`, `latency_ms` (time to the whole answer, searches included) and `trace_id` (its LangSmith run). Each test's `metadata` has the question count, total and slowest time, and `eval_run`. In LangSmith, eval traces are tagged `eval` and carry `eval_run`, `eval`, `user` and `chat` in their metadata, so you can filter one run, one test or one player.

DeepEval is loaded only by these commands, because it needs older versions of some packages. `EVAL_MODEL` is the model that scores the answers: `anthropic/claude-haiku-5.5` by default, which is fast and cheap. For a run you want to rely on, such as before a release, set a stronger one like `openai/gpt-5`. Runs are tagged `eval` in LangSmith. The scoring model's calls are traced too, as "DeepEval judge" with the tag `judge`: open them to see each prompt, reply and how long it took, which is where a slow run spends its time. A full run makes a few hundred of them. Scores vary a little between runs, so look into a failure before treating it as a bug.

To add your own, edit the files in `evals/seed/`; every test needs a unique `name`.

**`ingestion.yaml`:** checks, each a PDF (`pdf:`) and a list of facts (`facts:`) that must be in its converted text. A check passes only if all of them are found.

| Field | Meaning |
|---|---|
| `input` | Path to the PDF, from the project folder |
| `context` | List of facts, one short sentence each |

The conversion leaves out page headers and footers, page numbers, contents pages and decorative art, so don't list facts that appear only there.

**`table_judge.yaml`:** chats, as steps. The real agent replies to each question, then the whole test is scored on whether the replies are right and are supported by the passages it found. The same tests, written for a person to try by hand, are in [TESTING.md](TESTING.md).

```yaml
- name: reopen-remembers
  steps:
    - new_chat: a
    - ask: what can I do on my turn in frootokri?
      page: 2
    - new_chat: a
    - ask: how many pawns in chess?
    - reopen_chat: a
    - ask: can one of my picks be a rock?
  expected: |
    1. take a tokri, pick two fruits or gather all rocks. 2. eight. 3. back in the frootokri chat: no.
```

| Step or field | Meaning |
|---|---|
| `new_chat: <user>` | A fresh chat as that user, with no memory |
| `reopen_chat: <user>` | Back to that user's previous chat, as after a reload |
| `clarify: <game>` | The game's publisher opens the question sent to them earlier in this test, in a new chat, as the Clarify link does. Later `ask`s in it are the publisher's. |
| `ask: <text>` | A question in the current chat. Add `page: <n>` if the reply must cite that PDF page, or `page: [<n>, <m>]` if it needs several parts of the rulebook and must cite every one. An `ask` before any chat starts one as `guest`. |
| `expected` | What the replies must get right, numbered by `ask` |
| `settings` | Optional app settings for this test only, e.g. `CONTEXT_SUMMARY_TOKENS: 3000` |
| `where_to_buy: true` | Runs the test with the real Tavily search, using `TAVILY_API_KEY` from `.env` (other tests have no buying links). Skipped without a key. Replies are judged as the chat shows them, with buying codes turned into links. |

Users whose name starts with `guest` are guests; two different guest names are two different guests. Any other name (`a`, `b`) is a signed-in account `eval@<name>`, made on first use, that nobody can sign in to. The variants of these accounts are deleted before each test, and the test's chats after it. The games' rulebooks (Ludo, Chess and Frootokri) must be in your local app.

## Dependencies

To add a dependency, run `uv add <package>`. This updates `pyproject.toml` and `uv.lock`, and both files should be committed.