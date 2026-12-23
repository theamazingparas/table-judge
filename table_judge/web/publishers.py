"""Publisher pages (NiceGUI). Publishing requires a signed-in publisher account."""

import logging
import time

from fastapi import Request
from nicegui import events, ui

from table_judge.agent.tools import clarifications
from table_judge.core import auth, db
from table_judge.core.config import ConfigError
from table_judge.core.db import DatabaseConfigError
from table_judge.core.storage import StorageError
from table_judge.ingestion.pipeline import (
    STEP_LABELS,
    STEPS,
    IngestionError,
    Progress,
    delete_rulebook,
    ingest_pdf,
)
from table_judge.ingestion.vision import vision_model_name

logger = logging.getLogger(__name__)

MAX_PDF_BYTES = 50 * 1024 * 1024
PAGE = "/publishers"
QUESTIONS = "/publishers/questions"


@ui.page(PAGE)
async def publishers_home(request: Request) -> None:
    session_token = auth.session_token(request.cookies)
    user = await auth.current_user(session_token)

    with ui.column().classes("w-full max-w-2xl mx-auto p-1 sm:p-6 gap-4"):
        with ui.row().classes("w-full items-center justify-between"):
            ui.link("← Back to chat", "/chat").classes("text-sm")
            if user and not user.is_guest:
                with ui.row().classes("items-center gap-2 text-sm text-gray-600"):
                    company = f" ({user.company_name})" if user.company_name else ""
                    ui.label(f"Signed in as {user.name}{company}")
                    ui.link("Sign out", f"/signout?next={PAGE}")
        with ui.row().classes("w-full items-center justify-between"):
            ui.label("Publishers").classes("text-3xl font-bold")
            if user and user.is_publisher and (n := await clarifications.waiting(user.id, user.is_superuser)):
                ui.button(
                    f"{n} player question{'s' if n != 1 else ''}",
                    icon="notifications",
                    on_click=lambda: ui.navigate.to(QUESTIONS),
                ).props("outline color=warning")

        if user is None or user.is_guest:
            _signed_out_view()
        elif not user.is_publisher:
            _player_view(user)
        else:
            await _publisher_view(user, session_token)


def _signed_out_view() -> None:
    ui.label(
        "Sign in or create a publisher account to publish rulebooks on TableJudge."
    ).classes("text-gray-600")
    with ui.row().classes("gap-2"):
        ui.button("Sign in", on_click=lambda: ui.navigate.to(f"/signin?next={PAGE}"))
        ui.button(
            "Sign up as a publisher", on_click=lambda: ui.navigate.to(f"/signup?next={PAGE}&publisher=1")
        ).props("outline")


def _player_view(user: auth.User) -> None:
    ui.label(
        "Publishing needs a publisher account. Add your company name to turn this account into one."
    ).classes("text-gray-600")
    company = ui.input("Company name").classes("w-full max-w-sm")
    error = ui.label("").classes("text-red-600 text-sm")

    async def become_publisher() -> None:
        try:
            await auth.set_company(user.id, company.value or "")
        except auth.AuthError as e:
            error.set_text(str(e))
            return
        ui.navigate.reload()

    ui.button("Become a publisher", on_click=become_publisher)


async def authorized_publisher(session_token: str | None) -> auth.User | None:
    """Server-side check before any upload: a signed-in publisher, or None."""
    user = await auth.current_user(session_token)
    return user if user is not None and user.is_publisher else None


async def _publisher_games(user: auth.User) -> list[str]:
    async with db.pool().connection() as conn:
        rows = await (
            await conn.execute("select name from public.games where publisher_id = %s order by name", (user.id,))
        ).fetchall()
    return [r["name"] for r in rows]


RULEBOOK_COLUMNS = [
    {"name": "game", "label": "Game", "field": "game", "sortable": True, "align": "left"},
    {"name": "publisher", "label": "Publisher", "field": "publisher", "sortable": True, "align": "left"},
    {"name": "file", "label": "File", "field": "file", "align": "left"},
    {"name": "pages", "label": "Pages", "field": "pages"},
    {"name": "sections", "label": "Sections", "field": "sections"},
    {"name": "status", "label": "Status", "field": "status", "sortable": True},
    {"name": "uploaded", "label": "Uploaded", "field": "uploaded", "sortable": True},
    {"name": "delete", "label": "", "field": "id"},
]


async def rulebooks(user: auth.User) -> list[dict]:
    """The publisher's rulebooks, newest first; every publisher's for the superuser."""
    async with db.pool().connection() as conn:
        return await (
            await conn.execute(
                "select r.id, g.name as game, u.name || coalesce(' (' || u.company_name || ')', '') as publisher,"
                " r.original_filename as file, r.page_count as pages, r.chunk_count as sections, r.status,"
                " to_char(r.created_at, 'YYYY-MM-DD') as uploaded"
                ' from public.rulebooks r join public.games g on g.id = r.game_id'
                ' join public."User" u on u.account_id = g.publisher_id'
                " where g.publisher_id = %s or %s order by r.created_at desc",
                (user.id, user.is_superuser),
            )
        ).fetchall()


