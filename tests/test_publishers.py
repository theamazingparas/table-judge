"""Publishers list and delete their rulebooks; the superuser sees and deletes everyone's."""

import json

import httpx
import pytest
from conftest import sql

from table_judge.core import auth
from table_judge.ingestion.pipeline import (
    IngestionError,
    _without_files,
    delete_rulebook,
)
from table_judge.knowledge import store as game_facts
from table_judge.web.publishers import rulebooks


async def upload(publisher: auth.User, game: str) -> int:
    """A rulebook with a section, an embedding and a page, as if it had been uploaded."""
    game_id = (
        await sql(
            "insert into games (name, publisher_id) values (%s, %s)"
            " on conflict (publisher_id, lower(name)) do update set name = games.name returning id",
            game,
            publisher.id,
        )
    )[0]["id"]
    folder = f"games/{game_id}/rulebooks/{len(await sql('select 1 from rulebooks'))}"
    book = (
        await sql(
            "insert into rulebooks (game_id, original_filename, size_bytes, storage_bucket, status, pdf_path,"
            " markdown_path) values (%s, 'r.pdf', 1, 'rulebooks', 'ready', %s, %s) returning id",
            game_id,
            f"{folder}/r.pdf",
            f"{folder}/r.md",
        )
    )[0]["id"]
    chunk = (
        await sql(
            "insert into rulebook_chunks (rulebook_id, game_id, game_name, chunk_index, section_path, content,"
            " page_start, page_end, char_count) values (%s, %s, %s, 0, '{}', 'x', 1, 1, 1) returning id",
            book,
            game_id,
            game,
        )
    )[0]["id"]
    await sql(
        "insert into chunk_embeddings (chunk_id, embedding_model, dimensions, embedding)"
        " values (%s, 'm', 1536, %s::vector)",
        chunk,
        str([1.0] + [0.0] * 1535),
    )
    await sql(
        "insert into rulebook_pages (rulebook_id, page_number, storage_bucket, storage_path, mime_type, width, height)"
        " values (%s, 1, 'rulebooks', %s, 'image/webp', 1, 1)",
        book,
        f"{folder}/pages/0001.webp",
    )
    return book


async def left(book: int) -> list[int]:
    """How many rows of the rulebook, its sections, embeddings and pages are still there."""
    counts = await sql(
        "select (select count(*) from rulebooks where id = %s) as books,"
        " (select count(*) from rulebook_chunks where rulebook_id = %s) as chunks,"
        " (select count(*) from chunk_embeddings e join rulebook_chunks c on c.id = e.chunk_id"
        "  where c.rulebook_id = %s) as vectors,"
        " (select count(*) from rulebook_pages where rulebook_id = %s) as pages",
        book,
        book,
        book,
        book,
    )
    return list(counts[0].values())


async def test_publisher_deletes_their_rulebooks_and_the_last_one_takes_the_game(players):
    ada, bob = players["ada"], players["bob"]
    first, second = await upload(ada, "Deletable"), await upload(ada, "Deletable")
    game_id = (await sql("select game_id from rulebooks where id = %s", first))[0]["game_id"]
    await game_facts.create_variant(game_facts.store(), game_id, "Bob's Rules", bob.id)
    deleted = []

    def storage(request: httpx.Request) -> httpx.Response:
        deleted.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(200, json=[])

    with pytest.raises(IngestionError):
        await delete_rulebook(first, bob)
    assert await left(first) == [1, 1, 1, 1]

    assert await delete_rulebook(first, ada, transport=httpx.MockTransport(storage)) == "Deletable"
    assert await left(first) == [0, 0, 0, 0]
    folder = f"games/{game_id}/rulebooks"
    method, path, body = deleted[0]
    assert method == "DELETE" and path.endswith("/object/rulebooks")
    assert len(body["prefixes"]) == 3 and all(p.startswith(folder) for p in body["prefixes"])
    # Another rulebook is left, so the game and its variants stay.
    assert await sql("select 1 from games where id = %s", game_id)
    assert await game_facts.find_variant(game_facts.store(), game_id, "Bob's Rules")

    await delete_rulebook(second, ada, transport=httpx.MockTransport(storage))
    assert not await sql("select 1 from games where id = %s", game_id)
    assert not await game_facts.find_variant(game_facts.store(), game_id, "Bob's Rules")


async def test_superuser_sees_and_deletes_every_publishers_rulebooks(players):
    ada, admin = players["ada"], await auth.ensure_superuser()
    adas, own = await upload(ada, "Ada's Game"), await upload(admin, "House Game")
    mine = {r["id"] for r in await rulebooks(ada)}
    everyone = {r["id"]: r for r in await rulebooks(admin)}
    assert adas in mine and own not in mine
    assert {adas, own} <= set(everyone) and everyone[adas]["publisher"] == "Ada (Meeple Co)"
    with pytest.raises(IngestionError):
        await delete_rulebook(own, ada)
    # Storage can't be reached in tests: the rulebook is still deleted.
    for book in (adas, own):
        await delete_rulebook(book, admin)
        assert await left(book) == [0, 0, 0, 0]


def test_traces_leave_out_the_pdf():
    inputs = {"messages": [[{"content": [{"type": "text", "text": "Convert"}, {"type": "file", "base64": "QUJD" * 9}]}]]}
    assert _without_files(inputs) == {
        "messages": [[{"content": [{"type": "text", "text": "Convert"}, {"type": "file", "base64": "<file, 27 bytes left out>"}]}]]
    }
