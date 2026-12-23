"""Rulebook ingestion pipeline.

    validate → upload PDF (Supabase Storage) → render every page to an image and upload
    them (pages/0001.webp, …) → convert to Markdown (vision agent) and upload the .md next
    to it → section-aware chunking (each chunk keeps its PDF pages) → embeddings → save
    chunks and vectors (pgvector)

Each step updates rulebooks.status and reports progress through `on_progress`. On any
error the rulebook is marked `failed` with the error message; the stored PDF is kept.
The whole run is one LangSmith trace under the ingestion agent.
"""

import asyncio
import base64
import dataclasses
import functools
import logging
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from langchain_core.messages import HumanMessage
from langsmith import Client, traceable, tracing_context
from psycopg.types.json import Jsonb

from table_judge.core import db, storage
from table_judge.core.auth import User
from table_judge.ingestion import page_images
from table_judge.ingestion.chunking import PAGE_MARKER, Chunk, chunk_markdown
from table_judge.ingestion.vision import (
    build_ingestion_agent,
    ingestion_address,
    vision_model_name,
)
from table_judge.knowledge import store as game_facts
from table_judge.knowledge.embeddings import (
    embed_texts,
    embedding_dimensions,
    embedding_model_name,
)

logger = logging.getLogger(__name__)

# Steps shown in the UI, in order.
STEPS = ["upload", "pages", "convert", "chunk", "embed", "save"]
STEP_LABELS = {
    "upload": "Upload PDF to storage",
    "pages": "Capture page images",
    "convert": "Convert to Markdown",
    "chunk": "Split into sections",
    "embed": "Create embeddings",
    "save": "Save to database",
}


class IngestionError(ValueError):
    """Raised for input problems or an unusable model response."""


@dataclass
class Progress:
    step: str  # one of STEPS
    state: str  # "running" | "done" | "failed"
    detail: str = ""
    fraction: float | None = None  # 0..1 for steps with measurable progress


ProgressCallback = Callable[[Progress], Awaitable[None] | None]


@dataclass
class IngestionResult:
    rulebook_id: int
    game_id: int
    game_name: str
    pdf_path: str
    markdown_path: str
    markdown: str
    chunk_count: int
    page_count: int = 0


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", Path(name).stem.lower()).strip("-")
    return slug or "rulebook"


def _strip_fence(text: str) -> str:
    match = re.fullmatch(r"\s*```(?:markdown|md)?\s*\n(.*)\n```\s*", text, flags=re.DOTALL)
    return match.group(1) if match else text.strip()


def _uuid_or_none(value: str | None) -> str | None:
    try:
        return str(uuid.UUID(value)) if value else None
    except ValueError:
        return None


async def _emit(on_progress: ProgressCallback | None, progress: Progress) -> None:
    if on_progress is None:
        return
    result = on_progress(progress)
    if result is not None:
        await result


# --- database helpers -------------------------------------------------------------


async def _upsert_game(name: str, user: User) -> tuple[int, str]:
    """Find or create the publisher's game. Returns (id, stored name): a later upload typed
    with different capitalization reuses the row and keeps its original spelling."""
    async with db.pool().connection() as conn:
        row = await (
            await conn.execute(
                "insert into public.games (name, publisher_id, created_by, updated_by) values (%s, %s, %s, %s)"
                " on conflict (publisher_id, lower(name)) do update set name = public.games.name"
                " returning id, name",
                (name, user.id, user.id, user.id),
            )
        ).fetchone()
    return row["id"], row["name"]


async def _create_rulebook(game_id: int, filename: str, size: int, user: User) -> int:
    async with db.pool().connection() as conn:
        row = await (
            await conn.execute(
                "insert into public.rulebooks"
                " (game_id, original_filename, size_bytes, storage_bucket, conversion_model, created_by, updated_by)"
                " values (%s, %s, %s, %s, %s, %s, %s) returning id",
                (game_id, filename, size, storage.bucket_name(), vision_model_name(), user.id, user.id),
            )
        ).fetchone()
    return row["id"]


