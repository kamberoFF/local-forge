from uuid import UUID

import pymupdf

from document_models import (
    ExtractedDocument,
    ExtractedPage,
    PdfErrorCode,
    PdfExtractionError,
    PdfLimits,
    PdfMetadata,
)


def extract_pdf(
    data: bytes, *, document_id: UUID, filename: str | None, limits: PdfLimits
) -> ExtractedDocument:
    """Extract one PDF in a single process, without storage or HTTP dependencies."""
    if len(data) > limits.max_upload_bytes:
        raise PdfExtractionError(PdfErrorCode.UPLOAD_TOO_LARGE)
    if not data:
        raise PdfExtractionError(PdfErrorCode.EMPTY)
    if not data.startswith(b"%PDF-"):
        raise PdfExtractionError(PdfErrorCode.NON_PDF)

    try:
        with pymupdf.open(stream=data) as pdf:
            if not pdf.is_pdf:
                raise PdfExtractionError(PdfErrorCode.NON_PDF)
            if pdf.needs_pass:
                raise PdfExtractionError(PdfErrorCode.PASSWORD_REQUIRED)
            if pdf.is_repaired or pdf.page_count == 0:
                raise PdfExtractionError(PdfErrorCode.INVALID)
            if pdf.page_count > limits.max_pages:
                raise PdfExtractionError(PdfErrorCode.TOO_MANY_PAGES)

            raw_metadata = {
                key: value or None for key, value in (pdf.metadata or {}).items()
            }
            output_bytes = sum(
                len(value.encode("utf-8")) for value in raw_metadata.values() if value
            ) + len((filename or "").encode("utf-8"))
            if output_bytes > limits.max_output_text_bytes:
                raise PdfExtractionError(PdfErrorCode.OUTPUT_TOO_LARGE)

            pages = []
            for page_number, page in enumerate(pdf, start=1):
                content = page.get_text("text", sort=True)
                output_bytes += len(content.encode("utf-8"))
                if output_bytes > limits.max_output_text_bytes:
                    raise PdfExtractionError(PdfErrorCode.OUTPUT_TOO_LARGE)
                pages.append(ExtractedPage(page_number=page_number, text=content))
    except (pymupdf.FileDataError, pymupdf.mupdf.FzErrorBase) as exc:
        raise PdfExtractionError(PdfErrorCode.INVALID) from exc

    return ExtractedDocument(
        document_id=document_id,
        filename=filename,
        byte_size=len(data),
        metadata=PdfMetadata.model_validate(raw_metadata),
        pages=tuple(pages),
    )
