"""Turn the model's [ref:xxxxxxxx] citations into numbered sources and page images.

The model cites the passages it used with the short refs search_rulebook gives them
(rulebook_tools.chunk_ref). After an answer streams, `resolve` replaces each marker with
a footnote number, builds a Sources list, and picks the PDF pages to show; then
`page_image_urls` looks those pages up in rulebook_pages. The browser loads each image from
main.py, which reads it from Storage with `load_page_image`.
"""

import logging
import os
import re
from dataclasses import dataclass, field

from table_judge.core import db, storage

logger = logging.getLogger(__name__)

DEFAULT_MAX_PAGES = 4

# [ref:a1b2c3d4], also tolerating [ref: a1b2c3d4, ref:e5f6a7b8] or [ref:a1b2c3d4, e5f6a7b8].
MARKER = re.compile(r"[ \t]*\[\s*ref\s*:\s*([^\]]*)\]", re.IGNORECASE)
REF_TOKEN = re.compile(r"[0-9a-f]{8}", re.IGNORECASE)
ADJACENT = re.compile(r"\[(\d+(?:, \d+)*)\] \[(\d+(?:, \d+)*)\]")


def max_pages() -> int:
    try:
        return max(0, int(os.getenv("CITATION_MAX_PAGES") or DEFAULT_MAX_PAGES))
    except ValueError:
        return DEFAULT_MAX_PAGES


@dataclass(frozen=True)
class Source:
    number: int
    ref: str
    game: str
    section: str
    rulebook_id: int
    page_start: int | None
    page_end: int | None

    @property
    def pages_label(self) -> str:
        if self.page_start is None:
            return "page unknown"
        if self.page_end in (None, self.page_start):
            return f"p. {self.page_start}"
        return f"pp. {self.page_start}–{self.page_end}"


@dataclass
class Resolved:
    text: str  # answer with [n] footnotes in place of the ref markers
    sources: list[Source] = field(default_factory=list)
    pages: list[tuple[int, int]] = field(default_factory=list)  # (rulebook_id, page), in citation order

    def sources_markdown(self) -> str:
        if not self.sources:
            return ""
        several_games = len({s.game for s in self.sources}) > 1
        lines = ["**Sources**", ""]
        for s in self.sources:
            where = " · ".join(p for p in (s.game if several_games else "", s.section or "Rulebook", s.pages_label) if p)
            lines.append(f"- [{s.number}] {where}")
        return "\n".join(lines)


def resolve(answer: str, refs: dict[str, dict], page_limit: int | None = None) -> Resolved:
    """Replace ref markers with footnotes. `refs` maps ref -> search_rulebook artifact hit.

    Refs the model made up (not in `refs`) are dropped. A passage cited twice keeps its
    first number.
    """
    page_limit = max_pages() if page_limit is None else page_limit
    numbers: dict[str, int] = {}
    sources: list[Source] = []

    def replace(match: re.Match) -> str:
        cited = []
        for ref in (t.lower() for t in REF_TOKEN.findall(match.group(1))):
            hit = refs.get(ref)
            if hit is None:
                logger.info("Answer cites unknown ref %s", ref)
                continue
            if ref not in numbers:
                numbers[ref] = len(numbers) + 1
                sources.append(
                    Source(
                        number=numbers[ref],
                        ref=ref,
                        game=hit.get("game") or "",
                        section=hit.get("section") or "",
                        rulebook_id=hit["rulebook_id"],
                        page_start=hit.get("page_start"),
                        page_end=hit.get("page_end"),
                    )
                )
            if numbers[ref] not in cited:
                cited.append(numbers[ref])
        return f" [{', '.join(map(str, cited))}]" if cited else ""

    text = MARKER.sub(replace, answer).strip()
    # "[2] [1]" (adjacent markers) -> "[2, 1]"
    while (merged := ADJACENT.sub(lambda m: f"[{m.group(1)}, {m.group(2)}]", text)) != text:
        text = merged

    pages: list[tuple[int, int]] = []
    for source in sources:
        if source.page_start is None:
            continue
        for page in range(source.page_start, (source.page_end or source.page_start) + 1):
            key = (source.rulebook_id, page)
            if key not in pages and len(pages) < page_limit:
                pages.append(key)
    return Resolved(text=text, sources=sources, pages=pages)


@dataclass(frozen=True)
class PageImage:
    rulebook_id: int
    page_number: int
    url: str


def page_image_url(rulebook_id: int, page_number: int) -> str:
    """Our own address for a page image (served by main.py). Saved chats keep it, so unlike a
    signed Storage link it must not expire."""
    return f"/rulebooks/{rulebook_id}/pages/{page_number}"


async def page_image_urls(pages: list[tuple[int, int]]) -> list[PageImage]:
    """The given pages' images, in the same order. Pages without an image are
    skipped."""
    if not pages:
        return []
    async with db.pool().connection() as conn:
        rows = await (
            await conn.execute(
                "select p.rulebook_id, p.page_number from public.rulebook_pages p"
                " join unnest(%s::bigint[], %s::int[]) as wanted(rulebook_id, page_number)"
                " on p.rulebook_id = wanted.rulebook_id and p.page_number = wanted.page_number",
                ([r for r, _ in pages], [p for _, p in pages]),
            )
        ).fetchall()
    found = {(row["rulebook_id"], row["page_number"]) for row in rows}
    missing = [key for key in pages if key not in found]
    if missing:
        logger.info("No page image for %s", missing)
    return [PageImage(r, p, page_image_url(r, p)) for r, p in pages if (r, p) in found]


async def load_page_image(rulebook_id: int, page_number: int) -> tuple[bytes, str] | None:
    """A page image's bytes and mime type, or None if there is no such page."""
    async with db.pool().connection() as conn:
        row = await (
            await conn.execute(
                "select storage_path, mime_type from public.rulebook_pages"
                " where rulebook_id = %s and page_number = %s",
                (rulebook_id, page_number),
            )
        ).fetchone()
    return (await storage.download(row["storage_path"]), row["mime_type"]) if row else None
