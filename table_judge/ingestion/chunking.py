"""Section-aware chunking of converted rulebook Markdown.

1. LangChain's MarkdownHeaderTextSplitter splits at # / ## / ### / #### headings, so a
   chunk never mixes two sections.
2. Sections longer than CHUNK_SIZE are split again with RecursiveCharacterTextSplitter,
   preferring paragraph and line breaks.
3. Page numbers come from the `<!-- page: N -->` markers the conversion prompt inserts:
   chunks are walked in document order, tracking the current page, and the markers are
   then removed from the stored text.
"""

import re
from dataclasses import dataclass, field

from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)

CHUNK_SIZE = 1500
CHUNK_OVERLAP = 150

PAGE_MARKER = re.compile(r"<!--\s*page:\s*(\d+)\s*-->")
FRONT_MATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
HEADERS = [("#", "h1"), ("##", "h2"), ("###", "h3"), ("####", "h4")]


@dataclass
class Chunk:
    index: int
    content: str  # chunk text, markers removed, as shown to players
    section_path: list[str] = field(default_factory=list)  # heading trail, outermost first
    page_start: int | None = None
    page_end: int | None = None

    @property
    def heading(self) -> str | None:
        return self.section_path[-1] if self.section_path else None

    @property
    def embedding_text(self) -> str:
        """Heading trail + text, so a chunk's vector carries its section context."""
        trail = " > ".join(self.section_path)
        return f"{trail}\n\n{self.content}" if trail else self.content


def chunk_markdown(markdown: str, chunk_size: int = CHUNK_SIZE, chunk_overlap: int = CHUNK_OVERLAP) -> list[Chunk]:
    markdown = FRONT_MATTER.sub("", markdown, count=1)
    sections = MarkdownHeaderTextSplitter(headers_to_split_on=HEADERS, strip_headers=False).split_text(markdown)
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=chunk_overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )

    chunks: list[Chunk] = []
    current_page: int | None = None
    for section in sections:
        path = [section.metadata[key] for _, key in HEADERS if key in section.metadata]
        pieces = splitter.split_text(section.page_content) if len(section.page_content) > chunk_size else [section.page_content]
        for piece in pieces:
            markers = [int(m) for m in PAGE_MARKER.findall(piece)]
            leading = PAGE_MARKER.match(piece.lstrip())
            # The chunk starts on the page in effect before it, unless it opens with a marker.
            start = int(leading.group(1)) if leading else (current_page if current_page is not None else (markers[0] if markers else None))
            if markers:
                current_page = markers[-1]
            end = current_page if current_page is not None else start
            text = PAGE_MARKER.sub("", piece).strip()
            text = re.sub(r"\n{3,}", "\n\n", text)
            if not text or _only_heading(text):
                continue
            chunks.append(Chunk(index=len(chunks), content=text, section_path=path, page_start=start, page_end=end))
    return chunks


def _only_heading(text: str) -> bool:
    """Drop chunks that are nothing but a heading line (e.g. a title right before ##)."""
    return all(line.lstrip().startswith("#") for line in text.splitlines() if line.strip())
