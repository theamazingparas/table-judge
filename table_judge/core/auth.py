"""Accounts and sessions.

Accounts live in public."User" (see schema.sql): Chainlit's users table plus our own columns.
`User.id` here is its account_id, which our other tables reference. Passwords are hashed
with Argon2.

There is one session for the whole site: Chainlit's signed, HTTP-only login cookie. We issue it
after our own sign-in or sign-up, and both the NiceGUI pages and the chat read it.

NiceGUI handlers run over a WebSocket and can't set cookies, so sign-in hands off
through a short-lived, single-use token that /auth/complete (main.py) exchanges
for the cookie.
"""

import os
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import quote

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Request, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from table_judge.core import db

HANDOFF_MAX_AGE = 60

USERNAME_RE = re.compile(r"[a-z0-9_-]{3,32}")
MIN_PASSWORD_LENGTH = 8
# USERNAME_RE has no colon or @, so nobody can sign up with these names.
GUEST_PREFIX = "guest:"
SUPERUSER = "admin@tablejudge"
NO_PASSWORD = "!"  # not a hash, so no password matches it

_hasher = PasswordHasher()
_used_handoffs: dict[str, float] = {}  # nonce -> expiry, so a token works once


class AuthError(ValueError):
    """A user-facing sign-up or sign-in problem."""


class AuthConfigError(RuntimeError):
    """A secret that signs sessions or sign-in tokens is missing."""


@dataclass(frozen=True)
class User:
    id: int
    username: str
    name: str
    company_name: str | None

    @property
    def is_publisher(self) -> bool:
        return bool(self.company_name)

    @property
    def is_guest(self) -> bool:
        return self.username.startswith(GUEST_PREFIX)

    @property
    def is_superuser(self) -> bool:
        """Owns the built-in games, and can see and delete every publisher's rulebooks."""
        return self.username == SUPERUSER


def _row_to_user(row: dict) -> User:
    return User(id=row["id"], username=row["username"], name=row["name"], company_name=row["company_name"])


# --- accounts ---------------------------------------------------------------


