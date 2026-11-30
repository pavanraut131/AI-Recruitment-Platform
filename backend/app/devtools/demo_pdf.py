"""Small text PDFs for the demo data's resumes (sprint 9, R2), written by hand: no PDF library.

A resume is a list of :class:`Text` lines and :class:`Rule` separators, laid out top to bottom on
US Letter pages in the standard Helvetica fonts (no embedded font: every PDF reader has them),
with one footer per page. Each line is placed with its own text matrix, so text extraction
(pdfplumber in the upload pipeline) returns one line per :class:`Text`, in order.

The output is a pure function of the input: no creation date or random id, so the same resume
is the same bytes (and the same SHA-256, which the upload de-duplicates on) on every run.
Characters must be in Windows-1252 (the fonts' ``WinAnsiEncoding``).
"""

from __future__ import annotations

import textwrap
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

Font = Literal["regular", "bold", "italic"]
Color = tuple[float, float, float]

BLACK: Final[Color] = (0.12, 0.12, 0.14)
GREY: Final[Color] = (0.42, 0.44, 0.48)
ACCENT: Final[Color] = (0.07, 0.36, 0.45)

PAGE_WIDTH: Final = 612
PAGE_HEIGHT: Final = 792
MARGIN: Final = 60
FOOTER_Y: Final = 36
_FONTS: Final[dict[str, tuple[str, str]]] = {
    "regular": ("F1", "Helvetica"),
    "bold": ("F2", "Helvetica-Bold"),
    "italic": ("F3", "Helvetica-Oblique"),
}
# Helvetica's mean glyph width is about half the font size; wrap a little early.
_CHAR_WIDTH: Final = 0.52


@dataclass(frozen=True, slots=True)
class Text:
    text: str
    size: float = 10
    font: Font = "regular"
    color: Color = BLACK
    space_before: float = 0
    indent: float = 0


@dataclass(frozen=True, slots=True)
class Rule:
    """A thin horizontal line across the text width."""

    space_before: float = 4
    color: Color = ACCENT


Block = Text | Rule


def _escape(text: str) -> bytes:
    raw = text.encode("cp1252")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _rgb(color: Color) -> bytes:
    return " ".join(f"{c:.3f}" for c in color).encode()


def _wrap(block: Text) -> list[Text]:
    """The block as one or more lines that fit the text width (continuations indented)."""
    width = PAGE_WIDTH - 2 * MARGIN - block.indent
    chars = max(20, int(width / (block.size * _CHAR_WIDTH)))
    parts = textwrap.wrap(block.text, chars, subsequent_indent="  ") or [""]
    first, *rest = parts
    return [Text(first, block.size, block.font, block.color, block.space_before, block.indent)] + [
        Text(part, block.size, block.font, block.color, 0, block.indent) for part in rest
    ]


def _pages(blocks: Sequence[Block], footer: str) -> list[bytes]:
    """One content stream per page."""
    pages: list[list[bytes]] = [[]]
    y: float = PAGE_HEIGHT - MARGIN
    for block in blocks:
        lines: Sequence[Block] = _wrap(block) if isinstance(block, Text) else [block]
        for line in lines:
            height = line.space_before + (line.size * 1.35 if isinstance(line, Text) else 6)
            if y - height < FOOTER_Y + 24:
                pages.append([])
                y = PAGE_HEIGHT - MARGIN
            y -= height
            if isinstance(line, Text):
                name, _ = _FONTS[line.font]
                pages[-1].append(
                    b"BT /%s %.1f Tf %s rg 1 0 0 1 %.1f %.1f Tm (%s) Tj ET"
                    % (
                        name.encode(),
                        line.size,
                        _rgb(line.color),
                        MARGIN + line.indent,
                        y,
                        _escape(line.text),
                    )
                )
            else:
                pages[-1].append(
                    b"%s RG 0.8 w %d %.1f m %d %.1f l S"
                    % (_rgb(line.color), MARGIN, y + 3, PAGE_WIDTH - MARGIN, y + 3)
                )
    footer_op = b"BT /F3 7.5 Tf %s rg 1 0 0 1 %d %d Tm (%s) Tj ET" % (
        _rgb(GREY),
        MARGIN,
        FOOTER_Y,
        _escape(footer),
    )
    return [b"\n".join([*ops, footer_op]) for ops in pages]


def render(blocks: Sequence[Block], *, title: str, footer: str) -> bytes:
    """A PDF of ``blocks`` (one or more pages), with ``title`` in its document information."""
    streams = _pages(blocks, footer)
    n_pages = len(streams)
    # Objects: 1 catalog, 2 pages, 3-5 fonts, 6 info, then a page and its contents per page.
    first_page = 7
    kids = " ".join(f"{first_page + 2 * i} 0 R" for i in range(n_pages))
    fonts = " ".join(f"/{name} {3 + i} 0 R" for i, (name, _) in enumerate(_FONTS.values()))
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode(),
        *(
            f"<< /Type /Font /Subtype /Type1 /BaseFont /{base} /Encoding /WinAnsiEncoding >>".encode()
            for _, base in _FONTS.values()
        ),
        b"<< /Title (%s) /Producer (HireFlow AI demo data) >>" % _escape(title),
    ]
    for i, stream in enumerate(streams):
        contents = first_page + 2 * i + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
            f"/Resources << /Font << {fonts} >> >> /Contents {contents} 0 R >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R /Info 6 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)
