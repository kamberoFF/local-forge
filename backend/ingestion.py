import logging
from binascii import Error as Base64Error
from functools import cache
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    File,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from document_cursor import DocumentCursor
from document_models import (
    DocumentPage,
    DocumentSummary,
    ExtractedDocument,
    FailedDocumentStatus,
    ProcessingStatus,
    ReplayRequest,
)
from document_settings import DatabaseSettings, DocumentSettings, IngestionSettings
from document_storage import DocumentStorage, DocumentStorageError
from document_store import DocumentStore, ReplayConflict
from documents import PDF_MULTIPART_OVERHEAD_BYTES, read_pdf_upload
from pdf_preview import run_pdf_preview
from pdf_runner import PdfRunnerError, PdfRunnerUnavailable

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


class _UncachedCollectionRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def no_store(request: Request) -> Response:
            try:
                response = await handle(request)
            except RequestValidationError as exc:
                response = await request_validation_exception_handler(request, exc)
            except HTTPException as exc:
                response = await http_exception_handler(request, exc)
            response.headers["Cache-Control"] = "no-store"
            return response

        return no_store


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

    def list_documents(
        limit: Annotated[int, Query(ge=1, le=100)] = 25,
        cursor: Annotated[
            str | None, Query(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_-]+$")
        ] = None,
    ) -> DocumentPage:
        try:
            after = DocumentCursor.decode(cursor) if cursor is not None else None
        except (Base64Error, ValidationError) as exc:
            raise HTTPException(
                status_code=422, detail="Invalid document cursor."
            ) from exc
        try:
            return get_document_store().list_documents(limit, after)
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc

    router.add_api_route(
        "",
        list_documents,
        methods=["GET"],
        route_class_override=_UncachedCollectionRoute,
    )

    @router.get("/{document_id}")
    def document_status(
        document_id: UUID, response: Response
    ) -> FailedDocumentStatus | DocumentSummary:
        try:
            summary = get_document_store().get(document_id)
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc
        if summary is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        response.headers["Cache-Control"] = "no-store"
        return summary

    @router.post("/{document_id}/replay", status_code=202)
    def replay_document(
        document_id: UUID, replay: ReplayRequest, response: Response
    ) -> DocumentSummary:
        try:
            summary = get_document_store().replay(document_id, replay.failure_token)
        except ReplayConflict as exc:
            raise HTTPException(
                status_code=409, detail="This failure is no longer eligible for replay."
            ) from exc
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc
        if summary is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        response.headers["Location"] = f"/api/documents/{document_id}"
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

    @router.get(
        "/{document_id}/pages/{page_number}/preview",
        responses={200: {"content": {"image/png": {}}}},
        response_class=Response,
    )
    def page_preview(
        document_id: UUID, page_number: Annotated[int, Path(ge=1)]
    ) -> Response:
        try:
            document = get_document_store().get_confirmed(document_id)
            if document is None:
                raise HTTPException(status_code=404, detail="Document not found.")
            if (
                document.status != ProcessingStatus.COMPLETED
                or document.page_count is None
            ):
                raise HTTPException(
                    status_code=409, detail="Extraction is unavailable."
                )
            if page_number > document.page_count:
                raise HTTPException(status_code=404, detail="Page not found.")
            if not 0 < document.byte_size <= max_upload_bytes:
                raise DocumentStorageError(
                    "Stored PDF size is outside the upload limit."
                )
            original = get_document_storage().load(document_id, document.byte_size)
            png = run_pdf_preview(
                original,
                page_number=page_number,
                max_upload_bytes=max_upload_bytes,
                timeout_seconds=settings.extraction_timeout_seconds,
            )
        except (
            ValidationError,
            SQLAlchemyError,
            DocumentStorageError,
            PdfRunnerError,
            PdfRunnerUnavailable,
        ) as exc:
            raise _service_unavailable(exc) from exc
        return Response(
            png,
            media_type="image/png",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    return router
