"""Long chats. C numbers refer to the requirements document."""

import pytest
from chat import Chat, call, results, rules_answer, steps
from langchain_core.messages.utils import count_tokens_approximately

from table_judge.agent.context_limits import LEFT_OUT
from table_judge.agent.tools import rulebooks as rulebook_tools

LONG = "Roll a six to enter a token on the board. " + "Tokens move clockwise around the track. " * 35


@pytest.fixture
def long_passages(monkeypatch):
    """Passages as long as a real rulebook's, about 2,000 tokens a search."""
    real = rulebook_tools.search_chunks

    async def search(*args, **kwargs):
        hits = await real(*args, **kwargs)
        for hit in hits:
            monkeypatch.setattr(type(hit), "__setattr__", object.__setattr__, raising=False)
            object.__setattr__(hit, "content", LONG)
        return hits * 2

    monkeypatch.setattr(rulebook_tools, "search_chunks", search)


async def run(monkeypatch, games, questions, **model):
    """Asks the questions; returns the chat, its answers and the largest request per question."""
    chat = Chat(monkeypatch, rules_answer(games["Ludo"], "enter a token on a six"), **model)
    answers, sizes = [], []
    for i in range(questions):
        before = len(chat.model.requests)
        answers.append(await chat.ask(f"Question {i}: what happens on a six?"))
        sizes.append(max(count_tokens_approximately(r) for r in chat.model.requests[before:]))
    return chat, answers, sizes


async def test_thirty_questions_level_off(monkeypatch, games, long_passages):  # C1-C4 C9 C10
    notes = "Game: Ludo (game_id=1)\nSituation: 4 players"
    chat, answers, sizes = await run(monkeypatch, games, 30, summary=lambda _: notes)
    monkeypatch.setenv("CONTEXT_EDIT_TOKENS", "0")
    monkeypatch.setenv("CONTEXT_SUMMARY_TOKENS", "0")
    off, _, sizes_off = await run(monkeypatch, games, 30)
    print("on ", sizes, "summaries", len(chat.model.summaries))
    print("off", sizes_off)
    assert max(sizes[10:]) < 1.2 * max(sizes[3:10])
    assert sizes[-1] < sizes_off[-1] / 5
    assert not off.model.summaries

    summaries = len(chat.model.summaries)
    assert 2 <= summaries <= 8
    # Including the summaries, far less is sent in total.
    spent = sum(map(count_tokens_approximately, chat.model.requests)) + sum(len(s) for s in chat.model.summaries) / 4
    assert spent < sum(map(count_tokens_approximately, off.model.requests)) / 2

    for screen in answers:  # the last answers are cited like the first, with no summary text or old steps
        assert screen.answer.startswith("Roll a six") and "**Sources**" in screen.answer and screen.images
        assert len(screen.steps) == 1 and "Situation" not in str(screen.messages + screen.streamed)
    for request in chat.model.requests:  # the current question's results are always complete
        assert all(LEFT_OUT not in m.text for m in results(request))
    last = chat.model.requests[-1]
    assert notes in last[1].text and "Question 29" in str(last) and "Question 5:" not in str(last)

    # The next summary builds on the one before, and rulebook text isn't paid for again.
    assert "Earlier notes:" in chat.model.summaries[1] and notes in chat.model.summaries[1]
    assert "game_id=" in chat.model.summaries[0] and "That game is Ludo" in chat.model.summaries[0]
    assert "clockwise around the track. Tokens move clockwise" not in chat.model.requests[-2][3].text


async def test_short_chats_are_unchanged(monkeypatch, games):  # C6
    chat, _, _ = await run(monkeypatch, games, 3)  # below CONTEXT_EDIT_TOKENS with Ludo's passages
    assert not chat.model.summaries and len(chat.model.requests) == 6
    assert LEFT_OUT not in str(chat.model.requests)


async def test_current_results_are_kept_however_many(monkeypatch, games, long_passages):  # C2
    monkeypatch.setenv("CONTEXT_EDIT_TOKENS", "100")
    search = [call("search_rulebook", game_id=games["Ludo"], query="six") for _ in range(4)]
    chat = Chat(monkeypatch, rules_answer(games["Ludo"]))
    await chat.ask("First?")
    await chat.ask("Second?", steps(search[:2], search[2:], "Done."))
    tools = [m.text for m in chat.model.requests[-1] if m.type == "tool"]
    assert tools[0] == LEFT_OUT and len(tools) == 5 and all("Roll a six" in t for t in tools[1:])


@pytest.mark.parametrize("problem", ["error", "empty"])
async def test_failed_summary_still_answers(monkeypatch, games, long_passages, problem):  # C11
    def summary(_text):
        if problem == "error":
            raise RuntimeError("model down")
        return " "

    chat, answers, _ = await run(monkeypatch, games, 14, summary=summary)
    assert chat.model.summaries and all("**Sources**" in a.answer for a in answers)
    assert len((await chat.state())["messages"]) == 14 * 4  # nothing was lost


async def test_long_recent_messages_do_not_summarize_every_question(monkeypatch, games, long_passages):  # C7
    monkeypatch.setenv("CONTEXT_SUMMARY_TOKENS", "1000")
    chat, _, _ = await run(monkeypatch, games, 25)
    assert len(chat.model.summaries) <= 5


async def test_after_a_summary(monkeypatch, games, players, long_passages):  # C8 C9 C10, V12
    chat, _, _ = await run(monkeypatch, games, 3)
    chat.user = players["ada"]
    await chat.ask("Create", steps(call("create_variant", game_id=games["Ludo"], name="After summary"), "Done."))
    chat.model.script = rules_answer(games["Ludo"], "enter a token on a six")
    while not chat.model.summaries:
        await chat.ask("What happens on a six?")
    chat.restart()
    screen = await chat.ask("What about on the first turn?")
    assert "**Sources**" in screen.answer
    assert (await chat.state())["active_variant"]["name"] == "After summary"
    assert f"A variant is active for game_id={games['Ludo']}" in chat.model.requests[-1][0].text


@pytest.mark.parametrize("value", ["abc", "-5", ""])
def test_bad_settings(monkeypatch, value):
    from table_judge.agent import context_limits

    monkeypatch.setenv("CONTEXT_EDIT_TOKENS", value)
    assert context_limits._setting("CONTEXT_EDIT_TOKENS", 7) == (0 if value == "-5" else 7)
