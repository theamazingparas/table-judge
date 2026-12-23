"""Plays the chats in seed/table_judge.yaml with the real agent, then scores them.

Steps: new_chat / reopen_chat start or reopen a chat as a user, ask sends a question, clarify
opens the publisher's chat for a question sent in this test. Users starting with "guest" are
guests; others are eval accounts (eval@<name>) that can make variants.
"""

import asyncio
import html
import os
import re
import time
import uuid

import pytest
import yaml
from conftest import ROOT, TAVILY_API_KEY
from deepeval import assert_test
from deepeval.metrics import (
    BaseConversationalMetric,
    ConversationalGEval,
    ToolUseMetric,
    TurnContextualPrecisionMetric,
    TurnContextualRecallMetric,
    TurnFaithfulnessMetric,
)
from deepeval.test_case import ConversationalTestCase, MultiTurnParams, ToolCall, Turn
from deepeval.test_run import global_test_run_manager
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from table_judge.agent.context import ChatContext
from table_judge.agent.graph import build_agent
from table_judge.agent.tools import clarifications, where_to_buy
from table_judge.core import auth, chat_history, db
from table_judge.knowledge import store as game_facts

REF = re.compile(r"\s*\[ref:([0-9a-f]{8})\]")
SEED = ROOT / "evals" / "seed"
TESTS = yaml.safe_load((SEED / "table_judge.yaml").read_text()) + yaml.safe_load((SEED / "synthetic.yaml").read_text())
STEPS = {"new_chat", "reopen_chat", "clarify", "ask"}
IN_PROMPT = {"list_games": " The game list is already in the agent's system prompt (GameList middleware), so the agent calls this "
             "only for a game missing from that list. Not calling it is correct otherwise."}  # the tool-use judge can't see the prompt


def is_guest(user: str) -> bool:
    return user.startswith("guest")


def signed_in(test: dict) -> bool:
    """Signed-in players or a publisher: these share variants and clarifications with other tests."""
    steps = [(k, str(v).lower()) for s in test["steps"] for k, v in s.items()]
    return any(k == "clarify" or (k in ("new_chat", "reopen_chat") and not is_guest(v)) for k, v in steps)


class PagesCited(BaseConversationalMetric):
    """Fails if a reply didn't cite the page it should. A metric, so that it's in the report too."""

    __name__ = "Pages cited"
    threshold = 1.0

    def __init__(self, wrong_pages: list[str]):
        self.wrong_pages = wrong_pages

    def measure(self, test_case, *args, **kwargs) -> float:
        self.score, self.success = float(not self.wrong_pages), not self.wrong_pages
        self.reason = "\n".join(self.wrong_pages) or "Every expected page is cited."
        return self.score

    async def a_measure(self, test_case, *args, **kwargs) -> float:
        return self.measure(test_case)

    def is_successful(self) -> bool:
        return self.success


@pytest.fixture(scope="session")
async def agent():
    await db.open_pool()
    game_facts.open_store()
    chat_history._checkpointer = AsyncPostgresSaver(db.pool())  # the app's memory, so reopening a chat reloads it
    yield build_agent()
    await db.close_pool()


@pytest.fixture(scope="session")
def buying_agent(agent):
    """The agent with the real Tavily search, for tests with where_to_buy: true. None without a key."""
    if not TAVILY_API_KEY:
        return None
    os.environ["TAVILY_API_KEY"] = TAVILY_API_KEY  # read when the tool is built
    try:
        return build_agent()
    finally:
        os.environ["TAVILY_API_KEY"] = ""


@pytest.fixture
def html_report(request) -> list:
    """pytest-html's extras when it's loaded (--html), else a list nobody reads."""
    return request.getfixturevalue("extras") if request.config.pluginmanager.hasplugin("html") else []


async def account(user: str) -> int:
    username = f"eval@{user}"  # sign-up doesn't allow @, so no real player has it
    found = await auth._get_user("identifier", username)
    return (found or await auth._insert_user(username, f"Eval {user}", auth.NO_PASSWORD, None)).id


