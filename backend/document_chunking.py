from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid5

from document_models import ExtractedDocument

CHUNKING_REVISION = 1
MAX_CHUNK_BYTES = 768
_CHUNK_NAMESPACE = UUID("735d6c22-f6c5-4e3b-887a-5a29a5b2739d")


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
            chunk_text = text[start:end]
            if chunk_text.isspace():
                continue

            name = f"{CHUNKING_REVISION}:{document.document_id}:{page.page_number}:{start}:{end}"
            chunks.append(
                DocumentChunk(
                    chunk_id=uuid5(_CHUNK_NAMESPACE, name),
                    document_id=document.document_id,
                    page_number=page.page_number,
                    text=chunk_text,
                    start=start,
                    end=end,
                )
            )
    return chunks


def _page_windows(text: str) -> Iterator[tuple[int, int]]:
    start = 0
    while start < len(text):
        end = start
        byte_count = 0
        whitespace_end = start
        whitespace_bytes = 0
        while end < len(text):
            character = text[end]
            next_byte_count = byte_count + len(character.encode("utf-8"))
            if next_byte_count > MAX_CHUNK_BYTES:
                break
            byte_count = next_byte_count
            end += 1
            if character.isspace():
                whitespace_end = end
                whitespace_bytes = byte_count

        if end < len(text) and whitespace_bytes * 2 >= byte_count:
            end = whitespace_end
        yield start, end
        start = end
