"""PDF handling for the upload pipeline: the visible text, the hidden text, page rendering for OCR.

Moved from ``app/services/pdf.py`` (E0-10). Private to the ingestion module.

**Hidden text (E7-04, spec EPIC-07 §7.1).** Every character of the text layer is checked with
PyMuPDF's text trace, which gives each character's fill colour, size, opacity, render mode and
box. A character is hidden when any of these holds:

- its colour is white or near-white (each RGB or grey component ≥ :data:`WHITE`, or CMYK all
  ≤ ``1 - WHITE``) **and nothing is drawn under it**: no filled shape with a non-white fill and no
  image overlaps its box (``get_drawings``, ``get_image_info``). White text on a dark sidebar, a
  header band or a photo is visible and stays; white text over a white shape, or over nothing,
  is hidden;
- its font size is below :data:`MIN_SIZE` points;
- its centre lies outside the page's visible box (the crop box);
- its render mode is invisible (3 or 7), or its opacity is 0.

Hidden characters are left out of the text. A page with none keeps pdfplumber's text, exactly as
before E7-04; a page with some takes its text from PyMuPDF's characters (``rawdict``) less the
hidden ones, matched by position (both come from MuPDF, so the positions agree exactly).

**OCR layers.** A searchable scan is a page image with an invisible text layer over it. That
text is hidden by the rules above and is left out like any other, but its runs are marked
``ocr_layer`` (invisible text over an image covering at least :data:`OCR_IMAGE_SHARE` of the
page), so the integrity record does not flag every scanned resume. Such a page usually leaves
too little visible text, and the upload is read by OCR, which sees only what is visible.

All the boxes compared are in the same coordinates: MuPDF's unrotated page, from the crop box's
top-left corner (texttrace, rawdict, drawings and images agree on this).
"""

import io
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any, Final

import structlog

logger = structlog.get_logger()

# Fewer visible characters than this in the text layer: a scanned PDF, read by OCR.
MIN_TEXT_CHARS: Final = 100
WHITE: Final = 0.95
MIN_SIZE: Final = 2.0
MIN_OPACITY: Final = 0.01
OCR_IMAGE_SHARE: Final = 0.5
INVISIBLE_MODES: Final = frozenset({3, 7})

# A character's position: its text and its origin, to two decimals.
_Key = tuple[str, float, float]


@dataclass(frozen=True, slots=True)
class HiddenRun:
    """Consecutive hidden characters of one line of a page (1-based), as text."""

    text: str
    page: int
    ocr_layer: bool = False


@dataclass(frozen=True, slots=True)
class PdfText:
    """What a PDF's text layer holds: the visible text of each page and the hidden runs."""

    pages: tuple[str, ...]
    hidden: tuple[HiddenRun, ...] = ()

    @property
    def text(self) -> str:
        """The visible text: the pages with text, one after another."""
        return "\n".join(page for page in self.pages if page).strip()

    @property
    def has_text_layer(self) -> bool:
        """Enough visible text to use; otherwise the PDF is read by OCR."""
        return len(self.text) > MIN_TEXT_CHARS


def _is_white(color: Sequence[float], components: int) -> bool:
    if not color:
        return False
    if components == 4:  # CMYK: no ink
        return all(c <= 1 - WHITE for c in color)
    return all(c >= WHITE for c in color)


def _filled(drawing: dict[str, Any]) -> bool:
    """A drawing that paints something non-white under whatever is above it."""
    fill = drawing.get("fill")
    if not fill:
        return False
    opacity = drawing.get("fill_opacity")
    if opacity is not None and opacity <= MIN_OPACITY:
        return False
    return not _is_white(fill, len(fill))


class _Runs:
    """Builds the hidden runs of a page from its characters in content order."""

    def __init__(self, page: int) -> None:
        self.page = page
        self.runs: list[HiddenRun] = []
        self._parts: list[str] = []
        self._ocr = False
        self._last: tuple[float, float, float] | None = None  # x1, baseline, size

    def hidden(
        self, char: str, origin: tuple[float, float], x1: float, size: float, ocr: bool
    ) -> None:
        if self._parts and self._last is not None and not char.isspace():
            last_x1, baseline, last_size = self._last
            gap = max(last_size, size) * 0.3
            if abs(origin[1] - baseline) > gap:  # another line: another run
                self.close()
            elif origin[0] - last_x1 > gap and not self._parts[-1].endswith(" "):
                self._parts.append(" ")
        self._parts.append(char)
        self._ocr = self._ocr or ocr
        self._last = (x1, origin[1], size)

    def visible(self, char: str) -> None:
        if not char.isspace():  # a visible space between hidden words keeps the run going
            self.close()

    def close(self) -> None:
        text = " ".join("".join(self._parts).split())
        if text:
            self.runs.append(HiddenRun(text, self.page, self._ocr))
        self._parts, self._ocr, self._last = [], False, None


