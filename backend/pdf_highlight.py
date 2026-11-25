from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from typing import NotRequired, TypedDict

import pymupdf

type _Bounds = tuple[float, float, float, float]
type _LineId = tuple[int, int]
type _ExtractedWord = tuple[float, float, float, float, str, int, int, int]


@dataclass(frozen=True, slots=True)
class _Word:
    bounds: _Bounds
    text: str
    line_id: _LineId
    index_on_line: int


class _Glyph(TypedDict):
    c: str
    bbox: _Bounds


class _Span(TypedDict):
    chars: list[_Glyph]


class _Line(TypedDict):
    dir: tuple[float, float]
    spans: list[_Span]


class _Block(TypedDict):
    number: int
    lines: NotRequired[list[_Line]]


class _RawPage(TypedDict):
    blocks: list[_Block]


def mark_pdf_page(
    page: pymupdf.Page, *, start: int, end: int, text_digest: str
) -> bool:
    text_page = page.get_textpage(flags=pymupdf.TEXTFLAGS_TEXT)
    text = page.get_text("text", sort=True, textpage=text_page)
    if (
        not 0 <= start < end <= len(text)
        or sha256(text.encode("utf-8")).hexdigest() != text_digest
    ):
        return False

    extracted: list[_ExtractedWord] = page.get_text(
        "words", sort=True, textpage=text_page
    )
    words = [
        _Word((x0, y0, x1, y1), content, (block, line), index)
        for x0, y0, x1, y1, content, block, line, index in extracted
    ]
    if not words or not _has_stable_reading_order(words):
        return False

    # PyMuPDF inserts spacing to reproduce the page layout. Align the remaining
    # characters in reading order so identical words at different offsets stay distinct.
    if "".join(word.text for word in words) != "".join(text.split()):
        return False
    first = len("".join(text[:start].split()))
    last = first + len("".join(text[start:end].split()))
    if first == last:
        return False

    selected: list[tuple[_Word, int, int]] = []
    offset = 0
    for word in words:
        next_offset = offset + len(word.text)
        if offset >= last:
            break
        if first < next_offset:
            selected.append((word, max(first - offset, 0), last - offset))
        offset = next_offset

    raw_page: _RawPage = text_page.extractRAWDICT()
    lines = {
        (block["number"], index): line
        for block in raw_page["blocks"]
        for index, line in enumerate(block.get("lines", ()))
    }
    words_by_line: dict[_LineId, list[list[_Glyph]]] = {}
    boxes: list[pymupdf.Rect] = []
    for word, first_char, last_char in selected:
        line_id = word.line_id
        if line_id not in words_by_line:
            line = lines.get(line_id)
            if line is None or line["dir"] != (1.0, 0.0):
                return False
            words_by_line[line_id] = _word_glyphs(line)
        line_words = words_by_line[line_id]
        if word.index_on_line >= len(line_words):
            return False
        glyphs = line_words[word.index_on_line]
        word_box = pymupdf.Rect(word.bounds)
        if "".join(glyph["c"] for glyph in glyphs) != word.text:
            return False
        bounds = pymupdf.EMPTY_RECT()
        for glyph in glyphs[first_char:last_char]:
            rect = pymupdf.Rect(glyph["bbox"])
            if (
                len(glyph["c"]) != 1
                or rect.is_empty
                or not all(isfinite(coordinate) for coordinate in rect)
                or not word_box.contains(rect)
            ):
                return False
            bounds |= rect
        if bounds.is_empty or not page.rect.intersects(bounds * page.rotation_matrix):
            return False
        boxes.append(bounds)

    # On rotated pages PyMuPDF's drawing transform omits the crop origin.
    # Draw in the unrotated crop space, then restore rotation for both layers.
    rotation = page.rotation
    if rotation:
        page.set_rotation(0)
    try:
        shape = page.new_shape()
        for box in boxes:
            shape.draw_rect(box)
        shape.finish(color=None, fill=(1, 0.78, 0), fill_opacity=0.32)
        shape.commit()
    finally:
        if rotation:
            page.set_rotation(rotation)
    return True


def _has_stable_reading_order(words: list[_Word]) -> bool:
    # The sorted text extractor regroups sorted words into lines by their top
    # or bottom edge within three points, then orders the lines by bottom edge.
    # Require that this regrouping leaves the order intact and words do not overlap.
    previous = line = pymupdf.Rect(words[0].bounds)
    previous_bottom = -float("inf")
    for word in words[1:]:
        rect = pymupdf.Rect(word.bounds)
        if abs(rect.y0 - line.y0) <= 3 or abs(rect.y1 - line.y1) <= 3:
            if rect.x0 < previous.x1:
                return False
            line |= rect
        else:
            if line.y1 < previous_bottom:
                return False
            previous_bottom = line.y1
            line = rect
        previous = rect
    return line.y1 >= previous_bottom


def _word_glyphs(line: _Line) -> list[list[_Glyph]]:
    words: list[list[_Glyph]] = []
    glyphs: list[_Glyph] = []
    for span in line["spans"]:
        for glyph in span["chars"]:
            if glyph["c"].isspace():
                if glyphs:
                    words.append(glyphs)
                    glyphs = []
            else:
                glyphs.append(glyph)
    if glyphs:
        words.append(glyphs)
    return words
