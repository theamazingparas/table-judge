"""Who is asking, passed to the chat agent's tools on every run.

web/chainlit_app.py fills this from the signed session and LangChain injects it into tools as
`runtime.context`. It never appears in a tool's schema, so the model (and anyone trying to
talk it round) can't choose the user. Don't take a user id as a tool argument instead.
"""

from dataclasses import dataclass

from langchain.tools import ToolRuntime


@dataclass(frozen=True)
class ChatContext:
    user_id: int | None = None  # None = signed out or a guest: can't create or change variants


def current_user_id(runtime: ToolRuntime[ChatContext]) -> int | None:
    return runtime.context.user_id if runtime.context is not None else None
