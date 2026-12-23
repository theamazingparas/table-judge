"""Asking the publisher: players and guests send questions, the publisher answers in a chat, and
the answer becomes a clarification every later answer can use."""

from chat import Chat, call, results, steps
from conftest import sql
from test_publishers import upload

from table_judge.agent.tools import clarifications
from table_judge.core import auth
from table_judge.ingestion.pipeline import delete_rulebook
from table_judge.knowledge import store as game_facts
from table_judge.web import chainlit_app as app

told = lambda m: results(m)[-1].text  # noqa: E731  (the model repeats the tool's answer)
QUESTION = "Can a block of two tokens move together on one roll?"
RULING = "A block moves together: both tokens move the full roll."


async def ask(monkeypatch, user, game_id, question=QUESTION, thread_id=None) -> str:
    chat = Chat(monkeypatch, steps(call("ask_publisher", game_id=game_id, question=question), told), user, thread_id)
    return (await chat.ask("Please ask the publisher")).answer


async def latest() -> dict:
    return (await sql("select * from clarifications order by id desc limit 1"))[0]


async def test_players_and_guests_can_ask_the_publisher(monkeypatch, players, games):
    assert (await ask(monkeypatch, players["bob"], games["Ludo"])).startswith("Sent to Meeple Co")
    assert (await latest())["asked_by"] == players["bob"].id
    guest, thread = await auth.create_guest(), "guest-chat"
    for _ in range(clarifications.MAX_OPEN_PER_CHAT):
        assert (await ask(monkeypatch, guest, games["Chess"], thread_id=thread)).startswith("Sent to")
    row = await latest()
    assert row["asked_by"] is None and row["status"] == "open" and row["asked_in_thread"] == thread
    assert (await ask(monkeypatch, guest, games["Chess"], thread_id=thread)).startswith("Not sent: too many")


async def test_the_publisher_answers_and_everyone_gets_the_clarification(monkeypatch, players, games):
    ada, bob, ludo = players["ada"], players["bob"], games["Ludo"]
    await ask(monkeypatch, bob, ludo)
    question = (await latest())["id"]
    chat = Chat(monkeypatch, None, ada)
    agent = app.get_agent()
    assert await clarifications.open_chat(agent, chat.thread_id, question, bob.id) is None  # not his game
    opening = await clarifications.open_chat(agent, chat.thread_id, question, ada.id)
    assert QUESTION in opening and "How should this be played?" in opening
    # Until the publisher writes in it, Chainlit hasn't saved the chat, so a new one may take over.
    await sql('insert into "Thread" (id, "userId") select %s, id from "User" where account_id = %s', chat.thread_id, ada.id)
    assert await clarifications.open_chat(agent, "another-chat", question, ada.id) is None  # already has a chat
    assert (await clarifications.find(ada.id, question))["publisher_thread"] == chat.thread_id
    assert (await chat.state())["clarifying"] == {"id": question, "game_id": ludo}

    screen = await chat.ask(RULING, steps(call("remember_game_facts", game_id=ludo, fact=RULING), told))
    assert screen.answer.startswith("Saved as a publisher clarification")
    assert (await chat.ask("That's all", steps(call("finish_clarification"), told))).answer == "Marked as answered."
    row = await latest()
    assert (row["status"], row["answered_by"], row["publisher_thread"]) == ("answered", ada.id, chat.thread_id)

    later = Chat(monkeypatch, steps(call("recall_game_facts", game_id=ludo, query="block move together"), told), bob)
    answer = (await later.ask("Do blocks move together?")).answer
    assert "**Publisher clarification:**" in answer and RULING in answer
    again = await later.ask("Again?", steps(call("recall_game_facts", game_id=ludo), told))  # no query: all of them
    assert again.step_names == ["Checked 1 publisher clarification"]
    await game_facts.forget_clarification(game_facts.store(), ludo, question)  # leave Ludo as it was


async def test_only_the_publisher_saves_or_finishes_clarifications(monkeypatch, players, games):
    bob, ludo = players["bob"], games["Ludo"]
    chat = Chat(monkeypatch, None, bob)
    save = call("remember_game_facts", game_id=ludo, fact="Blocks can't be captured")
    saved = await chat.ask("Save it", steps(save, told))
    assert saved.answer.startswith("Not allowed: only the game's publisher")
    finished = await chat.ask("Done", steps(call("finish_clarification"), told))
    assert finished.answer.startswith("This chat isn't answering a player's question")
    assert not await game_facts.recall_facts(game_facts.store(), ludo, "captured")


async def test_the_question_list_and_clarify_link(monkeypatch, players, games):
    ada, bob, admin = players["ada"], players["bob"], await auth.ensure_superuser()
    await ask(monkeypatch, bob, games["Frootokri"], "Can a rock go in an empty tokri?")
    question = (await latest())["id"]
    assert question in {q["id"] for q in await clarifications.questions(ada.id, False)}
    assert question not in {q["id"] for q in await clarifications.questions(admin.id, False)}
    assert question in {q["id"] for q in await clarifications.questions(admin.id, True)}
    assert await clarifications.waiting(ada.id, False) >= 1
    # The Clarify link: only for the game's publisher, and its cookie only works for them.
    assert await clarifications.find(ada.id, question) and not await clarifications.find(bob.id, question)
    token = clarifications.make_token(question, ada.id)
    assert clarifications.read_token(token, ada.id) == question and clarifications.read_token(token, bob.id) is None


async def test_deleting_a_game_removes_its_questions_and_clarifications(monkeypatch, players):
    ada = players["ada"]
    book = await upload(ada, "Short Lived")
    game_id = (await sql("select game_id from rulebooks where id = %s", book))[0]["game_id"]
    await ask(monkeypatch, players["bob"], game_id)
    await game_facts.remember_fact(game_facts.store(), game_id, RULING, ada.id, (await latest())["id"])
    await delete_rulebook(book, ada)
    assert not await sql("select 1 from clarifications where game_id = %s", game_id)
    assert not await game_facts.recall_facts(game_facts.store(), game_id)
