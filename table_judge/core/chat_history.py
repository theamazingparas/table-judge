"""Saved chats: what the player sees and what the agent remembers.

- Chainlit's own ChainlitDataLayer saves the messages, tool steps and page images shown on
  screen ("Thread", "Step", "Element"), and gives the chat its history sidebar.
- LangGraph's AsyncPostgresSaver saves the agent's memory of the same chat, so a reopened
  chat can be continued.

Both use the chat's Chainlit thread id. scripts/setup_db.py creates the tables.
"""

import re
from urllib.parse import urlsplit

import asyncpg
from chainlit.data.chainlit_data_layer import ChainlitDataLayer
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from table_judge.core import db

MAX_CONNECTIONS = 3

_checkpointer: AsyncPostgresSaver | None = None
_data_layer: "DataLayer | None" = None


class DataLayer(ChainlitDataLayer):
    async def connect(self) -> None:
        # Chainlit's default opens 10 connections at once; Supabase's pooler allows few.
        # No statement cache, so the transaction pooler (port 6543) works too.
        if not self.pool:
            self.pool = await asyncpg.create_pool(
                self.database_url, min_size=1, max_size=MAX_CONNECTIONS, statement_cache_size=0
            )

    async def update_thread(self, thread_id, name=None, user_id=None, metadata=None, tags=None):
        # When a player disconnects, Chainlit saves the session's metadata. If the chat was
        # deleted meanwhile, that would bring it back as an empty one with no owner.
        if metadata is not None and name is None and user_id is None:
            if not await self.execute_query('SELECT 1 FROM "Thread" WHERE id = $1', {"id": thread_id}):
                return
        await super().update_thread(thread_id, name, user_id, metadata, tags)

    async def delete_thread(self, thread_id: str) -> None:
        # The memory first: if this fails, the chat stays listed and can be deleted again.
        await checkpointer().adelete_thread(thread_id)
        await super().delete_thread(thread_id)


async def open_history() -> None:
    """Call after db.open_pool()."""
    global _checkpointer
    _checkpointer = AsyncPostgresSaver(db.pool())
    await data_layer().connect()


async def close_history() -> None:
    if _data_layer is not None:
        await _data_layer.close()


def checkpointer() -> AsyncPostgresSaver:
    if _checkpointer is None:
        raise RuntimeError("Chat history is not open.")
    return _checkpointer


def data_layer() -> DataLayer:
    global _data_layer
    if _data_layer is None:
        _data_layer = DataLayer(database_url=db.database_url())
    return _data_layer


THREAD_PAGE = re.compile(r"/chat/thread/([0-9a-fA-F-]{36})/?")


def fix_reopening_on_page_load() -> None:
    """Make refreshing a saved chat's page, or opening it by address, reliable.

    Chainlit 2.12's page sometimes connects before it has set which chat to reopen. The server
    then starts a new chat and the page stays blank. The request's Referer is that page's
    address, so take the chat's id from there. Chainlit still checks who owns the chat.
    Call after mount_chainlit(). Re-check on Chainlit upgrades.
    """
    from chainlit.socket import connect, sio

    async def connect_to_page_thread(sid, environ, auth):
        if isinstance(auth, dict) and not auth.get("threadId"):
            page = THREAD_PAGE.fullmatch(urlsplit(environ.get("HTTP_REFERER") or "").path)
            if page:
                auth = {**auth, "threadId": page.group(1)}
        return await connect(sid, environ, auth)

    sio.on("connect", connect_to_page_thread)