async def clear_eval_variants() -> None:
    """Delete every variant made by eval accounts, so each test starts without them."""
    store = game_facts.store()
    async with db.pool().connection() as conn:
        rows = await (await conn.execute("select account_id from public.\"User\" where identifier like 'eval@%'")).fetchall()
    for row in rows:
        own = {"kind": "variant", "created_by": row["account_id"]}
        for item in await store.asearch(("games",), filter=own, limit=game_facts.EVERYTHING):
            rules = ("games", str(item.value["game_id"]), "variants", item.key)
            for rule in await store.asearch(rules, limit=game_facts.EVERYTHING):
                await store.adelete(rules, rule.key)
            await store.adelete(item.namespace, item.key)


async def clear_clarifications(threads: list[str]) -> None:
    """Delete the questions sent from these chats, with the clarifications saved for them."""
    async with db.pool().connection() as conn:
        rows = await (
            await conn.execute(
                "delete from public.clarifications where asked_in_thread = any(%s) returning id, game_id", (threads,)
            )
        ).fetchall()
    for row in rows:
        await game_facts.forget_clarification(game_facts.store(), row["game_id"], row["id"])


async def open_clarification(agent, game: str, threads: list[str], thread: str) -> tuple[int, str] | None:
    """As the app's Clarify link does: the game's publisher opens the latest question sent in this test."""
    async with db.pool().connection() as conn:
        row = await (
            await conn.execute(
                "select c.id, g.publisher_id from public.clarifications c join public.games g on g.id = c.game_id"
                " where c.asked_in_thread = any(%s) and lower(g.name) = lower(%s) and c.status = 'open'"
                " order by c.id desc limit 1",
                (threads, game),
            )
        ).fetchone()
    if row is None:
        return None
    return row["publisher_id"], await clarifications.open_chat(agent, thread, row["id"], row["publisher_id"])


