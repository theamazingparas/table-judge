"""Sign-in and sign-up pages (NiceGUI). Sessions are set via /auth/complete in main.py."""

import logging
from urllib.parse import quote

from fastapi import Request
from nicegui import ui

from table_judge.core import auth

logger = logging.getLogger(__name__)


def _next(request: Request, default: str = "/chat") -> str:
    return auth.safe_next(request.query_params.get("next"), default)


def _card():
    return ui.card().classes("w-full max-w-sm mx-auto mt-2 sm:mt-12 p-6 gap-3")


def _error_label():
    label = ui.label("").classes("text-red-600 text-sm")
    label.set_visibility(False)
    return label


def _show_error(label, message: str) -> None:
    label.set_text(message)
    label.set_visibility(True)


@ui.page("/signin")
async def signin_page(request: Request) -> None:
    next_path = _next(request)
    user = await auth.current_user(auth.session_token(request.cookies))

    with _card():
        ui.label("Sign in").classes("text-2xl font-bold")
        if user and not user.is_guest:
            ui.label(f"You're signed in as {user.name} (@{user.username}).")
            with ui.row().classes("gap-2"):
                ui.button("Continue", on_click=lambda: ui.navigate.to(next_path))
                ui.button(
                    "Sign out", on_click=lambda: ui.navigate.to(f"/signout?next={quote(next_path, safe='/')}")
                ).props("flat")
            return

        username = ui.input("Username").props("autocomplete=username").classes("w-full")
        password = (
            ui.input("Password", password=True, password_toggle_button=True)
            .props("autocomplete=current-password")
            .classes("w-full")
        )
        error = _error_label()

        async def submit() -> None:
            try:
                signed_in = await auth.authenticate(username.value or "", password.value or "")
            except auth.AuthError as e:
                _show_error(error, str(e))
                return
            except Exception:
                logger.exception("Sign-in failed")
                _show_error(error, "Something went wrong. Please try again.")
                return
            ui.navigate.to(auth.complete_url(signed_in.id, next_path))

        password.on("keydown.enter", submit)
        ui.button("Sign in", on_click=submit).classes("w-full")
        with ui.row().classes("gap-1 text-sm"):
            ui.label("No account?")
            ui.link("Sign up", f"/signup?next={quote(next_path, safe='/')}")
        if user:  # already a guest
            return

        async def continue_as_guest() -> None:
            try:
                guest = await auth.create_guest()
            except Exception:
                logger.exception("Guest sign-in failed")
                _show_error(error, "Something went wrong. Please try again.")
                return
            ui.navigate.to(auth.complete_url(guest.id, next_path))

        ui.separator()
        ui.button("Continue as guest", on_click=continue_as_guest).props("outline").classes("w-full")
        ui.label("Guest chats can't be opened again after you sign out, or after 14 days.").classes(
            "text-xs text-gray-500"
        )


@ui.page("/signup")
async def signup_page(request: Request) -> None:
    next_path = _next(request)
    publisher_default = request.query_params.get("publisher") == "1"
    user = await auth.current_user(auth.session_token(request.cookies))

    with _card():
        ui.label("Create an account").classes("text-2xl font-bold")
        if user and not user.is_guest:
            ui.label(f"You're already signed in as {user.name} (@{user.username}).")
            ui.button("Continue", on_click=lambda: ui.navigate.to(next_path))
            return

        name = ui.input("Name").props("autocomplete=name").classes("w-full")
        ui.label("Other players see this name on variants you create.").classes("text-xs text-gray-500 -mt-2")
        username = (
            ui.input("Username", placeholder="lowercase letters, digits, _ or -")
            .props("autocomplete=username")
            .classes("w-full")
        )
        password = (
            ui.input("Password", password=True, password_toggle_button=True)
            .props("autocomplete=new-password")
            .classes("w-full")
        )
        confirm = ui.input("Confirm password", password=True).props("autocomplete=new-password").classes("w-full")
        is_publisher = ui.checkbox("I'm a publisher", value=publisher_default)
        company = ui.input("Company name").props("autocomplete=organization").classes("w-full")
        company.bind_visibility_from(is_publisher, "value")
        error = _error_label()

        async def submit() -> None:
            if (password.value or "") != (confirm.value or ""):
                _show_error(error, "Passwords don't match.")
                return
            try:
                created = await auth.create_user(
                    name.value or "",
                    username.value or "",
                    password.value or "",
                    company.value,
                    is_publisher=bool(is_publisher.value),
                )
            except auth.AuthError as e:
                _show_error(error, str(e))
                return
            except Exception:
                logger.exception("Sign-up failed")
                _show_error(error, "Something went wrong. Please try again.")
                return
            ui.navigate.to(auth.complete_url(created.id, next_path))

        ui.button("Sign up", on_click=submit).classes("w-full")
        with ui.row().classes("gap-1 text-sm"):
            ui.label("Already have an account?")
            ui.link("Sign in", f"/signin?next={quote(next_path, safe='/')}")
