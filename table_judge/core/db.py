"""Postgres (Supabase) connection pool.

SUPABASE_DB_URL should be the Supabase Session pooler URI (works over IPv4). Prepared
statements are turned off so the transaction pooler (port 6543) works too.
"""

import logging
import os

import psycopg
from pgvector.psycopg import register_vector_async
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

logger = logging.getLogger(__name__)

_pool: AsyncConnectionPool | None = None


class DatabaseConfigError(RuntimeError):
    """SUPABASE_DB_URL is missing."""


def database_url() -> str:
    url = os.getenv("SUPABASE_DB_URL")
    if not url:
        raise DatabaseConfigError(
            "SUPABASE_DB_URL is not set. Add your Supabase Session pooler URI to .env (see docs/production.md)."
        )
    return url


async def _configure_connection(conn) -> None:
    """Teach each new connection the pgvector type (numpy arrays / lists <-> vector)."""
    try:
        await register_vector_async(conn)
    except psycopg.ProgrammingError:
        # vector extension not installed yet (tables not created yet); check_schema() reports it.
        logger.debug("pgvector type not found on this connection")
    await conn.commit()


async def open_pool() -> AsyncConnectionPool:
    global _pool
    if _pool is None:
        _pool = AsyncConnectionPool(
            database_url(),
            min_size=1,
            max_size=5,
            kwargs={
                "prepare_threshold": None,
                "row_factory": dict_row,
                # pgvector lives in Supabase's "extensions" schema; its type and operators
                # (vector, <=>) must be on the search path.
                "options": "-c search_path=public,extensions",
            },
            configure=_configure_connection,
            open=False,
        )
        await _pool.open()
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def pool() -> AsyncConnectionPool:
    if _pool is None:
        raise RuntimeError("Database pool is not open.")
    return _pool


async def check_schema() -> None:
    """Log a clear error if the tables haven't been created."""
    async with pool().connection() as conn:
        row = await (
            await conn.execute(
                "select to_regclass('public.\"User\"') as users, to_regclass('public.chunk_embeddings') as embeddings,"
                " to_regclass('public.store_vectors') as variants,"
                " to_regclass('public.\"Thread\"') as chats, to_regclass('public.checkpoints') as chat_memory"
            )
        ).fetchone()
    missing = [name for name, value in row.items() if value is None]
    if missing:
        logger.error(
            "Database tables are missing (%s). Run: uv run python scripts/setup_db.py", ", ".join(missing)
        )
