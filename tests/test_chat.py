"""The chat itself: answers, citations, steps, Stop, and what is reported to Sentry."""

import asyncio
import logging
import os
import subprocess
import sys

import pytest
import sentry_sdk
from chat import Chat, call, results, rules_answer, steps

from table_judge.core import monitoring
from table_judge.web import citations

HIT = {"rulebook_id": 1, "page_start": 2, "page_end": 3, "section": "Rolling", "game": "Ludo"}


def test_citations():
    refs = {"aaaa1111": HIT, "bbbb2222": {**HIT, "page_start": 5, "page_end": 5, "section": "Winning"}}
    done = citations.resolve("A [ref:bbbb2222]. B [ref:AAAA1111][ref:bbbb2222]. C [ref:deadbeef].", refs, 4)
    assert done.text == "A [1]. B [2, 1]. C."
    assert done.sources_markdown() == "**Sources**\n\n- [1] Winning · p. 5\n- [2] Rolling · pp. 2–3"
    assert done.pages == [(1, 5), (1, 2), (1, 3)]


async def test_answer_with_steps_sources_and_pages(monkeypatch, games):
    chat = Chat(
        monkeypatch,
        steps(
            call("list_games"),
            call("search_rulebook", game_id=games["Ludo"], query="How is a token entered into play?"),
            lambda m: f"Enter a token [ref:{results(m)[-1].artifact['hits'][0]['ref']}].",
        ),
    )
    screen = await chat.ask("What happens on a six?")
    assert screen.step_names == ["Listed 3 games", "Searched Ludo rulebook: How is a token entered into play? (6 passages)"]
    assert screen.answer == "Enter a token [1].\n\n**Sources**\n\n- [1] Rules – Gameplay · p. 2"
    assert len(screen.images) == 1 and screen.images[0].endswith("/pages/2")
    assert "".join(screen.streamed[-1:]).startswith("Enter a token")


async def test_text_before_a_tool_call_stays_above_it(monkeypatch, games):
    def script(messages):
        if results(messages):
            return "Done."
        return "Let me look. ", [call("list_games")]

    screen = await Chat(monkeypatch, script).ask("Which games?")
    assert screen.messages == ["Let me look.", "Done."]


async def test_follow_up_can_cite_an_earlier_passage(monkeypatch, games):
    chat = Chat(monkeypatch, rules_answer(games["Ludo"]))
    await chat.ask("What happens on a six?")
    ref = (await chat.state())["messages"][-2].artifact["hits"][0]["ref"]
    chat.restart()
    assert "**Sources**" in (await chat.ask("Why?", steps(f"As before [ref:{ref}]."))).answer


async def test_chat_works_after_stop(monkeypatch, games):
    from table_judge.agent.tools import rulebooks as rulebook_tools

    real, searching = rulebook_tools.search_chunks, asyncio.Event()

    async def slow(*args, **kwargs):
        searching.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(rulebook_tools, "search_chunks", slow)
    chat = Chat(monkeypatch, steps([call("list_games"), call("search_rulebook", game_id=games["Ludo"], query="six")]))
    task = asyncio.create_task(chat.ask("What happens on a six?"))
    await searching.wait()
    await asyncio.sleep(0.3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)

    monkeypatch.setattr(rulebook_tools, "search_chunks", real)
    assert "**Sources**" in (await chat.ask("How do I win?", rules_answer(games["Ludo"]))).answer
    sent = chat.model.requests[-1]
    calls = [c["id"] for m in sent if m.type == "ai" for c in m.tool_calls]
    assert sorted(calls) == sorted(m.tool_call_id for m in sent if m.type == "tool")


async def test_errors_are_not_shown_to_players(monkeypatch, games):
    def script(_messages):
        raise RuntimeError("key sk-secret rejected by https://internal")

    screen = await Chat(monkeypatch, script).ask("Hi")
    assert "try again" in screen.answer and "secret" not in screen.answer


def paths(value, path=""):
    """Every value in a nested event, as "path = value"."""
    if isinstance(value, dict | list):
        for key, item in value.items() if isinstance(value, dict) else enumerate(value):
            yield from paths(item, f"{path}.{key}")
    else:
        yield f"{path} = {value}"


def test_sentry_is_off_without_a_dsn(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "")
    assert monitoring.start() is False


