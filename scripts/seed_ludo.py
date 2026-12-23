"""Setup: create the superuser and add Ludo, the built-in game, if it isn't there yet.

Uses the normal ingestion pipeline with the text converted earlier (seed_data/ludo.md), so only
the embeddings are paid for. Problems are printed but never stop the app from starting: the next
run tries again. Safe to re-run.

Run with: uv run python scripts/seed_ludo.py
"""

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from table_judge.core import (
    auth,  # noqa: E402
    db,  # noqa: E402
)
from table_judge.ingestion.pipeline import ingest_pdf  # noqa: E402

GAME, PDF, MARKDOWN = "Ludo", ROOT / "seed_data" / "ludo.pdf", ROOT / "seed_data" / "ludo.md"


async def seed() -> str:
    user = await auth.ensure_superuser()
    async with db.pool().connection() as conn:
        found = await conn.execute(
            "select 1 from public.games g join public.rulebooks r on r.game_id = g.id and r.status = 'ready'"
            " where g.publisher_id = %s and g.name = %s",
            (user.id, GAME),
        )
        if await found.fetchone():
            return f"{GAME} is already there."
    if not (os.getenv("EMBEDDING_API_KEY") or os.getenv("OPENAI_API_KEY")):
        return f"{GAME} not added: set OPENAI_API_KEY in .env, then start again."
    result = await ingest_pdf(PDF.read_bytes(), PDF.name, GAME, user, markdown=MARKDOWN.read_text(encoding="utf-8"))
    return f"{GAME} added: {result.page_count} pages, {result.chunk_count} sections."


async def main() -> None:
    try:
        await db.open_pool()
        print(await seed())
    except Exception as e:
        # Only the first line: database errors put the values after it.
        print(f"{GAME} not added: {(str(e).splitlines() or [type(e).__name__])[0]}", file=sys.stderr)
    finally:
        await db.close_pool()


if __name__ == "__main__":
    load_dotenv()
    asyncio.run(main())
