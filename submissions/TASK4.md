# Task 4: Build, End-to-End Agentic Prototype

## 1. End-to-end agentic RAG prototype

| Requirement | How TableJudge meets it |
|---|---|
| **Agentic RAG** | A LangChain `create_agent` (LangGraph) ReAct agent decides which game, what to search, and whether to search again (at most 3 times). It uses `search_rulebook` over pgvector, `recall_game_facts` for publisher clarifications and variants, and offers escalation when the rules don't settle a question. |
| **Production-grade stack** | FastAPI with Chainlit and NiceGUI, in Docker on Render; Supabase Postgres with pgvector, and Storage; LangSmith tracing; Sentry; schema and setup scripts that run on every start |
| **Commercial off-the-shelf models** | Through OpenRouter: `openai/gpt-6-luna` (chat), `openai/gpt-5` (vision ingestion), `text-embedding-3-small` (embeddings) |
| **Memory** | **Short-term:** each chat in the LangGraph Postgres checkpointer, reopenable from the history sidebar, kept in bounds by context editing and summarization. **Long-term:** variants (house rules) and publisher clarifications in the LangGraph Postgres store. |
| **External tool** | Tavily (`find_where_to_buy`), limited to approved shop websites |

**Features a player and a publisher can try:**
- Cited answers with pictures of the rulebook pages
- Chat history
- Guest access
- House-rule variants
- Asking the publisher, and the publisher answering in their own chat
- Buy links
- The publisher page:
  - upload with live progress;
  - a check of the converted Markdown, where the publisher can correct it before it's indexed;
  - a list of rulebooks with delete;
  - player questions.

## 2. Public deployment

- **URL:** https://table-judge.onrender.com
- **Platform:** Render's free plan, in Docker, Frankfurt region, deployed from `render.yaml`. It uses Supabase (eu-west-1) for Postgres, pgvector and Storage. Chess, Frootokri and Ludo are loaded in production.
- **Devices:** tested in a phone browser and a laptop browser. Chainlit's chat layout adapts to both.
- **Note:** the free plan sleeps when idle, so the first request after a quiet spell takes up to a minute.

## 3. Tracing

Every question a player asks is recorded in LangSmith, so we can see step by step what the app did to answer it.

### A chat turn: "How does the knight move?"

![LangSmith trace of a chat turn: list_games, search_rulebook and recall_game_facts](images/trace-chat.png)

- **It remembers the chat:** this was the second question in the chat. The app loaded the earlier messages first, so it knew what had already been said.
- **It looks things up before answering:** it checked which games it has (chess is one), searched the chess rulebook for the knight's move, and checked for any official answers from the publisher or house rules. There were none.
- **It answers from what it found:** the final answer is written from the rulebook passages, with citations. The answer took about 4 seconds and cost less than a tenth of a cent.

### An upload: converting a rulebook

![LangSmith trace of the vision model converting the Ludo PDF to Markdown](images/trace-ingestion.png)

- When a publisher uploads a rulebook, the trace shows the PDF going in (here Ludo) and the text the AI read from it coming out. The publisher checks that text before it's saved.

## 4. Agent-ready repo

- **README.md:** gets a person running in under 10 minutes. You set `OPENAI_API_KEY` in `.env` and run `docker compose up --build`. That starts the app, a local Postgres with pgvector and local Storage, and adds Ludo. It links to the rest:
  - [docs/production.md](../docs/production.md): production on Supabase and Render, tracing and monitoring;
  - [docs/features.md](../docs/features.md): every feature;
  - [docs/data-model.md](../docs/data-model.md): the tables;
  - [evals/README.md](../evals/README.md): running and writing evals.
- **[AGENTS.md](../AGENTS.md):**
  - **Architecture:** the package layout, the one-way import rule, a module map and one question's path.
  - **Commands:** run, test, eval, set up and deploy.
  - **Conventions:** permissions, untrusted text, schema changes, the Chainlit pin, one instance, free tests vs. paid evals, and what never to commit.
- **No secrets in the repo:**
  - `.env` is git-ignored, and `.env.example` documents every variable.
  - Render generates the sign-in secrets and asks for the keys.
  - The only keys in `docker-compose.yml` are for local development.
- **Licence:** MIT for the code. The Ludo source is CC BY-SA 4.0, credited in `seed_data/NOTICE.md`.
