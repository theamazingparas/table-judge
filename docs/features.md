# Features

How each part of TableJudge works. Paths in backticks such as `core/db.py` are inside the `table_judge/` package.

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