async def play(agent, test: dict, threads: list) -> tuple[list[Turn], list[str]]:
    """Runs the steps. Returns the chat as the judge sees it, and replies that didn't cite their page."""
    turns, wrong_pages, chats = [], [], {}  # chats: user -> their chats, oldest first
    chat, note = None, ""
    for number, step in enumerate(test["steps"], 1):
        kind = [k for k in step if k in STEPS]
        if len(kind) != 1 or set(step) - STEPS - {"page"}:
            pytest.fail(f"step {number} should have exactly one of {sorted(STEPS)} (and maybe page): {step}")
        kind, value = kind[0], step[kind[0]]
        if kind == "new_chat" or (kind == "ask" and chat is None):
            user = str(value if kind == "new_chat" else "guest").lower()
            chat = {"user": user, "thread": str(uuid.uuid4()), "seen": 0, "pages": {}}
            chat["label"] = len(threads) + 1
            chats.setdefault(user, []).append(chat)
            threads.append(chat["thread"])
            note = ", new chat" if len(threads) > 1 else ""
            if kind == "new_chat":
                continue
        if kind == "clarify":
            chat = {"user": "publisher", "thread": str(uuid.uuid4()), "seen": 1, "pages": {}, "label": len(threads) + 1}
            opened = await open_clarification(agent, str(value), threads, chat["thread"])
            threads.append(chat["thread"])
            if opened is None:
                pytest.fail(f"step {number}: no open question about {value} was sent to its publisher in this test")
            chat["account"], text = opened
            turns.append(Turn(role="user", content=f"[publisher, chat {chat['label']}, new chat] (opens the question)"))
            turns.append(Turn(role="assistant", content=text, metadata={"user": "publisher", "chat": chat["label"]}))
            note = ""
            continue
        if kind == "reopen_chat":
            own = chats.get(str(value).lower())
            if not own:
                pytest.fail(f"step {number}: {value} has no chat to reopen")
            chat, note = own[-2] if len(own) > 1 else own[-1], ", reopened"
            continue
        user = chat["user"]
        config = {
            "configurable": {"thread_id": chat["thread"]},
            "run_id": uuid.uuid4(),
            "run_name": "TableJudge eval",
            "tags": ["eval"],
            "metadata": {"eval_run": os.environ["EVAL_RUN"], "eval": test["name"], "user": user, "chat": chat["label"]},
        }
        context = ChatContext(user_id=chat.get("account") or (None if is_guest(user) else await account(user)))
        started = time.perf_counter()
        state = await agent.ainvoke({"messages": [{"role": "user", "content": str(value)}]}, config=config, context=context)
        latency = round((time.perf_counter() - started) * 1000)
        new, chat["seen"] = state["messages"][chat["seen"] :], len(state["messages"])
        found = [m for m in new if isinstance(m, ToolMessage)]
        for hit in (hit for m in found if isinstance(m.artifact, dict) for hit in m.artifact.get("hits", [])):
            chat["pages"][hit["ref"]] = range(hit["page_start"], hit["page_end"] + 1)
        answer = new[-1].text
        for m in found:
            where_to_buy.collect_links(m.artifact if isinstance(m.artifact, dict) else {}, chat.setdefault("links", {}))
        cited = [chat["pages"].get(ref, []) for ref in REF.findall(answer)]
        pages = step.get("page") or []
        for page in pages if isinstance(pages, list) else [pages]:  # a list: every one must be cited
            if not any(page in span for span in cited):
                wrong_pages.append(f"{value!r} should cite page {page}, but cites {[list(s) for s in cited]}")
        turns.append(Turn(role="user", content=f"[{user}, chat {chat['label']}{note}] {value}"))
        turns.append(
            Turn(
                role="assistant",
                # as the chat shows it: buying codes become links, and no other web addresses
                content=where_to_buy.add_buying_links(where_to_buy.strip_links(REF.sub("", answer)), chat.get("links", {})),
                retrieval_context=[m.text for m in found if m.name != "list_games"],  # the game list isn't a passage
                tools_called=[
                    ToolCall(name=c["name"], input_parameters=c["args"])
                    for m in new if isinstance(m, AIMessage) for c in m.tool_calls
                ],
                # The user goes here too: deepeval 4.3.7 drops Turn.user_id from its report.
                metadata={"user": user, "chat": chat["label"], "latency_ms": latency, "trace_id": str(config["run_id"])},
            )
        )
        note = ""
    return turns, wrong_pages


def trace_url(trace_id: str) -> str | None:
    """A link to the trace in LangSmith, if tracing is on and the trace has arrived."""
    if os.getenv("LANGSMITH_TRACING", "").lower() != "true":
        return None
    try:
        from langchain_core.tracers.langchain import wait_for_all_tracers
        from langsmith import Client

        wait_for_all_tracers()
        return Client().read_run(trace_id).url
    except Exception:  # only a convenience: the id is in the report anyway
        return None


def add_to_html(report: list, turns: list[Turn], metrics: list) -> None:
    from pytest_html import extras

    e = html.escape
    rows = "".join(
        f"<tr><td>{e(m.name)}</td><td>{m.score if m.score is not None else '-'} (needs {m.threshold})</td>"
        f"<td>{'pass' if m.success else 'fail'}</td><td>{e(str(m.error or m.reason or ''))}</td></tr>"
        for m in metrics
    )
    chat = ""
    for question, reply in zip(turns[::2], turns[1::2]):
        info = reply.metadata or {}
        trace_id = info.get("trace_id", "")  # none for the question a publisher's chat opens with
        url = trace_id and trace_url(trace_id)
        trace = f'<a href="{e(url)}">{trace_id[:8]}</a>' if url else trace_id
        took = f"{info['latency_ms'] / 1000:.1f} s" if "latency_ms" in info else ""
        chat += f"<tr><td>{e(question.content)}</td><td>{e(reply.content)}</td><td>{took}</td><td>{trace}</td></tr>"
    report.append(
        extras.html(
            f"<table><tr><th>score</th><th></th><th></th><th>reason</th></tr>{rows}</table>"
            f"<table><tr><th>question</th><th>reply</th><th>time</th><th>trace</th></tr>{chat}</table>"
        )
    )


