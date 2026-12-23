"""Create or update the database tables in SUPABASE_DB_URL. Safe to run on every start.

Runs schema.sql, then creates or upgrades the tables of LangGraph's Postgres store (variants)
and checkpointer (the agent's memory of each chat), which track their own versions.

Run with: uv run python scripts/setup_db.py
"""

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.store.postgres import PostgresStore
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from table_judge.knowledge.store import index_config  # noqa: E402

SCHEMA = Path(__file__).resolve().parent.parent / "schema.sql"

STORE_TABLES = ["store", "store_migrations", "store_vectors", "vector_migrations"]
CHECKPOINT_TABLES = ["checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations"]


def setup_langgraph(url: str) -> None:
    """Create or upgrade LangGraph's tables. Setup needs autocommit, and the store's must be
    the synchronous one: the async version ignores the "no vector index" setting (3.3.0)."""
    with psycopg.connect(
        url,
        autocommit=True,
        prepare_threshold=None,
        row_factory=dict_row,
        options="-c search_path=public,extensions",
    ) as conn:
        PostgresStore(conn, index=index_config(embed=lambda texts: [])).setup()
        PostgresSaver(conn).setup()
        for table in STORE_TABLES + CHECKPOINT_TABLES:  # keep Supabase's public REST API out, as for our own tables
            conn.execute(f"alter table public.{table} enable row level security")


def main() -> int:
    load_dotenv()
    url = os.getenv("SUPABASE_DB_URL")
    if not url:
        print("SUPABASE_DB_URL is not set in .env.", file=sys.stderr)
        return 1

    with psycopg.connect(url, prepare_threshold=None) as conn:
        conn.execute(SCHEMA.read_text(encoding="utf-8"))
    print("ready   tables")
    setup_langgraph(url)
    print("ready   variants store and chat memory")
    return 0


if __name__ == "__main__":
    sys.exit(main())
