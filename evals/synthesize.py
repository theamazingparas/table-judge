"""Writes evals/seed/synthetic.draft.yaml: one-question tests made by DeepEval's Synthesizer from the local
rulebook chunks. Costs money (the scoring model writes the questions). Read it against the rulebook, fix
or drop tests, and copy the good ones into synthetic.yaml, which the evals run.

    PYTHONPATH=. uv run --with deepeval==4.3.7 python evals/synthesize.py
"""

import asyncio
import random

import yaml
from conftest import ROOT, judge_model
from deepeval.synthesizer import Synthesizer
from deepeval.synthesizer.config import StylingConfig

from table_judge.core import db

PER_GAME = 6


async def chunks() -> list[dict]:
    await db.open_pool()
    async with db.pool().connection() as conn:
        rows = await (await conn.execute("select game_name, heading, content, page_start, page_end from public.rulebook_chunks")).fetchall()
    await db.close_pool()
    picked, rng = [], random.Random(7)
    for game in sorted({r["game_name"] for r in rows}):
        own = [r for r in rows if r["game_name"] == game and len(r["content"]) > 300]  # skip headings-only bits
        picked += rng.sample(own, min(PER_GAME, len(own)))
    return picked


def text(chunk: dict) -> str:
    return f"{chunk['game_name']} rulebook, {chunk['heading'] or ''}:\n{chunk['content']}"


def main() -> None:
    picked = asyncio.run(chunks())
    synthesizer = Synthesizer(
        model=judge_model(),
        styling_config=StylingConfig(
            scenario="Players at a table ask a board game rules assistant a quick question during a game.",
            task="Answer a rules question from the game's official rulebook.",
            input_format="One short, casual question a player would type on a phone, naming the game.",
            expected_output_format="The ruling in one or two short sentences.",
        ),
    )
    goldens = synthesizer.generate_goldens_from_contexts(
        contexts=[[text(c)] for c in picked],
        max_goldens_per_context=1,
    )
    tests = []
    by_text = {text(c): c for c in picked}
    for n, golden in enumerate(goldens, 1):
        chunk = by_text[golden.context[0]]
        step = {"ask": golden.input}
        if chunk["page_start"] == chunk["page_end"]:
            step["page"] = chunk["page_start"]
        tests.append({"name": f"synthetic-{n:02}", "steps": [step], "expected": f"1. {golden.expected_output}"})
    (ROOT / "evals" / "seed" / "synthetic.draft.yaml").write_text(
        "# Made by evals/synthesize.py. Check each test against the rulebook before copying it to synthetic.yaml.\n"
        + yaml.safe_dump(tests, sort_keys=False, allow_unicode=True, width=110)
    )
    print(f"wrote {len(tests)} tests")


if __name__ == "__main__":
    main()