async def _update_rulebook(rulebook_id: int, user: User, **fields) -> None:
    columns = ", ".join(f"{name} = %s" for name in fields)
    async with db.pool().connection() as conn:
        await conn.execute(
            f"update public.rulebooks set {columns}, updated_by = %s where id = %s",
            (*fields.values(), user.id, rulebook_id),
        )


async def _save_chunks(
    rulebook_id: int, game_id: int, game_name: str, chunks: list[Chunk], vectors: list[list[float]], user: User
) -> None:
    """Insert chunks and their embeddings, and mark the rulebook ready, in one transaction."""
    model, dims = embedding_model_name(), embedding_dimensions()
    chunk_rows, embedding_rows = [], []
    for chunk, vector in zip(chunks, vectors, strict=True):
        chunk_id = str(uuid.uuid4())
        meta = {
            "chunk_id": chunk_id,
            "chunk_index": chunk.index,
            "rulebook_id": rulebook_id,
            "game_id": game_id,
            "game_name": game_name,
            "section_path": chunk.section_path,
            "page_start": chunk.page_start,
            "page_end": chunk.page_end,
        }
        chunk_rows.append((
            chunk_id, rulebook_id, game_id, game_name, chunk.index, chunk.section_path, chunk.heading,
            chunk.content, chunk.page_start, chunk.page_end, len(chunk.content), Jsonb(meta), user.id, user.id,
        ))
        embedding_rows.append((chunk_id, model, dims, vector, Jsonb(meta), user.id, user.id))

    async with db.pool().connection() as conn:
        async with conn.transaction():
            async with conn.cursor() as cur:
                await cur.executemany(
                    "insert into public.rulebook_chunks (id, rulebook_id, game_id, game_name, chunk_index,"
                    " section_path, heading, content, page_start, page_end, char_count, metadata, created_by, updated_by)"
                    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    chunk_rows,
                )
                await cur.executemany(
                    "insert into public.chunk_embeddings (chunk_id, embedding_model, dimensions, embedding,"
                    " metadata, created_by, updated_by) values (%s, %s, %s, %s::vector, %s, %s, %s)",
                    [(cid, m, d, _vector_literal(v), meta, cb, ub) for cid, m, d, v, meta, cb, ub in embedding_rows],
                )
                await cur.execute(
                    "update public.rulebooks set status = 'ready', chunk_count = %s, error_message = null,"
                    " updated_by = %s where id = %s",
                    (len(chunks), user.id, rulebook_id),
                )


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


# --- page images --------------------------------------------------------------------

PAGE_UPLOAD_CONCURRENCY = 6
PageCallback = Callable[[int, int], Awaitable[None]]


def _trace_page_inputs(inputs: dict) -> dict:
    return {"rulebook_id": inputs.get("rulebook_id"), "folder": inputs.get("folder")}


@traceable(name="Capture page images", run_type="tool", process_inputs=_trace_page_inputs)
async def capture_pages(
    data: bytes, rulebook_id: int, folder: str, user_id: int | None, on_page: PageCallback | None = None
) -> dict:
    """Render every PDF page, upload the images, record them in rulebook_pages and set
    rulebooks.page_count. Safe to re-run for the same rulebook (uploads and rows upsert)."""
    pages = await page_images.render_pages(data)
    if not pages:
        raise IngestionError("The PDF has no pages.")
    semaphore = asyncio.Semaphore(PAGE_UPLOAD_CONCURRENCY)
    done = 0

    async with storage._client() as client:

        async def put(page: page_images.PageImage) -> tuple:
            nonlocal done
            path = storage.page_image_path(folder, page.page_number, page_images.EXTENSION)
            async with semaphore:
                stored = await storage.upload_page_image(page.data, path, page_images.MIME_TYPE, client=client)
            done += 1
            if on_page is not None:
                await on_page(done, len(pages))
            return (
                rulebook_id, page.page_number, stored.bucket, stored.path, _uuid_or_none(stored.object_id),
                page_images.MIME_TYPE, page.width, page.height, user_id, user_id,
            )

        rows = await asyncio.gather(*(put(page) for page in pages))

    async with db.pool().connection() as conn:
        async with conn.transaction():
            async with conn.cursor() as cur:
                await cur.executemany(
                    "insert into public.rulebook_pages (rulebook_id, page_number, storage_bucket, storage_path,"
                    " storage_object_id, mime_type, width, height, created_by, updated_by)"
                    " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
                    " on conflict (rulebook_id, page_number) do update set storage_bucket = excluded.storage_bucket,"
                    " storage_path = excluded.storage_path, storage_object_id = excluded.storage_object_id,"
                    " mime_type = excluded.mime_type, width = excluded.width, height = excluded.height,"
                    " updated_by = excluded.updated_by",
                    rows,
                )
                await cur.execute(
                    "update public.rulebooks set page_count = %s, updated_by = %s where id = %s",
                    (len(pages), user_id, rulebook_id),
                )
    return {"page_count": len(pages), "bytes": sum(len(p.data) for p in pages)}