async def test_sentry_reports_leave_out_what_players_wrote(monkeypatch, games):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    events = []
    words = "-".join(["my", "secret", "words"])  # reports quote source code, so not written out here

    class Transport(sentry_sdk.transport.Transport):
        def capture_envelope(self, envelope):
            events.extend(item.payload.json for item in envelope.items if item.type == "event")

        def flush(self, *args, **kwargs):
            pass

    monitoring.start(dsn="https://public@example.invalid/1", transport=Transport(), auto_session_tracking=False)
    try:
        server = FastAPI()

        @server.post("/x")
        async def fail(body: dict):
            private = body["text"]
            raise ValueError(f"could not save\nDETAIL: {private}")

        client = TestClient(server, raise_server_exceptions=False, cookies={"access_token": words})
        client.post(f"/x?token={words}", json={"text": words}, headers={"x-note": words})

        def script(_messages):
            raise RuntimeError("model failed")

        await Chat(monkeypatch, script).ask(words)
        logging.getLogger("app").error("No good: %s", words)
    finally:
        sentry_sdk.init()  # off again
    errors = [e["exception"]["values"][-1]["value"] for e in events if "exception" in e]
    assert errors == ["could not save", "model failed"]
    assert events[-1]["logentry"] == {"message": "No good: %s"}
    leaks = [where for event in events for where in paths(event) if words in where]
    assert not leaks


def test_sentry_times_requests_and_chat_answers_without_private_data(monkeypatch):
    from fastapi import FastAPI, WebSocket
    from starlette.testclient import TestClient

    spans, words = [], "-".join(["my", "secret", "words"])

    class Transport(sentry_sdk.transport.Transport):
        def capture_envelope(self, envelope):
            spans.extend(span for item in envelope.items if item.type == "span" for span in item.payload.json["items"])

        def flush(self, *args, **kwargs):
            pass

    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "")
    monitoring.start(dsn="https://public@example.invalid/1", transport=Transport(), auto_session_tracking=False)
    try:
        server = FastAPI()

        @server.get("/{path:path}")
        async def get(path: str):
            return "ok"

        @monitoring.timed("Chat answer")
        async def answer(_question):
            pass

        @server.websocket("/chat/ws/socket.io/")
        async def chat(socket: WebSocket):
            await socket.accept()
            for _ in range(2):
                await answer(await socket.receive_text())
            await socket.send_text("done")

        client = TestClient(server, cookies={"access_token": words})
        for path in ("/auth/complete", "/healthz", "/chat/assets/index.js", "/chat/ws/socket.io/"):
            client.get(f"{path}?token={words}", headers={"x-note": words})
        with client.websocket_connect(f"/chat/ws/socket.io/?token={words}") as socket:
            socket.send_text(words)
            socket.send_text(words)
            socket.receive_text()
        sentry_sdk.flush()
    finally:
        sentry_sdk.init()  # off again
    timed = [s for s in spans if s["is_segment"]]
    assert [s["name"] for s in timed].count("Chat answer") == 2 and len(timed) == 3
    assert len({s["trace_id"] for s in timed}) == 3
    assert any("/auth/complete" in str(s) for s in timed)
    assert words not in str(spans)


@pytest.mark.parametrize(
    ("setting", "shown"), [("", ["info", "library warning"]), ("debug", ["debug", "info", "library warning"])]
)
def test_log_level(setting, shown):
    code = """if True:
        import logging
        from table_judge.core import monitoring
        monitoring.set_log_level()
        def log(level, text, path=monitoring.__file__):
            logger = logging.getLogger("x")
            if logger.isEnabledFor(level):
                logger.handle(logger.makeRecord("x", level, path, 1, text, (), None))
        log(10, "debug"); log(20, "info"); log(20, "library info", "/lib/x.py"); log(30, "library warning", "/lib/x.py")
        """
    run = subprocess.run(
        [sys.executable, "-c", code], env={**os.environ, "LOG_LEVEL": setting}, capture_output=True, text=True
    )
    assert [line.split(": ")[-1] for line in run.stderr.splitlines()] == shown


async def test_expired_session_is_signed_out(monkeypatch, games):
    chat = Chat(
        monkeypatch, steps(call("create_variant", game_id=games["Ludo"], name="X"), lambda m: results(m)[0].text)
    )
    assert (await chat.ask("Create X")).answer.startswith("Not allowed")
