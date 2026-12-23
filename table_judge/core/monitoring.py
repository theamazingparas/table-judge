"""The log level, and error reports and response times in Sentry (off unless SENTRY_DSN is set).

Every logged error, unhandled server error, request and chat answer is sent. Sentry collects a lot by default
(request bodies, AI prompts, local variables), so all of that is turned off here: a report says
what failed or how long it took and where in the code, never what a player wrote.
"""

import functools
import logging
import os
import re
from pathlib import Path

import sentry_sdk
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.starlette import StarletteIntegration

OFF = {"mode": "off"}
MAX_ERROR_CHARS = 200
# Not timed: health checks, page files, and connections that stay open while a page is.
NOT_TIMED = [
    {"attributes": {"sentry.op": "websocket.server"}},
    {"attributes": {"url.path": re.compile(r"/healthz|/chat/(assets|public)/.*|/_nicegui/.*|.*/socket\.io/.*")}},
]


def set_log_level() -> None:
    """LOG_LEVEL applies to our own messages and the server's request lines. Libraries only show
    warnings and errors: below that they log web addresses, and at DEBUG what players write."""
    level = (os.getenv("LOG_LEVEL") or "INFO").upper()
    handler = logging.StreamHandler()
    ours = Path(__file__).resolve().parents[1]  # the table_judge package
    handler.addFilter(lambda r: r.levelno >= logging.WARNING or Path(r.pathname).resolve().is_relative_to(ours))
    logging.basicConfig(level=level, format="%(levelname)s:     %(name)s: %(message)s", handlers=[handler])
    logging.getLogger("uvicorn.access").setLevel(level)


def timed(name: str):
    """Time each call as its own entry in Sentry. Chat questions share one long connection, so
    they don't show up as requests."""

    def decorate(function):
        @functools.wraps(function)
        async def run(*args, **kwargs):
            with sentry_sdk.isolation_scope():
                sentry_sdk.traces.new_trace()
                with sentry_sdk.traces.start_span(name, {"sentry.op": "chat"}, parent_span=None):
                    return await function(*args, **kwargs)

        return run

    return decorate


def _scrub(event: dict, _hint: dict) -> dict:
    # Database and validation errors put the offending values after the first line.
    for error in (event.get("exception") or {}).get("values") or []:
        lines = str(error.get("value") or "").splitlines()
        error["value"] = lines[0][:MAX_ERROR_CHARS] if lines else ""
    if log := event.get("logentry"):  # keep "failed for game_id=%s", without the values
        event["logentry"] = {"message": log.get("message")}
    request = event.get("request") or {}
    for key in ("query_string", "data", "cookies", "headers"):  # /auth/complete has a sign-in token in its query
        request.pop(key, None)
    if "url" in request:
        request["url"] = request["url"].split("?")[0]
    event.pop("breadcrumbs", None)
    event.pop("user", None)
    return event


def start(**overrides) -> bool:
    """Call after load_dotenv() and before the app is created. Returns whether Sentry is on."""
    dsn = os.getenv("SENTRY_DSN")
    if not dsn and not overrides:
        return False
    options = {
        "dsn": dsn,
        "environment": os.getenv("LANGSMITH_AGENT_ENVIRONMENT") or "local",
        "before_send": _scrub,
        "traces_sample_rate": float(os.getenv("SENTRY_TRACES_SAMPLE_RATE") or 1),
        "ignore_spans": NOT_TIMED,
        # Only these: the others would hook into the AI, database and HTTP libraries.
        "auto_enabling_integrations": False,
        "integrations": [
            StarletteIntegration(),
            FastApiIntegration(),
            # Off by default, but logger.exception is how the app reports nearly every failure.
            LoggingIntegration(level=None, event_level=logging.ERROR, breadcrumb_level=None),
        ],
        "trace_propagation_targets": [],
        "data_collection": {
            "user_info": False,
            "cookies": OFF,
            "http_headers": {"request": OFF},
            "http_bodies": [],
            "url_query_params": OFF,
            "graphql": {"document": False, "variables": False},
            "gen_ai": {"inputs": False, "outputs": False},
            "mcp": {"inputs": False, "outputs": False},
            "database_query_data": False,
            "queues": False,
            "stack_frame_variables": False,
        },
    }
    sentry_sdk.init(**{**options, **overrides})
    return True
