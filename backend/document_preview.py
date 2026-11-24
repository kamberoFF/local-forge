from collections.abc import Callable
from uuid import UUID

from document_models import ExtractedPage, ProcessingStatus
from document_storage import DocumentStorage, DocumentStorageError
from document_store import DocumentStore
from pdf_preview import run_pdf_preview


class PreviewNotFound(Exception):
    pass


class PreviewExtractionUnavailable(Exception):
    pass


def _validate_page_availability(
    page_number: int, status: ProcessingStatus, page_count: int | None
) -> None:
    if status != ProcessingStatus.COMPLETED or page_count is None:
        raise PreviewExtractionUnavailable
    if not 1 <= page_number <= page_count:
        raise PreviewNotFound("Page not found.")


def read_document_page_text(
    document_id: UUID, page_number: int, *, store: DocumentStore
) -> ExtractedPage:
    saved = store.get_extraction(document_id, confirmed_only=True)
    if saved is None:
        raise PreviewNotFound("Document not found.")
    status, extraction = saved
    if extraction is None:
        raise PreviewExtractionUnavailable
    _validate_page_availability(page_number, status, extraction.page_count)
    return extraction.pages[page_number - 1]


def render_document_page(
    document_id: UUID,
    page_number: int,
    *,
    store: DocumentStore,
    get_storage: Callable[[], DocumentStorage],
    max_upload_bytes: int,
    timeout_seconds: float,
) -> bytes:
    document = store.get_confirmed(document_id)
    if document is None:
        raise PreviewNotFound("Document not found.")
    _validate_page_availability(page_number, document.status, document.page_count)
    if not 0 < document.byte_size <= max_upload_bytes:
        raise DocumentStorageError("Stored PDF size is outside the upload limit.")

    original = get_storage().load(document_id, document.byte_size)
    return run_pdf_preview(
        original,
        page_number=page_number,
        max_upload_bytes=max_upload_bytes,
        timeout_seconds=timeout_seconds,
    )
