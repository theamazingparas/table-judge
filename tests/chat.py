"""Runs a real chat turn (app.on_message, the agent, its tools and the database) with a scripted
model, and records what the player sees and what the model is sent."""

import json
import re
import types
import uuid
from collections.abc import Callable

import chainlit
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

from table_judge.agent import context_limits
from table_judge.agent import graph as agent
from table_judge.web import chainlit_app as app

Reply = tuple[str, list[dict]]


def call(name: str, /, **args) -> dict:
    return {"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:8]}"}


def results(messages: list) -> list[ToolMessage]:
    """The tool results of the current question."""
    return [m for m in messages[context_limits.current_question(messages) :] if isinstance(m, ToolMessage)]


class FakeModel(BaseChatModel):
    script: Callable[[list], Reply] | None = None
    requests: list = []  # every request for an answer
    summaries: list = []  # every request for a summary
    summary: Callable[[str], str] = lambda text: "Game: Ludo"
    tools: list = []

    @property
    def _llm_type(self):
        return "fake"

    def bind_tools(self, tools, **kwargs):
        self.tools = tools
        return self

    def _reply(self, messages) -> Reply:
        if messages[0].text.startswith("You keep notes"):
            self.summaries.append(messages[1].text)
            return self.summary(messages[1].text), []
        self.requests.append(list(messages))
        text = self.script([m for m in messages if not isinstance(m, SystemMessage)])
        return text if isinstance(text, tuple) else (text, [])

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        text, calls = self._reply(messages)
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=text, tool_calls=calls))])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        text, calls = self._reply(messages)
        for piece in re.findall(r"[\s\S]{1,3}", text):  # cuts through words, codes and addresses
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=piece))
            if run_manager:
                run_manager.on_llm_new_token(piece, chunk=chunk)
            yield chunk
        for i, c in enumerate(calls):
            part = {"name": c["name"], "args": json.dumps(c["args"]), "id": c["id"], "index": i}
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[part]))


class Screen:
    """Stands in for Chainlit."""

    def __init__(self, thread_id: str, user):
        screen = self
        self.messages, self.streamed, self.steps, self.images = [], [], [], []

        class Message:
            parent_id = "run"

            def __init__(self, content=""):
                self.content, self.elements, self.shown = content, [], ""

            async def stream_token(self, token):
                self.shown += token
                screen.streamed.append(self.shown)

            async def send(self):
                screen.messages.append(self.content)
                screen.images += [e.url for e in self.elements]

        class Step:
            def __init__(self, name, type):
                self.name, self.is_error, self.input, self.output = name, False, None, None

            async def send(self):
                pass

            async def update(self):
                screen.steps.append(self)

        self.cl = types.SimpleNamespace(
            Message=Message,
            Step=Step,
            Image=lambda url, **_: types.SimpleNamespace(url=url),
            context=types.SimpleNamespace(session=types.SimpleNamespace(token=user, thread_id=thread_id)),
        )

    @property
    def answer(self) -> str:
        return self.messages[-1]

    @property
    def step_names(self) -> list[str]:
        return [s.name for s in self.steps]


class Chat:
    def __init__(self, monkeypatch, script, user=None, thread_id=None, **model):
        self.monkeypatch, self.user = monkeypatch, user
        self.thread_id = thread_id or str(uuid.uuid4())
        self.model = FakeModel(script=script, requests=[], summaries=[], **model)
        monkeypatch.setattr(agent, "ChatOpenAI", lambda **_: self.model)
        monkeypatch.setattr(app, "_agent", None)

        async def current_user(token):
            return token

        monkeypatch.setattr(app.auth, "current_user", current_user)

    def restart(self) -> None:
        self.monkeypatch.setattr(app, "_agent", None)

    async def ask(self, text: str, script=None, user=None) -> Screen:
        if script:
            self.model.script = script
        screen = Screen(self.thread_id, user or self.user)
        self.monkeypatch.setattr(app, "cl", screen.cl)
        await app.on_message(types.SimpleNamespace(content=text))
        return screen

    async def state(self) -> dict:
        return (await app.get_agent().aget_state({"configurable": {"thread_id": self.thread_id}})).values


def rules_answer(game_id: int, query: str | None = None) -> Callable[[list], Reply]:
    """Looks the question up, then answers from the first passage found."""

    def script(messages):
        found = results(messages)
        if not found:
            question = query or messages[-1].text
            return "", [call("search_rulebook", game_id=game_id, query=question)]
        ref = re.search(r"ref=([0-9a-f]{8}).*\n(?:#.*\n)*(.*)", found[0].text)
        return (f"{ref[2]} [ref:{ref[1]}]", []) if ref else ("The rulebook doesn't cover it.", [])

    return script


def steps(*replies) -> Callable[[list], Reply]:
    """One reply after another; each a text, a call, a list of calls, or a function of the messages."""
    queue = list(replies)

    def script(messages):
        reply = queue.pop(0)
        if callable(reply):
            reply = reply(messages)
        if isinstance(reply, tuple):
            return reply
        if isinstance(reply, dict):
            reply = [reply]
        return ("", reply) if isinstance(reply, list) else (reply, [])

    return script


__all__ = ["AIMessage", "Chat", "HumanMessage", "call", "chainlit", "results", "rules_answer", "steps"]
