"""Builds the TableJudge LangChain agent.

The model is called through the OpenAI SDK (wrapped by langchain-openai's
ChatOpenAI), pointed at any OpenAI-compatible endpoint. By default that is
OpenRouter.
"""

import os

from langchain.agents import create_agent
from langchain_openai import ChatOpenAI

from table_judge.agent import context_limits
from table_judge.agent.context import ChatContext
from table_judge.agent.prompts import SYSTEM_PROMPT
from table_judge.agent.tools import clarifications, where_to_buy
from table_judge.agent.tools import variants as variant_tools
from table_judge.agent.tools.rulebooks import GameList, list_games, search_rulebook
from table_judge.core import chat_history
from table_judge.core.config import (
    DEFAULT_BASE_URL,
    ConfigError,
    check_tracing_config,
    model_name,
)
from table_judge.knowledge import store as game_facts


def build_agent():
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise ConfigError(
            "OPENAI_API_KEY is not set. Copy .env.example to .env and add your OpenRouter key."
        )
    check_tracing_config()

    model = ChatOpenAI(
        model=model_name(),
        base_url=os.getenv("OPENAI_BASE_URL") or DEFAULT_BASE_URL,
        api_key=api_key,
        stream_usage=True,  # off by default with OpenRouter; LangSmith needs it to work out costs
    )

    tools = [list_games, search_rulebook, *variant_tools.TOOLS, *clarifications.TOOLS]
    middleware = [GameList(), variant_tools.ActiveVariant(), clarifications.Clarifying()]
    if where_to_buy.available():
        tools.append(where_to_buy.buying_tool())
        middleware.append(where_to_buy.BuyingLinks())
    # A variant's rules are looked up for each question: one from earlier may no longer be in use.
    middleware += context_limits.middleware(model, always_leave_out=frozenset({"recall_game_facts"}))

    return create_agent(
        model,
        tools=tools,
        system_prompt=SYSTEM_PROMPT.format(
            variants=variant_tools.PROMPT, clarifications=clarifications.PROMPT, where_to_buy=where_to_buy.prompt()
        ),
        middleware=middleware,
        checkpointer=chat_history.checkpointer(),  # the agent's memory of each saved chat
        store=game_facts.store(),  # variants; tools read it as runtime.store
        context_schema=ChatContext,
    )