async def _rulebook_list(user: auth.User, session_token: str | None) -> ui.table:
    ui.label("All rulebooks" if user.is_superuser else "Your rulebooks").classes("text-xl font-bold mt-4")
    columns = [c for c in RULEBOOK_COLUMNS if c["name"] != "publisher" or user.is_superuser]
    table = ui.table(columns=columns, rows=await rulebooks(user), row_key="id").props("flat bordered")
    table.classes("w-full").props('no-data-label="No rulebooks yet."')
    table.add_slot(
        "body-cell-delete",
        '<q-td :props="props"><q-btn flat round dense icon="delete" color="negative"'
        " @click=\"() => $parent.$emit('delete', props.row)\" /></q-td>",
    )

    async def delete(row: dict) -> None:
        with ui.dialog() as dialog, ui.card():
            ui.label(f"Delete the {row['game']} rulebook ({row['file']})?").classes("font-bold")
            ui.label(
                "Players won't get answers from it any more. If it's the game's last rulebook, "
                "the game and players' variants for it are deleted too. This can't be undone."
            ).classes("text-sm text-gray-600")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("flat")
                ui.button("Delete", color="negative", on_click=lambda: dialog.submit(True))
        if not await dialog:
            return
        current = await authorized_publisher(session_token)  # the session may have ended since page load
        if current is None:
            ui.notify("Your session has ended. Reload the page and sign in again.", type="negative")
            return
        try:
            game = await delete_rulebook(row["id"], current)
        except IngestionError as err:
            ui.notify(str(err), type="negative")
        except Exception:
            logger.exception("Could not delete rulebook %s", row["id"])
            ui.notify("Could not delete it right now. Try again shortly.", type="negative")
        else:
            ui.notify(f"Deleted the {game} rulebook.", type="positive")
        table.update_rows(await rulebooks(current))

    table.on("delete", lambda e: delete(e.args))
    return table


async def _publisher_view(user: auth.User, session_token: str | None) -> None:
    ui.label(
        "Upload a rulebook PDF. TableJudge stores it, converts it to structured Markdown "
        "(including what the diagrams and examples show), splits it into sections and "
        "indexes them so players can get answers cited from your rulebook."
    ).classes("text-gray-600")

    game = (
        ui.input("Game name", autocomplete=await _publisher_games(user))
        .props("clearable")
        .classes("w-full max-w-md")
    )
    ui.label("Type the game's name first, then choose the PDF.").classes("text-xs text-gray-500 -mt-3")

    steps: dict[str, dict] = {}

    def build_progress_panel():
        progress_panel.clear()
        steps.clear()
        with progress_panel:
            for key in STEPS:
                with ui.row().classes("items-center gap-3 w-full"):
                    icon_box = ui.row().classes("w-6 justify-center")
                    with icon_box:
                        ui.icon("radio_button_unchecked", color="grey-5")
                    with ui.column().classes("gap-0 grow"):
                        ui.label(STEP_LABELS[key]).classes("font-medium")
                        detail = ui.label("").classes("text-sm text-gray-500")
                        bar = ui.linear_progress(value=0, show_value=False).classes("w-full")
                        bar.set_visibility(False)
                steps[key] = {"icon": icon_box, "detail": detail, "bar": bar}

    def set_step(p: Progress) -> None:
        s = steps[p.step]
        s["icon"].clear()
        with s["icon"]:
            if p.state == "running":
                ui.spinner(size="sm")
            elif p.state == "done":
                ui.icon("check_circle", color="positive")
            else:
                ui.icon("error", color="negative")
        s["detail"].set_text(p.detail)
        s["detail"].classes(replace="text-sm " + ("text-red-600" if p.state == "failed" else "text-gray-500"))
        if p.fraction is not None:
            s["bar"].set_visibility(True)
            s["bar"].set_value(p.fraction)

    async def handle_upload(e: events.UploadEventArguments) -> None:
        name = e.file.name
        game_name = (game.value or "").strip()
        uploader.disable()
        game.disable()
        result.clear()
        timer = None
        try:
            if not game_name:
                ui.notify("Enter the game's name before uploading.", type="warning")
                return
            # Re-check on the server: the session may have ended or changed since page load.
            current = await authorized_publisher(session_token)
            if current is None:
                with result:
                    _error_row("Your session has ended. Reload the page and sign in again.")
                return
            build_progress_panel()
            started = {"convert": None}

            def on_progress(p: Progress) -> None:
                set_step(p)
                if p.step == "convert" and p.state == "running":
                    started["convert"] = time.monotonic()
                elif p.step == "convert":
                    started["convert"] = None

            def tick() -> None:  # elapsed time while the (slow) conversion runs
                if started["convert"] is not None:
                    steps["convert"]["detail"].set_text(
                        f"Using {vision_model_name()} · {time.monotonic() - started['convert']:.0f}s elapsed"
                        " · usually a few minutes"
                    )

            async def review(markdown: str) -> str:  # the publisher checks the model's Markdown first
                started["convert"] = None
                steps["convert"]["detail"].set_text("Waiting for you to check the Markdown")
                # The upload handler runs as a background task with no current slot, so name the page's container.
                with progress_panel, ui.dialog().props("persistent maximized") as dialog, ui.card().classes("w-full"):
                    ui.label("Check the Markdown").classes("text-lg font-bold")
                    ui.label(
                        "Fix anything the conversion got wrong. Keep the <!-- page: N --> lines: "
                        "they link each section to its page."
                    ).classes("text-sm text-gray-600")
                    editor = ui.codemirror(markdown, language="Markdown", line_wrapping=True).classes("w-full").style("height: 70vh")
                    ui.button("Continue", on_click=lambda: dialog.submit(editor.value)).classes("self-end")
                return await dialog or markdown

            with progress_panel:
                timer = ui.timer(1.0, tick)
            data = await e.file.read()
            outcome = await ingest_pdf(data, name, game_name, current, on_progress=on_progress, review=review)
        except (IngestionError, ConfigError, StorageError, DatabaseConfigError) as err:
            if not steps:
                with result:
                    _error_row(str(err))
        except Exception as err:
            logger.exception("Ingestion failed for %s", name)
            if not steps:
                with result:
                    _error_row(f"Ingestion failed: {err}")
        else:
            with result:
                with ui.row().classes("items-center gap-2"):
                    ui.icon("check_circle", color="positive")
                    ui.label(
                        f"{outcome.game_name}: {outcome.chunk_count} sections indexed (rulebook #{outcome.rulebook_id})"
                    )
            game.set_autocomplete(await _publisher_games(current))
        finally:
            if current := await authorized_publisher(session_token):
                listed.update_rows(await rulebooks(current))
            if timer is not None:
                timer.cancel()
            uploader.reset()
            uploader.enable()
            game.enable()

    uploader = (
        ui.upload(
            label="Rulebook PDF",
            auto_upload=True,
            max_file_size=MAX_PDF_BYTES,
            on_upload=handle_upload,
            on_rejected=lambda: ui.notify("Only PDF files up to 50 MB are accepted.", type="warning"),
        )
        .props("accept=.pdf")
        .classes("w-full")
    )
    uploader.bind_enabled_from(game, "value", backward=lambda v: bool((v or "").strip()))
    progress_panel = ui.column().classes("w-full gap-3")
    result = ui.column().classes("w-full gap-2")
    listed = await _rulebook_list(user, session_token)


