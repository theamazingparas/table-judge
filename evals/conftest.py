"""Eval setup. Everything here calls the real models, so each run costs money. See evals/README.md."""

import os
from pathlib import Path

import pytest
from dotenv import dotenv_values, load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
# Read from the file: parallel workers inherit the blanked variable below. Only where_to_buy tests use it.
TAVILY_API_KEY = dotenv_values(ROOT / ".env").get("TAVILY_API_KEY") or os.getenv("TAVILY_API_KEY") or ""
os.environ.update(
    # Always the local Docker database, never the one in .env.
    SUPABASE_DB_URL=f"postgresql://postgres:postgres@127.0.0.1:{os.getenv('DB_PORT') or 54329}/tablejudge",
    TAVILY_API_KEY="",  # no buying links, except in where_to_buy tests
    DEEPEVAL_RESULTS_FOLDER=str(ROOT / "evals" / "reports"),
    # A strong judge model can take minutes; DeepEval's defaults are shorter.
    DEEPEVAL_PER_ATTEMPT_TIMEOUT_SECONDS_OVERRIDE="300",
    DEEPEVAL_PER_TASK_TIMEOUT_SECONDS_OVERRIDE="1200",
)
os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "1")
# One id per run, shared by the parallel workers: traces of a run carry it in their metadata.
os.environ.setdefault("EVAL_RUN", __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S"))

from deepeval.models import OpenRouterModel  # noqa: E402
from langsmith.wrappers import wrap_openai  # noqa: E402


class TracedJudge(OpenRouterModel):
    """The scoring model, with every call traced to LangSmith (tags eval and judge): its prompt,
    reply, time and tokens. DeepEval builds a new OpenAI client for each call, here."""

    def load_model(self, async_mode: bool = False):
        extra = {"tags": ["eval", "judge"], "metadata": {"eval_run": os.environ["EVAL_RUN"]}}
        return wrap_openai(super().load_model(async_mode), chat_name="DeepEval judge", tracing_extra=extra)


def judge_model() -> OpenRouterModel:
    return TracedJudge(
        model=os.getenv("EVAL_MODEL") or "anthropic/claude-haiku-5.5",
        api_key=os.environ["OPENAI_API_KEY"],
        base_url=os.getenv("OPENAI_BASE_URL") or None,
        # Without a limit, OpenRouter can hold credits for the model's longest possible answer.
        generation_kwargs={"max_tokens": 16000},
    )


@pytest.fixture(scope="session")
def judge() -> OpenRouterModel:
    return judge_model()