def _hidden_chars(page: Any, number: int) -> tuple[set[_Key], list[HiddenRun]]:
    """The hidden characters of a PyMuPDF ``page`` (positions) and its hidden runs."""
    import fitz  # PyMuPDF

    visible_box = fitz.Rect(0, 0, page.cropbox.width, page.cropbox.height)
    images = [fitz.Rect(info["bbox"]) for info in page.get_image_info()]
    covers = [fitz.Rect(d["rect"]) for d in page.get_drawings() if _filled(d)] + images
    page_area = visible_box.get_area() or 1.0
    scans = [r for r in images if (r & visible_box).get_area() >= OCR_IMAGE_SHARE * page_area]

    keys: set[_Key] = set()
    runs = _Runs(number)
    for span in page.get_texttrace():
        invisible = span["type"] in INVISIBLE_MODES or span["opacity"] <= MIN_OPACITY
        white = _is_white(span["color"], span["colorspace"])
        tiny = span["size"] < MIN_SIZE
        for unicode, _glyph, origin, bbox in span["chars"]:
            char = chr(unicode)
            box = fitz.Rect(bbox)
            centre = fitz.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
            hidden = (
                invisible
                or tiny
                or not visible_box.contains(centre)
                or (white and not any(box.intersects(cover) for cover in covers))
            )
            if not hidden:
                runs.visible(char)
                continue
            keys.add((char, round(origin[0], 2), round(origin[1], 2)))
            ocr = invisible and any(scan.contains(centre) for scan in scans)
            runs.hidden(char, origin, box.x1, span["size"], ocr)
    runs.close()
    return keys, runs.runs


def _mupdf_page_text(page: Any, hidden: set[_Key]) -> str:
    """A page's text from PyMuPDF's characters, less the ``hidden`` ones."""
    lines: list[str] = []
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", ()):
            chars = (
                c["c"]
                for span in line["spans"]
                for c in span["chars"]
                if (c["c"], round(c["origin"][0], 2), round(c["origin"][1], 2)) not in hidden
            )
            text = "".join(chars).strip()
            if text:
                lines.append(text)
    return "\n".join(lines)


def _pdfplumber_pages(pdf_bytes: bytes) -> list[str] | None:
    """Each page's text from pdfplumber (fast, native text), or ``None`` if it can't read it."""
    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            return [page.extract_text() or "" for page in pdf.pages]
    except Exception as e:
        logger.warning("pdfplumber_failed", error=str(e))
        return None


def _total(pages: Iterable[str]) -> int:
    return len("\n".join(p for p in pages if p).strip())


def read_pdf(pdf_bytes: bytes) -> PdfText:
    """The PDF's visible text, per page, and its hidden runs (see the module docstring).

    The text is pdfplumber's, page by page, with a page holding hidden characters read by
    PyMuPDF instead; when that leaves :data:`MIN_TEXT_CHARS` or fewer, or pdfplumber can't read
    the file, every page is read by PyMuPDF. Raises ``ValueError`` when PyMuPDF can't open the
    file: then nothing can be checked, and nothing unchecked is used.
    """
    import fitz  # PyMuPDF

    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise ValueError(f"Could not read the PDF: {exc}") from exc
    try:
        checked = [_hidden_chars(page, number) for number, page in enumerate(doc, start=1)]
        hidden = tuple(run for _, runs in checked for run in runs)
        plumber = _pdfplumber_pages(pdf_bytes)
        pages: list[str] | None = None
        if plumber is not None and len(plumber) == len(checked):
            pages = [
                _mupdf_page_text(doc[i], keys) if keys else plumber[i]
                for i, (keys, _) in enumerate(checked)
            ]
        if pages is None or _total(pages) <= MIN_TEXT_CHARS:
            mupdf = [_mupdf_page_text(doc[i], keys) for i, (keys, _) in enumerate(checked)]
            if pages is None or _total(mupdf) > MIN_TEXT_CHARS:
                pages = mupdf
        logger.info(
            "pdf_read",
            chars=_total(pages),
            pages_with_hidden_text=sum(1 for keys, _ in checked if keys),
            hidden_runs=len(hidden),
        )
        return PdfText(tuple(pages), hidden)
    finally:
        doc.close()


def extract_text_from_pdf(pdf_bytes: bytes) -> str | None:
    """The PDF's visible text, or ``None`` when it has too little (a scanned PDF: the caller
    reads it by OCR)."""
    read = read_pdf(pdf_bytes)
    if read.has_text_layer:
        return read.text
    logger.warning("pdf_text_empty", note="likely scanned PDF, needs OCR")
    return None


def clean_text(text: str) -> str:
    """Remove excessive whitespace and normalize text."""
    import re

    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def is_valid_pdf(content: bytes) -> bool:
    """Check if bytes represent a valid PDF by checking the magic bytes."""
    return content[:4] == b"%PDF"


def render_pages_png(pdf_bytes: bytes, dpi: int = 150) -> list[bytes]:
    """Render every page as a PNG image (input for OCR of scanned PDFs)."""
    import fitz  # PyMuPDF

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        return [page.get_pixmap(dpi=dpi).tobytes("png") for page in doc]
    finally:
        doc.close()