def _error_row(message: str) -> None:
    with ui.row().classes("items-center gap-2"):
        ui.icon("error", color="negative")
        ui.label(message).classes("text-red-600")


QUESTION_COLUMNS = [
    {"name": "game", "label": "Game", "field": "game", "sortable": True, "align": "left"},
    {"name": "publisher", "label": "Publisher", "field": "publisher", "sortable": True, "align": "left"},
    {"name": "question", "label": "Question", "field": "question", "align": "left", "classes": "whitespace-normal"},
    {"name": "asked_by", "label": "Asked by", "field": "asked_by", "align": "left"},
    {"name": "asked_on", "label": "Asked on", "field": "asked_on", "sortable": True},
    {"name": "status", "label": "Status", "field": "status", "sortable": True},
    {"name": "clarify", "label": "", "field": "id"},
]


@ui.page(QUESTIONS)
async def questions_page(request: Request) -> None:
    """Questions players sent to the publisher's games. Clarify opens a chat to answer one."""
    user = await auth.current_user(auth.session_token(request.cookies))
    with ui.column().classes("w-full max-w-4xl mx-auto p-1 sm:p-6 gap-4"):
        ui.link("← Back to publishers", PAGE).classes("text-sm")
        ui.label("Player questions").classes("text-3xl font-bold")
        if user is None or not user.is_publisher:
            ui.label("Sign in with a publisher account to see the questions players sent you.").classes("text-gray-600")
            ui.button("Sign in", on_click=lambda: ui.navigate.to(f"/signin?next={QUESTIONS}"))
            return
        ui.label(
            "When a rulebook doesn't settle a rule, players can send you the question. Clarify opens a chat "
            "where you answer it; your answer is then given to every player who asks about that rule."
        ).classes("text-gray-600")
        columns = [c for c in QUESTION_COLUMNS if c["name"] != "publisher" or user.is_superuser]
        rows = await clarifications.questions(user.id, user.is_superuser)
        table = ui.table(columns=columns, rows=rows, row_key="id").props("flat bordered wrap-cells")
        table.classes("w-full").props('no-data-label="No questions yet."')
        table.add_slot(
            "body-cell-clarify",
            '<q-td :props="props"><q-btn :label="props.row.publisher_thread ? \'Open chat\' : \'Clarify\'"'
            ' :outline="props.row.status === \'answered\'" color="primary" dense no-caps'
            ' :href="\'/clarify/\' + props.row.id" /></q-td>',
        )
