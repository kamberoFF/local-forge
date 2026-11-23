from collections.abc import Callable
from uuid import UUID

from document_models import ProcessingStatus
from document_storage import DocumentStorage, DocumentStorageError
from document_store import DocumentStore
from pdf_preview import run_pdf_preview


class PreviewNotFound(Exception):
    pass


class PreviewExtractionUnavailable(Exception):
    pass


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
    if document.status != ProcessingStatus.COMPLETED or document.page_count is None:
        raise PreviewExtractionUnavailable
    if page_number > document.page_count:
        raise PreviewNotFound("Page not found.")
    if not 0 < document.byte_size <= max_upload_bytes:
        raise DocumentStorageError("Stored PDF size is outside the upload limit.")

    original = get_storage().load(document_id, document.byte_size)
    return run_pdf_preview(
        original,
        page_number=page_number,
        max_upload_bytes=max_upload_bytes,
        timeout_seconds=timeout_seconds,
    )
