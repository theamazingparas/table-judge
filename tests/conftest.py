"""Test setup: a throwaway local database, and stand-ins for everything outside this computer.

Start the database first: docker compose up -d db
The tests use their own database, `tablejudge_test`, and delete and recreate it on every run.
"""

import hashlib
import importlib.util
import os
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest

DATABASE = os.getenv("TEST_DATABASE_URL") or (
    f"postgresql://postgres:postgres@127.0.0.1:{os.getenv('DB_PORT') or 54329}/tablejudge_test"
)
parts = urlsplit(DATABASE)
if parts.hostname not in ("localhost", "127.0.0.1", "::1") or not parts.path.endswith("_test"):
    pytest.exit("Tests only run against a local database whose name ends in _test.", returncode=2)

# Set before the app is imported, so nothing in .env or the shell can point a test elsewhere.
# Empty rather than removed: loading .env fills in what is missing, but never replaces.
ROOT = Path(__file__).resolve().parent.parent
for name in re.findall(r"^([A-Z_]+)=", (ROOT / ".env.example").read_text(), re.MULTILINE):
    os.environ[name] = ""
os.environ.update(
    SUPABASE_DB_URL=DATABASE,
    STORAGE_API_URL="http://127.0.0.1:9",
    SUPABASE_SECRET_KEY="test",
    OPENAI_API_KEY="test",
    OPENAI_BASE_URL="http://127.0.0.1:9/v1",
    LANGSMITH_TRACING="false",
    AUTH_SECRET_KEY="a" * 48,
    CHAINLIT_AUTH_SECRET="c" * 48,
)

from table_judge.agent.tools import where_to_buy  # noqa: E402
from table_judge.core import (
    auth,  # noqa: E402
    chat_history,  # noqa: E402
    db,  # noqa: E402
)
from table_judge.ingestion.chunking import chunk_markdown  # noqa: E402
from table_judge.knowledge import embeddings  # noqa: E402
from table_judge.knowledge import store as game_facts  # noqa: E402

RULEBOOKS = {
    # The built-in Ludo, as the app splits it.
    "Ludo": [
        (chunk.heading, chunk.page_start, chunk.content)
        for chunk in chunk_markdown((ROOT / "seed_data" / "ludo.md").read_text(encoding="utf-8"))
    ],
    "Chess": [("Castling", 1, "The king moves two squares towards a rook, and the rook jumps over the king.")],
    "Frootokri": [("Rocks", 1, "A rock removes one fruit from a basket.")],
}


def vector(text: str) -> list[float]:
    """Texts that share words are close: enough to stand in for real embeddings."""
    v = [0.0] * 1536
    for word in re.findall(r"[a-z]+", text.lower()):
        v[int(hashlib.md5(word.encode()).hexdigest(), 16) % 1536] += 1
    size = sum(x * x for x in v) ** 0.5 or 1
    return [x / size for x in v]


class FakeEmbedder:
    async def aembed_documents(self, texts):
        return [vector(t) for t in texts]

    async def aembed_query(self, text):
        return vector(text)


@pytest.fixture(scope="session", autouse=True)
async def database():
    name = parts.path[1:]
    with psycopg.connect(urlunsplit(parts._replace(path="/postgres")), autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')
        conn.execute(f'create database "{name}"')
    spec = importlib.util.spec_from_file_location("setup_db", ROOT / "scripts" / "setup_db.py")
    setup_db = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup_db)
    assert setup_db.main() == 0
    embeddings._embedder = FakeEmbedder()
    await db.open_pool()
    game_facts.open_store()
    await chat_history.open_history()
    yield
    await chat_history.close_history()
    await db.close_pool()


async def sql(query: str, *args):
    async with db.pool().connection() as conn:
        cursor = await conn.execute(query, args)
        return await cursor.fetchall() if cursor.description else []


@pytest.fixture(scope="session")
async def players(database) -> dict[str, auth.User]:
    return {
        "ada": await auth.create_user("Ada", "ada", "s3cretpass", "Meeple Co", is_publisher=True),
        "bob": await auth.create_user("Bob", "bob", "s3cretpass"),
    }


@pytest.fixture(scope="session")
async def games(players) -> dict[str, int]:
    """The rulebooks above, with their pages, as if they had been uploaded."""
    ids = {}
    for name, sections in RULEBOOKS.items():
        ids[name] = (
            await sql("insert into games (name, publisher_id) values (%s, %s) returning id", name, players["ada"].id)
        )[0]["id"]
        book = (
            await sql(
                "insert into rulebooks (game_id, original_filename, size_bytes, storage_bucket, status, page_count)"
                " values (%s, 'r.pdf', 1, 'rulebooks', 'ready', 3) returning id",
                ids[name],
            )
        )[0]["id"]
        for i, (heading, page, text) in enumerate(sections):
            chunk = (
                await sql(
                    "insert into rulebook_chunks (rulebook_id, game_id, game_name, chunk_index, section_path, content,"
                    " page_start, page_end, char_count) values (%s, %s, %s, %s, %s, %s, %s, %s, %s) returning id",
                    book,
                    ids[name],
                    name,
                    i,
                    [heading],
                    text,
                    page,
                    page,
                    len(text),
                )
            )[0]["id"]
            await sql(
                "insert into chunk_embeddings (chunk_id, embedding_model, dimensions, embedding)"
                " values (%s, %s, 1536, %s::vector)",
                chunk,
                embeddings.embedding_model_name(),
                str(vector(text)),
            )
            await sql(
                "insert into rulebook_pages (rulebook_id, page_number, storage_bucket, storage_path, mime_type, width,"
                " height) values (%s, %s, 'rulebooks', 'p', 'image/webp', 1, 1) on conflict do nothing",
                book,
                page,
            )
    return ids


@pytest.fixture(autouse=True)
def clean_settings(monkeypatch):
    """Each test starts with no approved websites, no Tavily key and a freshly built agent."""
    from table_judge.web import chainlit_app as app

    where_to_buy.websites.cache_clear()
    monkeypatch.setattr(where_to_buy, "websites", lambda: ())
    monkeypatch.setattr(app, "_agent", None)
