"""Settings shared by the chat agent, ingestion and embeddings: the model endpoint and tracing."""

import logging
import os

from langsmith.address import EnvAddressError, address_from_env

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openai/gpt-6-luna"

logger = logging.getLogger(__name__)


class ConfigError(RuntimeError):
    """Raised when a required environment variable is missing."""


def model_name() -> str:
    return os.getenv("OPENAI_MODEL") or DEFAULT_MODEL


def check_tracing_config() -> None:
    """LangChain traces to LangSmith on its own when LANGSMITH_* vars are set.

    Traces go to the agent environment named by LANGSMITH_AGENT_ID and
    LANGSMITH_AGENT_ENVIRONMENT. Tracing problems should not stop the app, so only warn.
    """
    if os.getenv("LANGSMITH_TRACING", "").lower() != "true":
        return
    if not os.getenv("LANGSMITH_API_KEY"):
        logger.warning(
            "LANGSMITH_TRACING is true but LANGSMITH_API_KEY is not set; traces will not be uploaded."
        )
    try:
        address = address_from_env()
    except EnvAddressError as e:
        logger.warning("Invalid LangSmith agent environment config, traces will not be sent: %s", e)
        return
    if address is None:
        logger.warning(
            "LANGSMITH_AGENT_ID and LANGSMITH_AGENT_ENVIRONMENT are not set; traces go to the default project."
        )
    elif os.getenv("LANGSMITH_PROJECT"):
        logger.warning(
            "LANGSMITH_PROJECT is set alongside LANGSMITH_AGENT_*; LangSmith will not trace. Unset LANGSMITH_PROJECT."
        )