def validate_signup(name: str, username: str, password: str, company_name: str | None, is_publisher: bool) -> None:
    if not name.strip():
        raise AuthError("Please enter your name.")
    if not USERNAME_RE.fullmatch(username):
        raise AuthError("Username must be 3–32 characters: lowercase letters, digits, _ or -.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    if is_publisher and not (company_name or "").strip():
        raise AuthError("Please enter your company name.")


async def create_user(
    name: str, username: str, password: str, company_name: str | None = None, *, is_publisher: bool = False
) -> User:
    username = username.strip().lower()
    company = ((company_name or "").strip() or None) if is_publisher else None
    validate_signup(name, username, password, company, is_publisher)
    return await _insert_user(username, name.strip(), _hasher.hash(password), company)


async def create_guest() -> User:
    """An account nobody can sign in to again."""
    return await _insert_user(GUEST_PREFIX + secrets.token_hex(16), "Guest", NO_PASSWORD, None)


async def ensure_superuser() -> User:
    """The publisher account that owns the built-in games. Its password always follows
    SUPERUSER_PASSWORD; while that is empty, nobody can sign in to it."""
    password = os.getenv("SUPERUSER_PASSWORD") or ""
    if password and len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(f"SUPERUSER_PASSWORD must be at least {MIN_PASSWORD_LENGTH} characters.")
    hashed = _hasher.hash(password) if password else NO_PASSWORD
    user = await _get_user("identifier", SUPERUSER)
    if user is None:
        return await _insert_user(SUPERUSER, "TableJudge", hashed, "TableJudge")
    async with db.pool().connection() as conn:
        await conn.execute('update public."User" set password_hash = %s where account_id = %s', (hashed, user.id))
    return user


async def _insert_user(username: str, name: str, password_hash: str, company: str | None) -> User:
    try:
        async with db.pool().connection() as conn:
            row = await (
                await conn.execute(
                    "insert into public.\"User\" (identifier, name, password_hash, company_name)"
                    " values (%s, %s, %s, %s) returning account_id as id, identifier as username, name, company_name",
                    (username, name, password_hash, company),
                )
            ).fetchone()
            # Self sign-up: the user created (and last updated) their own row.
            await conn.execute(
                "update public.\"User\" set created_by = account_id, updated_by = account_id where account_id = %s", (row["id"],)
            )
    except psycopg.errors.UniqueViolation:
        raise AuthError("That username is taken.") from None
    return _row_to_user(row)


async def authenticate(username: str, password: str) -> User:
    username = username.strip().lower()
    async with db.pool().connection() as conn:
        row = await (
            await conn.execute(
                "select account_id as id, identifier as username, name, company_name, password_hash from public.\"User\""
                " where identifier = %s",
                (username,),
            )
        ).fetchone()
    if row is None:
        _hasher.hash(password)  # similar timing whether or not the user exists
        raise AuthError("Wrong username or password.")
    try:
        _hasher.verify(row["password_hash"], password)
    except (VerificationError, InvalidHashError):
        raise AuthError("Wrong username or password.") from None
    if _hasher.check_needs_rehash(row["password_hash"]):
        async with db.pool().connection() as conn:
            await conn.execute(
                "update public.\"User\" set password_hash = %s where account_id = %s", (_hasher.hash(password), row["id"])
            )
    return _row_to_user(row)


async def _get_user(column: str, value) -> User | None:
    async with db.pool().connection() as conn:
        row = await (
            await conn.execute(
                "select account_id as id, identifier as username, name, company_name"
                f' from public."User" where {column} = %s',  # column: only the two callers' constants
                (value,),
            )
        ).fetchone()
    return _row_to_user(row) if row else None


async def get_user(user_id: int) -> User | None:
    return await _get_user("account_id", user_id)


async def set_company(user_id: int, company_name: str) -> User:
    company = company_name.strip()
    if not company:
        raise AuthError("Please enter your company name.")
    async with db.pool().connection() as conn:
        row = await (
            await conn.execute(
                "update public.\"User\" set company_name = %s, updated_by = account_id where account_id = %s"
                " returning account_id as id, identifier as username, name, company_name",
                (company, user_id),
            )
        ).fetchone()
    if row is None:
        raise AuthError("Account not found.")
    return _row_to_user(row)


# --- sessions ---------------------------------------------------------------


def _secret() -> str:
    secret = os.getenv("AUTH_SECRET_KEY")
    if not secret:
        raise AuthConfigError("AUTH_SECRET_KEY is not set. Generate one (see .env.example) and add it to .env.")
    return secret


def check_config() -> None:
    _secret()
    if not os.getenv("CHAINLIT_AUTH_SECRET"):
        raise AuthConfigError("CHAINLIT_AUTH_SECRET is not set. Generate one (see .env.example) and add it to .env.")


def _serializer(purpose: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(_secret(), salt=f"table-judge-{purpose}")


# Chainlit is imported inside these functions so that scripts using this module don't load it.


def session_token(cookies: dict[str, str]) -> str | None:
    """The session token in a request's cookies."""
    from chainlit.auth import get_token_from_cookies

    return get_token_from_cookies(cookies)


def start_session(request: Request, response: Response, user: User) -> None:
    from chainlit.auth import create_jwt
    from chainlit.auth.cookie import _auth_cookie_name
    from chainlit.config import config
    from chainlit.user import User as ChainlitUser

    end_session(request, response)  # drop any other user's cookies first
    # Set here rather than with Chainlit's set_auth_cookie, which leaves out Secure on HTTPS.
    response.set_cookie(
        _auth_cookie_name,
        create_jwt(ChainlitUser(identifier=user.username, display_name=user.name)),
        max_age=config.project.user_session_timeout,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )


def end_session(request: Request, response: Response) -> None:
    from chainlit.auth import clear_auth_cookie

    clear_auth_cookie(request, response)


async def current_user(token: str | None) -> User | None:
    """The account a session token belongs to, or None if it is missing, invalid or expired."""
    if not token:
        return None
    from chainlit.auth import decode_jwt

    try:
        username = decode_jwt(token).identifier
    except Exception:  # bad signature, expired, or not one of our tokens
        return None
    return await _get_user("identifier", username)


def make_handoff_token(user_id: int) -> str:
    return _serializer("handoff").dumps({"uid": user_id, "n": secrets.token_urlsafe(16)})


def redeem_handoff_token(token: str) -> int | None:
    """Return the user id for a valid, unexpired, unused token; None otherwise."""
    try:
        data = _serializer("handoff").loads(token, max_age=HANDOFF_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
    now = time.time()
    for nonce, expiry in list(_used_handoffs.items()):
        if expiry < now:
            del _used_handoffs[nonce]
    nonce = data.get("n")
    if not nonce or nonce in _used_handoffs:
        return None
    _used_handoffs[nonce] = now + HANDOFF_MAX_AGE
    return data.get("uid")


def safe_next(next_path: str | None, default: str = "/chat") -> str:
    """Only allow local paths, to avoid open redirects."""
    if next_path and next_path.startswith("/") and not next_path.startswith("//") and "\\" not in next_path:
        return next_path
    return default


def complete_url(user_id: int, next_path: str | None) -> str:
    return f"/auth/complete?token={make_handoff_token(user_id)}&next={quote(safe_next(next_path), safe='/')}"
