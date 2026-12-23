"""Render every page of a PDF to an image, for citations in chat answers.

Uses pypdfium2 (PDFium, the engine in Chrome's PDF viewer: pip wheel, no system
dependency, Apache/BSD licensed) and Pillow to encode WebP.
"""

import asyncio
import io
from dataclasses import dataclass

import pypdfium2 as pdfium

RENDER_SCALE = 2.0  # 72 dpi * 2 = 144 dpi: readable on a phone, including small print
MAX_WIDTH = 1600
WEBP_QUALITY = 80
MIME_TYPE = "image/webp"
EXTENSION = "webp"


class PdfError(ValueError):
    """The PDF can't be opened (corrupt, encrypted or not a PDF)."""


@dataclass(frozen=True)
class PageImage:
    page_number: int  # physical PDF page, first = 1
    data: bytes
    width: int
    height: int


def count_pages(pdf_bytes: bytes) -> int:
    pdf = _open(pdf_bytes)
    try:
        return len(pdf)
    finally:
        pdf.close()


def _open(pdf_bytes: bytes) -> pdfium.PdfDocument:
    try:
        return pdfium.PdfDocument(pdf_bytes)
    except pdfium.PdfiumError as e:
        raise PdfError(f"Could not open the PDF ({e}). Is it corrupt or password-protected?") from e


def render_pages_sync(pdf_bytes: bytes) -> list[PageImage]:
    pdf = _open(pdf_bytes)
    pages: list[PageImage] = []
    try:
        for index in range(len(pdf)):
            page = pdf[index]
            try:
                width_pt = page.get_width()
                scale = min(RENDER_SCALE, MAX_WIDTH / width_pt) if width_pt else RENDER_SCALE
                image = page.render(scale=scale).to_pil()
            finally:
                page.close()
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="WEBP", quality=WEBP_QUALITY, method=4)
            pages.append(PageImage(index + 1, buffer.getvalue(), image.width, image.height))
    finally:
        pdf.close()
    return pages


async def render_pages(pdf_bytes: bytes) -> list[PageImage]:
    """Render all pages off the event loop (PDFium is CPU-bound)."""
    return await asyncio.to_thread(render_pages_sync, pdf_bytes)
