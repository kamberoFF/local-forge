import logging
from binascii import Error as Base64Error
from contextvars import ContextVar
from functools import cache
from hashlib import sha256
from time import monotonic
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    File,
    Form,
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
from pydantic import BeforeValidator, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from document_cursor import DocumentCursor
from document_index_store import IndexRetryConflict
from document_lifecycle import DocumentLifecycle, DocumentTransition, LifecycleService
from document_metrics import DocumentMetrics, UploadOutcome
from document_models import (
    DocumentDeletionPending,
    DocumentPage,
    DocumentRead,
    DocumentSummary,
    ExtractedDocument,
    ExtractedPage,
    FailedDocumentStatus,
    LibraryReadiness,
    PdfLimits,
    ReplayRequest,
    UploadAttempt,
)
from document_preview import (
    PageTextRange,
    PreviewExtractionUnavailable,
    PreviewNotFound,
    read_document_page_text,
    render_document_page,
)
from document_settings import DatabaseSettings, DocumentSettings, IngestionSettings
from document_storage import DocumentStorage, DocumentStorageError
from document_store import (
    DeletionConflict,
    DocumentStore,
    ReplayConflict,
    UploadClosed,
    UploadConflict,
)
from documents import PDF_MULTIPART_OVERHEAD_BYTES, read_pdf_upload
from pdf_runner import PdfRunnerError, PdfRunnerUnavailable

_logger = logging.getLogger(__name__)
_replay_metrics: ContextVar[DocumentMetrics | None] = ContextVar(
    "_replay_metrics", default=None
)


def _observe_transition(transition: DocumentTransition) -> None:
    metrics = _replay_metrics.get()
    if metrics is not None:
        metrics.observe_transition(transition)


_lifecycle = DocumentLifecycle(
    LifecycleService.API, observe_transition=_observe_transition
)


@cache
def get_document_store() -> DocumentStore:
    return DocumentStore(DatabaseSettings(), lifecycle=_lifecycle)


def _request_metrics(request: Request) -> DocumentMetrics | None:
    return getattr(request.state, "document_metrics", None)


@cache
def get_document_storage() -> DocumentStorage:
    return DocumentStorage(IngestionSettings())


def _service_unavailable(exc: Exception) -> HTTPException:
    _logger.warning("Document service unavailable (%s).", type(exc).__name__)
    return HTTPException(status_code=503, detail="Document services are unavailable.")


class _NoStoreRoute(APIRoute):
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


def _validate_page_number(value: str) -> str:
    if not value.isascii() or not value.isdecimal():
        raise ValueError("Expected a positive integer page number.")
    return value


_PageNumber = Annotated[int, BeforeValidator(_validate_page_number), Path(ge=1)]


def _preview_range(request: Request) -> PageTextRange | None:
    offsets = []
    for name in ("start", "end"):
        values = request.query_params.getlist(name)
        if len(values) != 1:
            return None
        value = values[0]
        if len(value) > 16 or not value.isascii() or not value.isdecimal():
            return None
        offsets.append(int(value))
    start, end = offsets
    if 0 <= start < end <= 2**53 - 1:
        return PageTextRange(start, end)
    return None


def _require_same_origin(request: Request) -> None:
    origins = request.headers.getlist("origin")
    if origins:
        scheme = request.url.scheme
        default_port = ":443" if scheme == "https" else ":80"
        host = request.url.netloc.lower().removesuffix(default_port)
        if origins != [f"{scheme}://{host}"]:
            raise HTTPException(
                status_code=403, detail="Document deletion requires the same origin."
            )


def _confirm_original(
    store: DocumentStore,
    storage: DocumentStorage,
    document_id: UUID,
    data: bytes,
    *,
    recoverable: bool,
) -> DocumentSummary:
    if not recoverable:
        storage.save(document_id, data)
        return store.confirm_upload(document_id)

    def ensure_original() -> None:
        if not storage.has_original(document_id, len(data)):
            storage.save(document_id, data)

    return store.confirm_upload(document_id, ensure_original=ensure_original)