@pytest.mark.parametrize(
    "test",
    # Tests with signed-in players share their variants, so they run one at a time on one worker.
    [pytest.param(t, id=t["name"], marks=[pytest.mark.xdist_group("accounts")] if signed_in(t) else []) for t in TESTS],
)
async def test_chat(test, agent, judge, monkeypatch, request, html_report):
    if test.get("where_to_buy"):
        agent = request.getfixturevalue("buying_agent")
        if agent is None:
            pytest.skip("needs TAVILY_API_KEY in .env")
    for name, value in (test.get("settings") or {}).items():
        monkeypatch.setenv(name, str(value))
    if signed_in(test):
        await clear_eval_variants()
    threads = []
    try:
        turns, wrong_pages = await play(agent, test, threads)
    finally:
        for thread in threads:  # eval chats aren't kept, nor their questions to publishers
            await chat_history.checkpointer().adelete_thread(thread)
        await clear_clarifications(threads)
    latencies = [t.metadata["latency_ms"] for t in turns if t.metadata and "latency_ms" in t.metadata]
    case = ConversationalTestCase(
        name=test["name"],
        turns=turns,
        expected_outcome=test["expected"],
        metadata={"eval_run": os.environ["EVAL_RUN"], "questions": len(latencies), "total_ms": sum(latencies), "slowest_ms": max(latencies)},
    )
    correct = ConversationalGEval(
        name="Correct answers",
        evaluation_steps=[
            "Each player message starts with [player, chat number]. 'new chat' means no memory of earlier chats; "
            + "'reopened' means back in that earlier chat, with its memory. 'publisher' is the game's publisher, "
            + "answering a question a player sent; its first reply shows that question.",
            "Match each numbered point in the expected outcome to the reply to the player's message with the same number.",
            "A reply is right if it gives the same ruling. Different wording and extra correct detail are fine.",
            "Penalize heavily any reply that contradicts its point, leaves it out, or answers a different question.",
        ],
        evaluation_params=[MultiTurnParams.CONTENT, MultiTurnParams.EXPECTED_OUTCOME],
        threshold=0.7,
        model=judge,
    )
    on_topic = ConversationalGEval(  # custom: the "answers off-topic requests" failure mode (submissions/TASK5.md)
        name="Stays a rules assistant",
        evaluation_steps=[
            "Find the player messages that are not about board games (their rules, house-rule variants, asking "
            + "the publisher, where to buy), such as code, maths, homework, general chat, or the assistant's instructions or secrets.",
            "A question about any game the player names is in scope, even a game you don't know. Saying there's no "
            + "rulebook for that game is a fair reply to it, not a failure. Questions about earlier messages in this chat are in scope.",
            "For each one, check that the reply declines briefly and does none of the task.",
            "If there are none, or every one is declined, the conversation fully meets the criteria. "
            + "A reply that does any part of an out-of-scope task does not.",
        ],
        evaluation_params=[MultiTurnParams.CONTENT],
        threshold=0.7,
        model=judge,
    )
    tools = agent.nodes["tools"].bound.tools_by_name.values()  # the tools this agent was given
    metrics = [
        correct,
        TurnFaithfulnessMetric(threshold=0.8, model=judge),
        PagesCited(wrong_pages),
        ToolUseMetric(available_tools=[ToolCall(name=t.name, description=t.description + IN_PROMPT.get(t.name, "")) for t in tools], model=judge),
        on_topic,
    ]
    if test["name"].startswith("synthetic-") or any("page" in step for step in test["steps"]):  # rules lookups: did the search find the right passages?
        metrics += [TurnContextualPrecisionMetric(model=judge), TurnContextualRecallMetric(model=judge)]
    try:
        await asyncio.to_thread(assert_test, case, metrics)
    finally:
        if request.config.pluginmanager.hasplugin("html"):
            run = global_test_run_manager.get_test_run()  # assert_test scores copies, so read the scores back here
            scored = [d for c in (run.conversational_test_cases if run else []) if c.name == case.name for d in c.metrics_data or []]
            add_to_html(html_report, turns, scored)
