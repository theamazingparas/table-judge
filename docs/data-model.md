# Data model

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
