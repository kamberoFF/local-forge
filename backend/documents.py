import logging
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, File, HTTPException, UploadFile

from document_models import (
    ExtractedDocument,
    PdfErrorCode,
    PdfExtractionError,
)
from document_settings import DocumentSettings as DocumentSettings
from pdf_runner import PdfRunnerError, PdfRunnerUnavailable, run_pdf_extraction

PDF_MULTIPART_OVERHEAD_BYTES = 64 * 1024
_UPLOAD_TOO_LARGE = "The PDF exceeds the upload size limit."
_PDF_ERRORS = {
    PdfErrorCode.EMPTY: (422, "The PDF is empty."),
    PdfErrorCode.NON_PDF: (415, "The uploaded file must be a PDF."),
    PdfErrorCode.INVALID: (422, "The PDF is malformed or unreadable."),
    PdfErrorCode.PASSWORD_REQUIRED: (422, "The PDF requires a password."),
    PdfErrorCode.UPLOAD_TOO_LARGE: (413, _UPLOAD_TOO_LARGE),
    PdfErrorCode.TOO_MANY_PAGES: (422, "The PDF exceeds the page limit."),
    PdfErrorCode.OUTPUT_TOO_LARGE: (
        422,
        "The extracted content exceeds the size limit.",
    ),
}
_logger = logging.getLogger(__name__)


def read_pdf_upload(file: UploadFile, max_upload_bytes: int) -> bytes:
    if file.size is not None and file.size > max_upload_bytes:
        raise HTTPException(status_code=413, detail=_UPLOAD_TOO_LARGE)
    data = file.file.read(max_upload_bytes + 1)
    if len(data) > max_upload_bytes:
        raise HTTPException(status_code=413, detail=_UPLOAD_TOO_LARGE)
    return data


def create_documents_router(settings: DocumentSettings) -> APIRouter:
    router = APIRouter()
    max_upload_bytes = settings.limits.max_upload_bytes

    @router.post(
        "/api/documents/extract",
        max_body_size=max_upload_bytes + PDF_MULTIPART_OVERHEAD_BYTES,
        form_limits={"max_files": 1, "max_fields": 0},
        responses={
            400: {"description": "Invalid multipart upload"},
            413: {"description": "Upload exceeds the size limit"},
            415: {"description": "The uploaded file is not a PDF"},
            422: {
                "description": "Missing file, unreadable PDF, or extraction limit exceeded"
            },
            503: {"description": "PDF extraction is busy or timed out"},
        },
    )
    def extract_document(file: Annotated[UploadFile, File()]) -> ExtractedDocument:
        data = read_pdf_upload(file, max_upload_bytes)

        try:
            return run_pdf_extraction(
                data,
                document_id=uuid4(),
                filename=file.filename,
                limits=settings.limits,
                timeout_seconds=settings.extraction_timeout_seconds,
            )
        except PdfExtractionError as exc:
            status, detail = _PDF_ERRORS[exc.code]
            raise HTTPException(status_code=status, detail=detail) from exc
        except PdfRunnerUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except PdfRunnerError as exc:
            _logger.error("PDF extraction subprocess failed.")
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    return router
