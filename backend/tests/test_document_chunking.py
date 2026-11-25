from uuid import UUID

import pytest

from document_chunking import chunk_document
from document_models import ExtractedDocument, ExtractedPage, PdfMetadata


def extraction(*page_texts: str) -> ExtractedDocument:
    return ExtractedDocument(
        document_id=UUID("12345678-1234-5678-9abc-def012345678"),
        filename="sample.pdf",
        byte_size=100,
        metadata=PdfMetadata(),
        pages=tuple(
            ExtractedPage(page_number=number, text=text)
            for number, text in enumerate(page_texts, start=1)
        ),
    )


def test_repeated_passages_keep_distinct_stable_source_coordinates():
    passage = "one two " * 96
    document = extraction(passage * 2, "", passage)

    chunks = chunk_document(document)

    restored = ExtractedDocument.model_validate_json(document.model_dump_json())
    assert chunks == chunk_document(restored)
    assert [(chunk.page_number, chunk.start, chunk.end) for chunk in chunks] == [
        (1, 0, 767),
        (1, 768, 1535),
        (3, 0, 767),
    ]
    assert len({chunk.chunk_id for chunk in chunks}) == 3
    assert all(chunk.chunk_id.version == 5 for chunk in chunks)
    for chunk in chunks:
        page = document.pages[chunk.page_number - 1]
        assert chunk.document_id == document.document_id
        assert chunk.text == page.text[chunk.start : chunk.end]


@pytest.mark.parametrize(
    ("page_text", "coordinates"),
    [
        ("é" * 200 + "\u2003" + "界" * 130, [(0, 200), (201, 331)]),
        ("x" * 382 + " " + "x" * 382 + "😀", [(0, 382), (383, 766)]),
        ("a" * 100 + " " + "😀" * 200, [(0, 100), (101, 293), (293, 301)]),
        ("word " * 150 + "z" * 30, [(0, 749), (750, 780)]),
        ("x" * 766 + "\x00界", [(0, 766), (766, 768)]),
        ("\u2003" * 256 + " x\t\n", [(257, 258)]),
        ("x" * 768 + " y", [(0, 768), (769, 770)]),
    ],
    ids=[
        "unicode-whitespace",
        "trim-boundary-space",
        "early-word-break-before-overlong-token",
        "last-whitespace-before-limit",
        "nul-replacement-counts-toward-limit",
        "skip-leading-and-trailing-whitespace",
        "word-ends-at-byte-cap",
    ],
)
def test_chunk_windows_fit_utf8_limit_and_resolve_to_source(
    page_text: str, coordinates: list[tuple[int, int]]
):
    chunks = chunk_document(extraction("", page_text, "\n\t"))

    assert [(chunk.start, chunk.end) for chunk in chunks] == coordinates
    for chunk in chunks:
        assert chunk.page_number == 2
        assert chunk.text == page_text[chunk.start : chunk.end].replace(
            "\x00", "\ufffd"
        )
        assert len(chunk.text.encode("utf-8")) <= 768
        assert chunk.text == chunk.text.strip()
    assert "".join(c for chunk in chunks for c in chunk.text if not c.isspace()) == (
        "".join(c for c in page_text if not c.isspace()).replace("\x00", "\ufffd")
    )


@pytest.mark.parametrize(
    ("preferred", "remainder"),
    [
        ("First paragraph.\r\n \r\nLatest paragraph.", "\n\nA line\nA sentence. "),
        ("First line\nLast line", "\nA sentence. "),
        ("Summary", "\n1. First item. "),
        ("A sentence. Another sentence ends here!”", " More words "),
        ("An early whole word", " "),
        ("1. Introduce the first item", " "),
    ],
    ids=["paragraph", "line", "list", "sentence", "word", "list-marker"],
)
def test_highest_priority_boundary_wins_over_a_later_boundary(
    preferred: str, remainder: str
):
    chunks = chunk_document(extraction(f"\u2003{preferred}{remainder}{'x' * 760}"))

    assert chunks[0].text == preferred
    assert chunks[0].start == 1
    assert chunks[0].end == 1 + len(preferred)


def test_textless_documents_have_no_chunks():
    assert chunk_document(extraction("", "\t\n\u2003" * 400, "")) == []