def fit_chunk_pages(chunks: list[Chunk], page_count: int) -> list[Chunk]:
    """Give every chunk a page range inside 1..page_count, so each one maps to page images.

    A chunk with no page inherits the previous chunk's last page (or page 1); markers the
    model numbered past the end of the PDF are clamped to the last page.
    """
    fitted, previous = [], 1

    def clamp(n: int) -> int:
        return min(max(n, 1), page_count)

    for chunk in chunks:
        start = clamp(chunk.page_start if chunk.page_start is not None else previous)
        end = max(start, clamp(chunk.page_end if chunk.page_end is not None else start))
        fitted.append(dataclasses.replace(chunk, page_start=start, page_end=end))
        previous = end
    return fitted


def pages_without_markers(markdown: str, page_count: int) -> list[int]:
    found = {int(n) for n in PAGE_MARKER.findall(markdown)}
    return [n for n in range(1, page_count + 1) if n not in found]


def _page_list(pages: list[int]) -> str:
    return ", ".join(map(str, pages[:10])) + (f" and {len(pages) - 10} more" if len(pages) > 10 else "")


# --- conversion ---------------------------------------------------------------------


async def _convert(data: bytes, filename: str, metadata: dict) -> str:
    agent = build_ingestion_agent()
    message = HumanMessage(
        content=[
            {"type": "text", "text": "Convert this rulebook PDF to Markdown following your instructions."},
            {
                "type": "file",
                "base64": base64.b64encode(data).decode("ascii"),
                "mime_type": "application/pdf",
                "filename": filename,
            },
        ]
    )
    result = await agent.ainvoke(
        {"messages": [message]},
        config={"run_name": "Convert rulebook to Markdown", "tags": ["ingestion"], "metadata": metadata},
    )
    reply = result["messages"][-1]
    text = reply.text if hasattr(reply, "text") else str(reply.content)
    markdown = _strip_fence(text if isinstance(text, str) else str(text))
    if not markdown:
        raise IngestionError("The model returned an empty document.")
    return markdown


# --- pipeline -----------------------------------------------------------------------


async def ingest_pdf(
    data: bytes,
    filename: str,
    game_name: str,
    user: User,
    on_progress: ProgressCallback | None = None,
    markdown: str | None = None,
    review: Callable[[str], Awaitable[str]] | None = None,
) -> IngestionResult:
    """Run the full pipeline for one uploaded rulebook PDF. With `markdown`, the PDF's text as
    converted earlier, the vision model isn't called. `review` gets the converted Markdown and
    returns the text to keep, e.g. after the publisher has corrected it."""
    game_name = " ".join(game_name.split())
    if not game_name:
        raise IngestionError("Please enter the game's name.")
    if not data.startswith(b"%PDF"):
        raise IngestionError(f"{filename} is not a PDF file.")
    if not user.is_publisher:
        raise IngestionError("Only publisher accounts can upload rulebooks.")
    try:
        # Fails in seconds for a corrupt or encrypted PDF, before any upload or model call.
        page_count = await asyncio.to_thread(page_images.count_pages, data)
    except page_images.PdfError as e:
        raise IngestionError(str(e)) from e
    if page_count == 0:
        raise IngestionError(f"{filename} has no pages.")

    metadata = {
        "filename": filename,
        "size_bytes": len(data),
        "page_count": page_count,
        "game_name": game_name,
        "vision_model": vision_model_name(),
        "embedding_model": embedding_model_name(),
        "environment": os.getenv("LANGSMITH_AGENT_ENVIRONMENT", "unset"),
        "user_id": user.id,
        "uploaded_by": user.username,
        "company": user.company_name,
    }
    with tracing_context(address=ingestion_address(), tags=["ingestion"], metadata=metadata, client=_trace_client()):
        return await _run_pipeline(data, filename, game_name, user, on_progress, metadata, markdown, review)


