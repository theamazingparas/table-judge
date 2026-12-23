"""Compare the cost of a 30-question chat with context editing and summarization on and off.

This calls the real model, so it costs money: 60 questions in all. It asks before starting.
Tokens and cost are read from LangSmith, so LANGSMITH_TRACING and its API key must be set. Nothing is
saved: the chats use a temporary memory.

    docker compose run --rm setup python scripts/measure_context_costs.py --game "Ludo"
"""

import argparse
import asyncio
import os
import sys
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
load_dotenv()

QUESTIONS = [
    "We're playing {game} with 4 players and I'm the youngest. How do we set up?",
    "Who goes first?",
    "What can I do on my turn?",
    "Can I skip my turn?",
    "What happens if two of us want the same thing at once?",
    "How does the game end?",
    "How do I win?",
    "What if there's a tie?",
    "Is anything different on the first turn?",
    "Can I undo a move?",
]
OFF = {"CONTEXT_EDIT_TOKENS": "0", "CONTEXT_SUMMARY_TOKENS": "0"}


def question(i: int, game: str) -> str:
    text = QUESTIONS[i % len(QUESTIONS)].format(game=game)
    return text if i < len(QUESTIONS) else f"Coming back to this, in round {i}: {text}"


async def chat(name: str, settings: dict, game: str, count: int, run: str) -> None:
    from table_judge.agent.context import ChatContext
    from table_judge.agent.graph import build_agent

    with mock.patch.dict(os.environ, settings):
        agent = build_agent()
    thread = str(uuid.uuid4())
    for i in range(count):
        config = {
            "configurable": {"thread_id": thread},
            "run_name": "Context cost test",
            "metadata": {"cost_test": run, "cost_mode": name, "cost_question": i + 1},
        }
        started = time.monotonic()
        state = await agent.ainvoke(
            {"messages": [{"role": "user", "content": question(i, game)}]}, config=config, context=ChatContext()
        )
        cited = "[ref:" in state["messages"][-1].text
        seconds = time.monotonic() - started
        print(f"{name:>3} {i + 1:>2}/{count}  {seconds:5.1f}s  {'cited' if cited else 'NO CITATION'}", flush=True)


def read_costs(run: str, since: datetime) -> dict:
    """Model calls by mode and question, from LangSmith: tokens in, cost, and whether it was a summary."""
    from langsmith import Client

    client = Client()
    project = client.sessions.resolve(
        kind="AGENT",
        id=os.environ["LANGSMITH_AGENT_ID"],
        environment=os.environ["LANGSMITH_AGENT_ENVIRONMENT"].upper(),
    ).session_id
    calls = defaultdict(list)
    for item in client.runs.query_v2(
        project_ids=[project],
        run_type="LLM",
        min_start_time=since,
        trace_filter=f'and(eq(metadata_key, "cost_test"), eq(metadata_value, "{run}"))',
        selects=["ID", "METADATA", "PROMPT_TOKENS", "TOTAL_COST"],
    ):
        meta = item.metadata or {}
        summary = meta.get("lc_source") == "summarization"
        calls[meta.get("cost_mode"), int(meta.get("cost_question") or 0)].append(
            (item.prompt_tokens or 0, float(item.total_cost or 0), summary)
        )
    return calls


def report(calls: dict, count: int) -> bool:
    print("\nInput tokens per question (all model calls, summaries included)")
    print(f"{'question':>8} {'on':>9} {'off':>9}")
    for i in range(1, count + 1):
        tokens = {mode: sum(c[0] for c in calls[mode, i]) for mode in ("on", "off")}
        mark = "  + summary" if any(c[2] for c in calls["on", i]) else ""
        print(f"{i:>8} {tokens['on']:>9,} {tokens['off']:>9,}{mark}")
    cost = {mode: sum(c[1] for i in range(1, count + 1) for c in calls[mode, i]) for mode in ("on", "off")}
    summaries = sum(c[1] for i in range(1, count + 1) for c in calls["on", i] if c[2])
    print(f"\nTotal cost   on: ${cost['on']:.4f} (summaries ${summaries:.4f})   off: ${cost['off']:.4f}")
    return cost["on"] < cost["off"]


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--game", required=True, help="a game whose rulebook is in the database")
    parser.add_argument("--questions", type=int, default=30)
    parser.add_argument("--yes", action="store_true", help="start without asking")
    args = parser.parse_args()
    needed = ("LANGSMITH_API_KEY", "LANGSMITH_AGENT_ID", "LANGSMITH_AGENT_ENVIRONMENT")
    if os.getenv("LANGSMITH_TRACING", "").lower() != "true" or not all(map(os.getenv, needed)):
        print("Set LANGSMITH_TRACING=true and the other LANGSMITH_ settings first.", file=sys.stderr)
        return 1
    if not args.yes and input(f"Ask the real model {args.questions * 2} questions? [y/N] ").strip().lower() != "y":
        return 1

    from langchain_core.tracers.langchain import wait_for_all_tracers
    from langgraph.checkpoint.memory import InMemorySaver

    from table_judge.core import chat_history, db
    from table_judge.knowledge import store as game_facts

    run, since = uuid.uuid4().hex, datetime.now(UTC) - timedelta(minutes=1)
    await db.open_pool()
    try:
        game_facts.open_store()
        chat_history._checkpointer = InMemorySaver()
        await asyncio.gather(
            chat("on", {}, args.game, args.questions, run), chat("off", OFF, args.game, args.questions, run)
        )
    finally:
        await db.close_pool()
    wait_for_all_tracers()

    print("Waiting for LangSmith to work out the costs ...", flush=True)
    calls, last = {}, -1
    for _ in range(18):  # until no more calls arrive and all of them have a cost
        await asyncio.sleep(10)
        calls = read_costs(run, since)
        found = sum(map(len, calls.values()))
        if found and found == last and all(c[1] for group in calls.values() for c in group):
            break
        last = found
    else:
        print("Some calls have no cost yet, so the totals below may be too low.", file=sys.stderr)
    cheaper = report(defaultdict(list, calls), args.questions)
    print("Cheaper with the feature on." if cheaper else "NOT cheaper with the feature on.")
    return 0 if cheaper else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
