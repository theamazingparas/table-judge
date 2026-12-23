"""Guests: who they are, what they can't do, and deleting old ones."""

import importlib.util

import pytest
from chat import Chat, call, results, rules_answer, steps
from conftest import ROOT, sql

from table_judge.core import auth


async def test_nobody_can_sign_in_as_a_guest(players):
    guest = await auth.create_guest()
    assert guest.is_guest and not guest.is_publisher and not players["bob"].is_guest
    for password in ("", "!", "s3cretpass"):
        with pytest.raises(auth.AuthError):
            await auth.authenticate(guest.username, password)
    with pytest.raises(auth.AuthError):
        await auth.create_user("X", "guest:x", "s3cretpass")


async def test_guests_can_ask_and_use_variants_but_not_change_them(monkeypatch, games, players):
    ludo, name = games["Ludo"], "Guest Test Ludo"
    told = lambda m: results(m)[-1].text  # noqa: E731
    await Chat(monkeypatch, steps(call("create_variant", game_id=ludo, name=name), "ok"), players["bob"]).ask("Create")
    guest = Chat(monkeypatch, None, await auth.create_guest())
    screen = await guest.ask("What do three sixes do?", rules_answer(ludo))
    assert "**Sources**" in screen.answer
    screen = await guest.ask("Use it", steps(call("choose_variant", game_id=ludo, name=name), "ok"))
    assert screen.step_names == [f"Switched to variant {name}"]
    for change in (
        call("create_variant", game_id=ludo, name="Mine"),
        call("remember_game_facts", game_id=ludo, variant=name, fact="Fives enter"),
        call("forget_game_facts", game_id=ludo, variant=name, fact_id="x"),
    ):
        assert (await guest.ask("Change it", steps(change, told))).answer.startswith("Not allowed: guests")


async def test_only_old_guests_are_deleted(monkeypatch, games, players):
    old, new = await auth.create_guest(), await auth.create_guest()
    chats = {}
    for user in (old, new, players["bob"]):
        chats[user.id] = chat = Chat(monkeypatch, rules_answer(games["Ludo"]), user)
        await chat.ask("What do three sixes do?")
        await sql(
            'insert into "Thread" (id, "userId") select %s, id from "User" where account_id = %s', chat.thread_id, user.id
        )
    for user in (old, players["bob"]):
        await sql('update "User" set "createdAt" = now() - interval \'31 days\' where account_id = %s', user.id)
    spec = importlib.util.spec_from_file_location("cleanup", ROOT / "scripts" / "delete_old_guests.py")
    cleanup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cleanup)
    assert cleanup.main() == 0
    for user, kept in ((old, False), (new, True), (players["bob"], True)):
        thread = chats[user.id].thread_id
        assert bool(await auth.get_user(user.id)) == kept
        assert bool(await sql('select 1 from "Thread" where id = %s', thread)) == kept
        assert bool(await sql("select 1 from checkpoints where thread_id = %s", thread)) == kept