def _without_files(value):
    """The PDF sent to the vision model is several MB of base64: too big to upload as a trace."""
    if isinstance(value, dict):
        return {
            k: f"<file, {len(v) * 3 // 4} bytes left out>" if k == "base64" and isinstance(v, str) else _without_files(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_without_files(v) for v in value]
    return value


@functools.cache
def _trace_client() -> Client:
    """The LangSmith client for ingestion runs; LangChain's runs inside use their parent's client."""
    return Client(hide_inputs=_without_files)


async def delete_rulebook(rulebook_id: int, user: User, *, transport=None) -> str:
    """Delete a rulebook and everything made from it: sections, embeddings, page images and its
    files. If it was the game's last rulebook, the game and players' variants for it go too.
    Only the game's publisher or the superuser may. Returns the game's name."""
    async with db.pool().connection() as conn, conn.transaction():
        book = await (
            await conn.execute(
                "select r.game_id, g.name, r.pdf_path, r.markdown_path from public.rulebooks r"
                " join public.games g on g.id = r.game_id where r.id = %s and (g.publisher_id = %s or %s)"
                " for update of r",
                (rulebook_id, user.id, user.is_superuser),
            )
        ).fetchone()
        if book is None:
            raise IngestionError("That rulebook doesn't exist, or isn't yours to delete.")
        pages = await (
            await conn.execute("select storage_path from public.rulebook_pages where rulebook_id = %s", (rulebook_id,))
        ).fetchall()
        # Sections, embeddings and page rows go with it (on delete cascade).
        await conn.execute("delete from public.rulebooks where id = %s", (rulebook_id,))
        game_gone = await (
            await conn.execute(
                "delete from public.games g where g.id = %s"
                " and not exists (select 1 from public.rulebooks r where r.game_id = g.id) returning g.id",
                (book["game_id"],),
            )
        ).fetchone()
    if game_gone:
        await game_facts.delete_game(game_facts.store(), book["game_id"])
    paths = [p for p in (book["pdf_path"], book["markdown_path"], *(r["storage_path"] for r in pages)) if p]
    try:
        await storage.delete(paths, transport=transport)
    except storage.StorageError:  # only unused files are left behind
        logger.exception("Rulebook %s deleted, but not its %s files", rulebook_id, len(paths))
    return book["name"]


def _trace_inputs(inputs: dict) -> dict:
    """Keep the PDF bytes and callback out of the LangSmith trace."""
    return {"filename": inputs.get("filename"), "game_name": inputs.get("game_name")}


def _trace_outputs(output) -> dict:
    if isinstance(output, IngestionResult):
        return {k: v for k, v in output.__dict__.items() if k != "markdown"}
    return {"output": output}


@traceable(
    name="Rulebook ingestion", run_type="chain", process_inputs=_trace_inputs, process_outputs=_trace_outputs
)
async def _run_pipeline(
    data, filename, game_name, user, on_progress, metadata, markdown=None, review=None
) -> IngestionResult:
    game_id, game_name = await _upsert_game(game_name, user)
    rulebook_id = await _create_rulebook(game_id, filename, len(data), user)
    metadata = {**metadata, "rulebook_id": rulebook_id, "game_id": game_id, "game_name": game_name}
    folder = storage.rulebook_folder(game_id, rulebook_id)
    slug = _slug(filename)
    step = "upload"
    try:
        # 1. Upload the original PDF.
        await _emit(on_progress, Progress("upload", "running"))
        pdf = await storage.upload_pdf(data, f"{folder}/{slug}.pdf")
        await _update_rulebook(
            rulebook_id, user, pdf_path=pdf.path, pdf_object_id=_uuid_or_none(pdf.object_id), status="rendering"
        )
        await _emit(on_progress, Progress("upload", "done", f"Stored at {pdf.bucket}/{pdf.path}"))

        # 2. Render every page to an image and store them next to the PDF.
        step = "pages"
        await _emit(on_progress, Progress("pages", "running", "Rendering pages", 0.0))

        async def on_page(done: int, total: int) -> None:
            await _emit(on_progress, Progress("pages", "running", f"{done} of {total} pages", done / total))

        captured = await capture_pages(data, rulebook_id, folder, user.id, on_page=on_page)
        page_count = captured["page_count"]
        await _update_rulebook(rulebook_id, user, status="converting")
        await _emit(
            on_progress,
            Progress("pages", "done", f"{page_count} pages, {captured['bytes'] / 1_000_000:.1f} MB", 1.0),
        )

        # 3. Convert with the vision agent, then store the Markdown next to the PDF.
        step = "convert"
        await _emit(on_progress, Progress("convert", "running", f"Using {vision_model_name()}"))
        started = time.monotonic()
        markdown = markdown or await _convert(data, filename, metadata)
        if review:  # the publisher checks the model's Markdown before it's stored and indexed
            markdown = await review(markdown)
        md = await storage.upload_markdown(markdown, f"{folder}/{slug}.md")
        await _update_rulebook(
            rulebook_id, user, markdown_path=md.path, markdown_object_id=_uuid_or_none(md.object_id), status="chunking"
        )
        await _emit(
            on_progress,
            Progress("convert", "done", f"{len(markdown):,} characters in {time.monotonic() - started:.0f}s"),
        )

        # 4. Section-aware chunking; every chunk gets a page range within the PDF.
        step = "chunk"
        await _emit(on_progress, Progress("chunk", "running"))
        chunks = chunk_markdown(markdown)
        if not chunks:
            raise IngestionError("The converted Markdown produced no chunks.")
        chunks = fit_chunk_pages(chunks, page_count)
        await _update_rulebook(rulebook_id, user, status="embedding")
        sections = len({tuple(c.section_path) for c in chunks})
        detail = f"{len(chunks)} chunks across {sections} sections"
        unmarked = pages_without_markers(markdown, page_count)
        if unmarked:
            # Not fatal: those pages' text is attributed to the page before. Usually blank pages.
            logger.warning("Rulebook %s: no page marker for pages %s", rulebook_id, unmarked)
            detail += f" (no text found for page {_page_list(unmarked)})"
        await _emit(on_progress, Progress("chunk", "done", detail))

        # 5. Embeddings, batch by batch.
        step = "embed"
        await _emit(on_progress, Progress("embed", "running", f"Using {embedding_model_name()}", 0.0))

        async def on_batch(done: int, total: int) -> None:
            await _emit(on_progress, Progress("embed", "running", f"{done} of {total} chunks", done / total))

        vectors = await embed_texts([c.embedding_text for c in chunks], on_batch=on_batch)
        await _emit(on_progress, Progress("embed", "done", f"{len(vectors)} vectors × {embedding_dimensions()}", 1.0))

        # 6. Save chunks + vectors and mark the rulebook ready (one transaction).
        step = "save"
        await _emit(on_progress, Progress("save", "running"))
        await _save_chunks(rulebook_id, game_id, game_name, chunks, vectors, user)
        await _emit(on_progress, Progress("save", "done", f"Rulebook #{rulebook_id} is ready"))
    except Exception as e:
        logger.exception("Ingestion failed at step %s for rulebook %s", step, rulebook_id)
        await _emit(on_progress, Progress(step, "failed", str(e)))
        try:
            await _update_rulebook(rulebook_id, user, status="failed", error_message=f"{step}: {e}"[:2000])
        except Exception:
            logger.exception("Could not mark rulebook %s as failed", rulebook_id)
        raise

    return IngestionResult(
        rulebook_id=rulebook_id,
        game_id=game_id,
        game_name=game_name,
        pdf_path=pdf.path,
        markdown_path=md.path,
        markdown=markdown,
        chunk_count=len(chunks),
        page_count=page_count,
    )
