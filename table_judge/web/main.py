"""Single server for TableJudge.

- /                      redirects to the chat
- /auth/complete, /signout  session routes (FastAPI)
- /clarify/{id}          opens a publisher's chat for a player's question (clarifications.py)
- /rulebooks/{id}/pages/{n}  rulebook page images shown in answers
- /healthz               health check for Docker
- /chat                  Chainlit chat for players (chainlit_app.py)
- /publishers, /publishers/questions, /signin, /signup  NiceGUI pages (publishers.py, auth_pages.py)

Run with: uv run uvicorn table_judge.web.main:app --reload
"""

import logging
import os
from contextlib import asynccontextmanager
from urllib.parse import quote

from dotenv import load_dotenv

# Load .env before anything reads environment variables (OpenAI, LangSmith, database, auth).
load_dotenv()
# Chainlit then requires a login but leaves the sign-in page to us (auth.py, auth_pages.py).
# Set here, not in .env: without it the chat would be open and nothing would be saved.
os.environ["CHAINLIT_CUSTOM_AUTH"] = "true"

from table_judge.core import monitoring  # noqa: E402

monitoring.set_log_level()
monitoring.start()  # Sentry, before the app is created

from chainlit.utils import mount_chainlit  # noqa: E402
from fastapi import FastAPI, HTTPException, Request, Response  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402
from nicegui import ui  # noqa: E402
from nicegui.nicegui import _lifespan as nicegui_lifespan  # noqa: E402

from table_judge.agent.tools import (
    clarifications,  # noqa: E402
    where_to_buy,  # noqa: E402
)
from table_judge.core import (
    auth,  # noqa: E402
    chat_history,  # noqa: E402
    db,  # noqa: E402
)
from table_judge.core.storage import StorageError  # noqa: E402
from table_judge.knowledge import store as game_facts  # noqa: E402
from table_judge.web import (
    auth_pages,  # noqa: E402,F401  (registers /signin and /signup)
    citations,  # noqa: E402
    publishers,  # noqa: E402,F401  (registers /publishers)
)

logger = logging.getLogger(__name__)

auth.check_config()  # refuse to start without its secrets

app = FastAPI(title="TableJudge")


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)  # HEAD: uptime monitors
async def root() -> RedirectResponse:
    return RedirectResponse(url="/chat/")


# Chainlit is mounted at /chat, which only matches /chat/...; without this route a bare
# /chat would fall through to NiceGUI (mounted at /) and 404. Links use /chat throughout.
@app.get("/chat", include_in_schema=False)
async def chat_redirect() -> RedirectResponse:
    return RedirectResponse(url="/chat/")


@app.get("/auth/complete", include_in_schema=False)
async def auth_complete(request: Request, token: str = "", next: str = "/chat") -> RedirectResponse:
    """Exchange a one-time sign-in token (from the NiceGUI pages) for the session cookie."""
    user_id = auth.redeem_handoff_token(token)
    user = await auth.get_user(user_id) if user_id is not None else None
    if user is None:
        return RedirectResponse(url=f"/signin?next={quote(auth.safe_next(next), safe='/')}", status_code=303)
    response = RedirectResponse(url=auth.safe_next(next), status_code=303)
    auth.start_session(request, response, user)
    return response


@app.get("/clarify/{clarification_id}", include_in_schema=False)
async def clarify(request: Request, clarification_id: int) -> RedirectResponse:
    """The Clarify link on /publishers/questions: the question's chat, or a new chat that chainlit_app.py
    attaches to it, using a short-lived cookie."""
    user = await auth.current_user(auth.session_token(request.cookies))
    if user is None:
        return RedirectResponse(url=f"/signin?next=/clarify/{clarification_id}", status_code=303)
    found = await clarifications.find(user.id, clarification_id)
    if found is None:
        raise HTTPException(status_code=404, detail="No such question for your games.")
    if found["publisher_thread"]:
        return RedirectResponse(url=f"/chat/thread/{found['publisher_thread']}", status_code=303)
    response = RedirectResponse(url="/chat/", status_code=303)
    response.set_cookie(
        clarifications.COOKIE,
        clarifications.make_token(clarification_id, user.id),
        max_age=clarifications.COOKIE_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )
    return response


@app.get("/signout", include_in_schema=False)
async def signout(request: Request, next: str = "/chat") -> RedirectResponse:
    response = RedirectResponse(url=auth.safe_next(next), status_code=303)
    auth.end_session(request, response)
    return response


@app.middleware("http")
async def chat_needs_sign_in(request: Request, call_next) -> Response:
    """Send signed-out visitors who open a chat page to our sign-in page, then back.

    Only for convenience: Chainlit itself refuses their data requests and chat connection."""
    path = request.url.path
    is_page = request.method == "GET" and "text/html" in request.headers.get("accept", "")
    if is_page and path.startswith("/chat/") and not path.startswith("/chat/public/"):
        if await auth.current_user(auth.session_token(request.cookies)) is None:
            back_to = "/chat" if path == "/chat/login" else path
            return RedirectResponse(url=f"/signin?next={quote(back_to, safe='/')}", status_code=303)
    return await call_next(request)


@app.get("/rulebooks/{rulebook_id}/pages/{page_number}", include_in_schema=False)
async def rulebook_page(request: Request, rulebook_id: int, page_number: int) -> Response:
    """A rulebook page image. Every signed-in user can read every game's rulebook."""
    if await auth.current_user(auth.session_token(request.cookies)) is None:
        raise HTTPException(status_code=401, detail="Sign in to see rulebook pages.")
    try:
        image = await citations.load_page_image(rulebook_id, page_number)
    except StorageError:
        logger.exception("Could not load page %s of rulebook %s", page_number, rulebook_id)
        raise HTTPException(status_code=502, detail="The page image can't be loaded right now.") from None
    if image is None:
        raise HTTPException(status_code=404, detail="No such page.")
    data, mime_type = image
    return Response(data, media_type=mime_type, headers={"Cache-Control": "private, max-age=86400"})


@app.api_route("/healthz", methods=["GET", "HEAD"], include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


# Chainlit first: NiceGUI is mounted at "/" and would otherwise catch /chat.
mount_chainlit(app=app, target="table_judge/web/chainlit_app.py", path="/chat")
chat_history.fix_reopening_on_page_load()

_app_lifespan = app.router.lifespan_context
ui.run_with(app, mount_path="/", title="TableJudge")


# Work around a startup crash between NiceGUI and Chainlit. NiceGUI's run_with lifespan
# scans gc.get_objects() with isinstance() to find the uvicorn server, which evaluates
# Chainlit's lazy `context` proxy outside a session and raises ChainlitContextException.
# It only fails when the proxy comes up before the server in the scan, so it's intermittent.
# The server it looks for is only used by ui.run(), not run_with(), so skip the scan and run
# NiceGUI's own lifespan directly. _lifespan is private: re-check this on NiceGUI upgrades.
# The database connections are opened and closed here too.
@asynccontextmanager
async def _lifespan(app: FastAPI):
    await db.open_pool()
    try:
        game_facts.open_store()
        await chat_history.open_history()
        await db.check_schema()
        where_to_buy.log_status()
        async with nicegui_lifespan(app), _app_lifespan(app) as state:
            yield state
    finally:
        await chat_history.close_history()
        await db.close_pool()


app.router.lifespan_context = _lifespan
