import re
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid5

from document_models import ExtractedDocument
from document_text_boundaries import LIST_START, PARAGRAPH_BREAK, SENTENCE_END

CHUNKING_REVISION = 2
MAX_CHUNK_BYTES = 768
_CHUNK_NAMESPACE = UUID("735d6c22-f6c5-4e3b-887a-5a29a5b2739d")
_LINE_BREAK = re.compile(r"\r?\n")
_WHITESPACE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class DocumentChunk:
    """A saved page slice with zero-based, half-open code-point offsets.

    The text replaces any source NUL with U+FFFD.
    """

    chunk_id: UUID
    document_id: UUID
    page_number: int
    text: str
    start: int
    end: int


def chunk_document(document: ExtractedDocument) -> list[DocumentChunk]:
    """Return chunks in source order with code-point offsets into each saved page."""
    chunks: list[DocumentChunk] = []
    for page in document.pages:
        text = page.text.replace("\x00", "\ufffd")
        for start, end in _page_windows(text):
            name = f"{CHUNKING_REVISION}:{document.document_id}:{page.page_number}:{start}:{end}"
            chunks.append(
                DocumentChunk(
                    chunk_id=uuid5(_CHUNK_NAMESPACE, name),
                    document_id=document.document_id,
                    page_number=page.page_number,
                    text=text[start:end],
                    start=start,
                    end=end,
                )
            )
    return chunks


def _page_windows(text: str) -> Iterator[tuple[int, int]]:
    text = text.rstrip()
    start = 0
    while start < len(text):
        while text[start].isspace():
            start += 1

        end = start
        byte_count = 0
        while end < len(text):
            byte_count += len(text[end].encode("utf-8"))
            if byte_count > MAX_CHUNK_BYTES:
                break
            end += 1

        if end < len(text):
            end = _preferred_end(text, start, end)
        yield start, start + len(text[start:end].rstrip())
        start = end


def _preferred_end(text: str, start: int, limit: int) -> int:
    # Inspect the separator starting at the byte limit, including a CRLF pair.
    lookahead = limit + 2
    for pattern in (PARAGRAPH_BREAK, _LINE_BREAK):
        boundary = max(
            (
                match.start()
                for match in pattern.finditer(text, start, lookahead)
                if match.start() <= limit
            ),
            default=start,
        )
        if boundary > start:
            return boundary

    marker = LIST_START.match(text, start, lookahead)
    body_start = marker.end() if marker else start
    sentence_end = max(
        (
            match.end()
            for match in SENTENCE_END.finditer(text, body_start, lookahead)
            if match.end() <= limit
        ),
        default=start,
    )
    if sentence_end > start:
        return sentence_end

    return max(
        (
            match.start()
            for match in _WHITESPACE.finditer(text, start, lookahead)
            if match.start() <= limit
        ),
        default=limit,
    )
