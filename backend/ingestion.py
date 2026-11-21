import logging
from functools import cache
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, File, HTTPException, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from document_models import DocumentSummary, ExtractedDocument
from document_settings import DatabaseSettings, DocumentSettings, IngestionSettings
from document_storage import DocumentStorage, DocumentStorageError
from document_store import DocumentStore
from documents import PDF_MULTIPART_OVERHEAD_BYTES, read_pdf_upload

_logger = logging.getLogger(__name__)


@cache
def get_document_store() -> DocumentStore:
    return DocumentStore(DatabaseSettings())


@cache
def get_document_storage() -> DocumentStorage:
    return DocumentStorage(IngestionSettings())


def _service_unavailable(exc: Exception) -> HTTPException:
    _logger.warning("Document service unavailable (%s).", type(exc).__name__)
    return HTTPException(status_code=503, detail="Document services are unavailable.")


def create_ingestion_router(settings: DocumentSettings) -> APIRouter:
    router = APIRouter(prefix="/api/documents")
    max_upload_bytes = settings.limits.max_upload_bytes

    @router.post(
        "",
        status_code=202,
        max_body_size=max_upload_bytes + PDF_MULTIPART_OVERHEAD_BYTES,
        form_limits={"max_files": 1, "max_fields": 0},
    )
    def upload_document(
        file: Annotated[UploadFile, File()], response: Response
    ) -> DocumentSummary:
        data = read_pdf_upload(file, max_upload_bytes)
        if not data:
            raise HTTPException(status_code=422, detail="The PDF is empty.")
        if not data.startswith(b"%PDF-"):
            raise HTTPException(
                status_code=415, detail="The uploaded file must be a PDF."
            )
        if file.filename and "\0" in file.filename:
            raise HTTPException(status_code=422, detail="The filename is invalid.")

        document_id = uuid4()
        try:
            store = get_document_store()
            storage = get_document_storage()
            store.reserve_upload(document_id, file.filename, len(data))
            storage.save(document_id, data)
            summary = store.confirm_upload(document_id)
        except SQLAlchemyError as exc:
            _logger.warning("Upload %s could not be committed.", document_id)
            raise _service_unavailable(exc) from exc
        except (ValidationError, DocumentStorageError) as exc:
            raise _service_unavailable(exc) from exc

        response.headers["Location"] = f"/api/documents/{document_id}"
        return summary

    @router.get("/{document_id}")
    def document_status(document_id: UUID, response: Response) -> DocumentSummary:
        try:
            summary = get_document_store().get(document_id)
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc
        if summary is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        response.headers["Cache-Control"] = "no-store"
        return summary

    @router.get("/{document_id}/extraction")
    def document_extraction(document_id: UUID) -> ExtractedDocument:
        try:
            result = get_document_store().get_extraction(document_id)
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc
        if result is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        status, extraction = result
        if extraction is None:
            raise HTTPException(
                status_code=409, detail=f"Extraction is unavailable ({status})."
            )
        return extraction

    return router
