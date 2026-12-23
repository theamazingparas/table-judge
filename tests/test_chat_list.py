"""Each player's chat list (Chainlit's sidebar) shows only their own chats, and nobody can open
someone else's. Calls Chainlit's own routes, the ones the sidebar uses, as each player."""

import json
import uuid

import pytest
from chainlit import server
from chainlit.types import GetThreadsRequest, Pagination, ThreadFilter
from chainlit.user import User
from conftest import sql
from fastapi import HTTPException

from table_judge.core import auth
from table_judge.web import chainlit_app as app  # noqa: F401  (registers the data layer)


async def chats_of(user: auth.User) -> list[str]:
    page = GetThreadsRequest(pagination=Pagination(first=50), filter=ThreadFilter())
    response = await server.get_user_threads(None, page, User(identifier=user.username))
    return [thread["id"] for thread in json.loads(response.body)["data"]]


async def test_players_only_see_and_open_their_own_chats(database):
    a = await auth.create_user("A", f"a{uuid.uuid4().hex[:8]}", "s3cretpass")
    b = await auth.create_user("B", f"b{uuid.uuid4().hex[:8]}", "s3cretpass")
    guest, other_guest = await auth.create_guest(), await auth.create_guest()
    chats = {}
    for user in (a, guest):
        chats[user.id] = str(uuid.uuid4())
        await sql(
            'insert into "Thread" (id, name, "userId") select %s, %s, id from "User" where account_id = %s',
            chats[user.id],
            "castling question",
            user.id,
        )
    for owner, others in ((a, (b, guest, other_guest)), (guest, (a, b, other_guest))):
        thread = chats[owner.id]
        assert await chats_of(owner) == [thread]
        assert (await server.get_thread(None, thread, User(identifier=owner.username))).status_code == 200
        for other in others:
            assert thread not in await chats_of(other)
            with pytest.raises(HTTPException) as refused:
                await server.get_thread(None, thread, User(identifier=other.username))
            assert refused.value.status_code == 401
