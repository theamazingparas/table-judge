"""The built-in Ludo and the superuser that owns it."""

import importlib.util

import pytest
from conftest import ROOT, sql

from table_judge.core import auth, storage
from table_judge.ingestion import pipeline as ingestion

spec = importlib.util.spec_from_file_location("seed_ludo", ROOT / "scripts" / "seed_ludo.py")
seed_ludo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed_ludo)


@pytest.fixture
async def seeding(monkeypatch, players, games):
    """A stand-in for file storage. Removes the second Ludo afterwards, so other tests see one."""

    async def upload(data, path, content_type, **_):
        return storage.StoredObject("rulebooks", path, None)

    async def convert(*_):
        raise AssertionError("the vision model must not be called")

    monkeypatch.setattr(storage, "upload", upload)
    monkeypatch.setattr(ingestion, "_convert", convert)
    yield
    mine = 'game_id in (select g.id from games g join "User" u on u.account_id = g.publisher_id where identifier = %s)'
    await sql(f"delete from rulebooks where {mine}", auth.SUPERUSER)
    await sql('delete from games where publisher_id = (select account_id from "User" where identifier = %s)', auth.SUPERUSER)


async def test_ludo_is_added_once(seeding):
    assert (await seed_ludo.seed()).startswith("Ludo added: 8 pages")
    assert await seed_ludo.seed() == "Ludo is already there."
    (book,) = await sql(
        "select r.status, r.page_count, count(p.*) as pages from rulebooks r join games g on g.id = r.game_id"
        ' join "User" u on u.account_id = g.publisher_id join rulebook_pages p on p.rulebook_id = r.id'
        " where u.identifier = %s group by r.id",
        auth.SUPERUSER,
    )
    assert (book["status"], book["page_count"], book["pages"]) == ("ready", 8, 8)


async def test_problems_do_not_stop_the_start(monkeypatch, capsys, seeding):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    assert "set OPENAI_API_KEY" in await seed_ludo.seed()

    async def broken():
        raise RuntimeError("database down\nprivate detail")

    async def leave_open():
        pass

    monkeypatch.setattr(seed_ludo, "seed", broken)
    monkeypatch.setattr(seed_ludo.db, "close_pool", leave_open)  # shared with the other tests
    await seed_ludo.main()
    assert capsys.readouterr().err == "Ludo not added: database down\n"


async def test_superuser_password(monkeypatch, players):
    user = await auth.ensure_superuser()
    assert user.is_publisher and user.name == "TableJudge"
    for password in ("", "!", "admin"):
        with pytest.raises(auth.AuthError):
            await auth.authenticate(auth.SUPERUSER, password)
    with pytest.raises(auth.AuthError):  # nobody else can take the name
        await auth.create_user("X", auth.SUPERUSER, "s3cretpass", "X", is_publisher=True)
    monkeypatch.setenv("SUPERUSER_PASSWORD", "long-enough")
    assert await auth.ensure_superuser() == user == await auth.authenticate(auth.SUPERUSER, "long-enough")
    monkeypatch.setenv("SUPERUSER_PASSWORD", "")  # removing it closes the account again
    await auth.ensure_superuser()
    with pytest.raises(auth.AuthError):
        await auth.authenticate(auth.SUPERUSER, "long-enough")