def create_ingestion_router(settings: DocumentSettings) -> APIRouter:
    router = APIRouter(prefix="/api/documents")
    max_upload_bytes = settings.limits.max_upload_bytes

    @router.get("/upload-limits")
    def upload_limits(response: Response) -> PdfLimits:
        response.headers["Cache-Control"] = "no-store"
        return settings.limits

    @router.post(
        "",
        status_code=202,
        max_body_size=max_upload_bytes + PDF_MULTIPART_OVERHEAD_BYTES,
        form_limits={"max_files": 1, "max_fields": 1},
        responses={
            409: {"description": "Upload ID reused with a different payload"},
            410: {"description": "Upload attempt was deleted"},
        },
    )
    def upload_document(
        file: Annotated[UploadFile, File()],
        response: Response,
        request: Request,
        upload_id: Annotated[UUID | None, Form()] = None,
    ) -> DocumentSummary:
        started_at = monotonic()
        metrics = _request_metrics(request)
        outcome: UploadOutcome = "unavailable"
        reserved = False
        try:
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
            store = get_document_store()
            storage = get_document_storage()
            reservation = store.reserve_upload(
                document_id,
                file.filename,
                len(data),
                upload_id=upload_id,
                content_sha256=sha256(data).hexdigest() if upload_id else None,
            )
            reserved = True
            document_id = reservation.document_id
            summary = reservation.summary
            if summary is None:
                summary = _confirm_original(
                    store, storage, document_id, data, recoverable=upload_id is not None
                )
            response.headers["Location"] = f"/api/documents/{document_id}"
            outcome = "accepted"
            return summary
        except UploadConflict as exc:
            outcome = "rejected"
            raise HTTPException(
                status_code=409,
                detail="This upload ID was already used for a different file.",
            ) from exc
        except UploadClosed as exc:
            outcome = "rejected"
            raise HTTPException(
                status_code=410,
                detail="This upload attempt was deleted.",
            ) from exc
        except HTTPException:
            outcome = "rejected"
            raise
        except (SQLAlchemyError, ValidationError, DocumentStorageError) as exc:
            if reserved:
                _lifecycle.upload_unavailable(document_id)
            raise _service_unavailable(exc) from exc
        finally:
            if metrics is not None:
                try:
                    metrics.record_upload(outcome, monotonic() - started_at)
                except Exception:
                    _logger.warning("Upload duration metric unavailable.")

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
        route_class_override=_NoStoreRoute,
    )

    def library_readiness() -> LibraryReadiness:
        try:
            return get_document_store().library_readiness()
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc

    router.add_api_route(
        "/readiness",
        library_readiness,
        methods=["GET"],
        route_class_override=_NoStoreRoute,
    )

    def upload_status(upload_id: UUID) -> UploadAttempt:
        try:
            return get_document_store().upload_status(upload_id)
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc

    router.add_api_route(
        "/uploads/{upload_id}",
        upload_status,
        methods=["GET"],
        route_class_override=_NoStoreRoute,
    )

    def document_status(
        document_id: UUID,
    ) -> FailedDocumentStatus | DocumentRead:
        try:
            summary = get_document_store().get(document_id)
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc
        if summary is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        return summary

    router.add_api_route(
        "/{document_id}",
        document_status,
        methods=["GET"],
        route_class_override=_NoStoreRoute,
    )

    def retry_index(
        document_id: UUID, retry: ReplayRequest, request: Request
    ) -> DocumentRead:
        _require_same_origin(request)
        try:
            summary = get_document_store().retry_index(document_id, retry.failure_token)
        except IndexRetryConflict as exc:
            raise HTTPException(
                status_code=409,
                detail="This failure is no longer eligible for indexing retry.",
            ) from exc
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc
        if summary is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        return summary

    router.add_api_route(
        "/{document_id}/retry-index",
        retry_index,
        methods=["POST"],
        status_code=202,
        route_class_override=_NoStoreRoute,
    )

    @router.delete(
        "/{document_id}",
        status_code=202,
        responses={
            204: {"description": "Document absent and original cleanup complete"},
            403: {"description": "Foreign browser origin"},
            409: {"description": "Upload awaiting confirmation"},
            503: {"description": "Document services unavailable"},
        },
    )
    def delete_document(document_id: UUID, request: Request) -> Response:
        _require_same_origin(request)
        try:
            pending = get_document_store().delete(document_id)
        except DeletionConflict as exc:
            raise HTTPException(
                status_code=409, detail="Document upload is awaiting confirmation."
            ) from exc
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc
        if pending:
            return Response(
                status_code=202,
                headers={"Location": f"/api/documents/{document_id}/deletion"},
            )
        return Response(status_code=204)

    def document_deletion_status(
        document_id: UUID,
    ) -> DocumentDeletionPending | Response:
        try:
            pending = get_document_store().deletion_pending(document_id)
        except DeletionConflict as exc:
            raise HTTPException(
                status_code=409, detail="Document still exists."
            ) from exc
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc
        if pending:
            return DocumentDeletionPending(status="pending")
        return Response(status_code=204)

    router.add_api_route(
        "/{document_id}/deletion",
        document_deletion_status,
        methods=["GET"],
        response_model=DocumentDeletionPending,
        responses={
            204: {"description": "Document absent and original cleanup complete"},
            409: {"description": "Document still exists"},
            503: {"description": "Document services unavailable"},
        },
        route_class_override=_NoStoreRoute,
    )

    @router.post("/{document_id}/replay", status_code=202)
    def replay_document(
        document_id: UUID, replay: ReplayRequest, response: Response, request: Request
    ) -> DocumentSummary:
        try:
            with _replay_metrics.set(_request_metrics(request)):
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

    router.add_api_route(
        "/{document_id}/extraction",
        document_extraction,
        methods=["GET"],
        route_class_override=_NoStoreRoute,
    )

    def page_text(document_id: UUID, page_number: _PageNumber) -> ExtractedPage:
        try:
            return read_document_page_text(
                document_id, page_number, store=get_document_store()
            )
        except PreviewNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PreviewExtractionUnavailable as exc:
            raise HTTPException(
                status_code=409, detail="Extraction is unavailable."
            ) from exc
        except (ValidationError, SQLAlchemyError) as exc:
            raise _service_unavailable(exc) from exc

    router.add_api_route(
        "/{document_id}/pages/{page_number}/text",
        page_text,
        methods=["GET"],
        route_class_override=_NoStoreRoute,
    )

    @router.get(
        "/{document_id}/pages/{page_number}/preview",
        responses={200: {"content": {"image/png": {}}}},
        response_class=Response,
    )
    def page_preview(
        document_id: UUID,
        page_number: _PageNumber,
        request: Request,
    ) -> Response:
        try:
            preview = render_document_page(
                document_id,
                page_number,
                store=get_document_store(),
                get_storage=get_document_storage,
                max_upload_bytes=max_upload_bytes,
                timeout_seconds=settings.extraction_timeout_seconds,
                text_range=_preview_range(request),
            )
        except PreviewNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PreviewExtractionUnavailable as exc:
            raise HTTPException(
                status_code=409, detail="Extraction is unavailable."
            ) from exc
        except (
            ValidationError,
            SQLAlchemyError,
            DocumentStorageError,
            PdfRunnerError,
            PdfRunnerUnavailable,
        ) as exc:
            raise _service_unavailable(exc) from exc
        headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
        if preview.highlight_applied is not None:
            headers["X-PDF-Highlight"] = (
                "applied" if preview.highlight_applied else "unavailable"
            )
        return Response(preview.png, media_type="image/png", headers=headers)

    return router
