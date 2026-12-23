# Task 3: Data, Context & Data Strategy

## 1. Data sources

| Source | What it is | Role | How it's accessed |
|---|---|---|---|
| **Frootokri rulebook** (own data) | The publisher's official 2-page rulebook, **used with the publisher's permission** | The source of truth for Frootokri rulings, including its scoring cards and diagrams | Uploaded by the publisher, converted, checked and indexed in the rulebook index. Page images are kept privately for citations. |
| **FIDE Laws of Chess** (own data) | The **official** chess rules from FIDE, the world chess federation | The authoritative source for chess rulings, from edge cases (castling, en passant, promotion) to draws | Uploaded through the same publisher flow |
| **Wikipedia, "Ludo"** (own data) | Wikipedia's "Ludo" article, as a PDF. Ludo is a public-domain game with no official rulebook, so Wikipedia is the reference. Licensed **CC BY-SA 4.0**. | Base rules, plus its sections on **regional variations** | The built-in game, added automatically when the app starts, with its licence notice |
| **House-rule variants** (player-generated) | Named sets of house rules created by signed-in players, e.g. "Sunday Ludo" | Changes the official rules for anyone playing that variant | Long-term memory; only the creator can edit |
| **Publisher clarifications** (publisher-generated) | Official rulings the publisher gives when a player's question isn't settled by the rulebook | Settles gaps and ambiguities in the rulebook, for every player | Long-term memory, searchable by meaning |
| **Tavily web search** (live, public) | Live search results, limited to an **approved list of shop websites** | The app's live, public data: links to legitimate sellers when a player wants to buy a game | The "where to buy" agent tool. Links to any other site are dropped. |

### How they work together in one request
1. The agent identifies the game from the question or the conversation, and asks if it's unclear.
2. It **searches that game's rulebook**. This happens before every ruling.
3. At the same time, it looks up the **publisher clarifications** closest to the question, and the **house rules** of any variant the table is playing.
4. It answers with the official rule first, cited by page. A clarification follows, labelled as one, then the variant's rule, marked as the variant's.
5. If nothing settles the question, it offers to ask the publisher. The publisher's answer becomes a new clarification for every later player.
6. It searches the web with **Tavily** only when the player wants to **buy** a game.

### When the agent uses each source
- **Rulebook:** always, for **what the rules say**. Every ruling must cite a passage.
- **Publisher clarifications:** always read alongside the rulebook. They are official, but they add to the rulebook rather than replace its citation.
- **Variants:** read alongside the rulebook when one is active. A variant can **change** a rule for that table, but it's never presented as the official rule.
- **Tavily:** only for **buying** a game. It's the live, public data source, but it's never used for rules, because web and forum answers are exactly the unreliable source players struggle with today.

BoardGameGeek was dropped from the design. The rulebook answers rules questions, and new indie games like Frootokri may not be listed there at all.

## 2. Chunking and indexing strategy

### One ingestion path: a vision model for every PDF
Every rulebook goes through the same steps, whatever is inside the PDF:
1. **Render each page to an image** and keep it in private storage, so citations can show the real rulebook page.
2. **Convert the whole PDF to Markdown** with a vision model. The output keeps the rulebook's heading structure, marks where each page starts, and writes descriptions of diagrams, icons and examples.
3. **The publisher checks the Markdown** and corrects anything the model got wrong, before anything is indexed.
4. **Split, embed and save** the publisher's version.

**Why vision only:**
- One pipeline is simpler to build and evaluate than two.
- It handles rulebooks designed as images.
- It reads icons, tables and diagrams that text extractors drop.

The trade-off is cost, and possible transcription errors on long documents. Two things guard against those errors: the publisher's check before indexing, and an ingestion eval set (`evals/seed/ingestion.yaml`) that lists facts the Markdown must keep.

### Why text extraction was ruled out: the Frootokri rulebook
The Frootokri rulebook is two tall poster-style pages designed in a graphics tool. **The PDF has no text layer**: the rules are drawn as images (about 870 embedded images per page). Text extraction tools (Docling, PyMuPDF) got almost no text out of it, which is the main reason the pipeline uses a vision model for every PDF.

### Default chunking: section-aware, not fixed size
- **Split on headings first**, so each chunk is one rulebook section, e.g. *Gather All Rocks* or *End Game Scoring*.
- **Split again only when a section is long:** over 1,500 characters, with 150 characters of overlap.
- **Each chunk keeps its heading trail** (e.g. *Frootokri › Game Play › Gather All Rocks*) **and its page range**, so every answer can cite the right page and show its image.
- **Diagrams** are described in words by the vision model and stay with the section they illustrate, so image-based rules can be found by search.

### Why this fits the data
- **Rules are organized by section, and a rule and its exceptions usually sit together.** For example, "Pick Two Fruits" also says "Rocks cannot be picked". Fixed-size chunks would split them apart, which is why **fixed-size chunking was rejected**.
- **The same words repeat everywhere.** *Rocks*, *points*, *tokri* and *discard* appear in setup, game play and scoring. *Capture*, *move* and *home* appear in both chess and Ludo. Embedding the heading trail with the text, and searching only the game being played, keeps them apart.
- **The corpus mixes small and large documents.** Frootokri is 2 pages, while the FIDE Laws are a long document with many articles sharing the same vocabulary (check, move, draw, clock). Section-sized chunks with page citations work for both.

### Indexing
- **Embeddings:** OpenAI's `text-embedding-3-small`, computed on the heading trail together with the chunk text. The same model embeds each search query.
- **Vector store:** Postgres with pgvector. All games share one index, and every search is filtered to the game being played, so rules from other games can't leak into an answer. Each search returns the top 6 passages.
- **Publisher clarifications** are embedded with the same model in long-term memory, and the closest few come back with each question.
- **No LLM Wiki:** the rulebook is the structured knowledge itself, and publishers maintain it by uploading a new version. Clarifications are the only knowledge added on top, and only publishers write them.
- **Planned improvement (Task 6):** hybrid search, combining keyword and vector results, because exact game terms such as card and action names matter here.

## 3. Data governance
- **Personal data is minimal.** An account needs only a name, a username and a password (plus a company name for publishers), with no email, and guests need nothing. Passwords are stored only as hashes, error reports are scrubbed of request data, and a cleanup script deletes guests older than 30 days once it's scheduled.
- **Rulebooks are the publishers' copyrighted content.** They're used only with permission, kept in private storage and never committed to the public repo, except the CC BY-SA Ludo article with its credits. Players see short quotes and page images, never the full PDF. Publishers can delete a rulebook and everything made from it.
- **Who sees what:** every player and guest can use every game and every variant. Only a variant's creator can change it, only a game's publisher can make a clarification official, and publishers see and manage only their own rulebooks. These checks use the signed-in account, never what the chat claims.
- **Third parties and untrusted content:** rulebooks and questions go to model providers through OpenRouter, so publishers should know who processes them. Rulebooks, variants, clarifications, chats and web results are treated as data, never as instructions, and buy links come only from approved websites.
- **Before running on a real publisher's data:** a licensing agreement; separation between publishers' data in the database; deletion on request and a retention policy for chats and traces; model providers that don't train on the data; and stronger sign-in (password reset, limits on sign-in attempts and on guests' questions).
