import asyncio
import sys
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
import pymupdf
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pdf_runner
from document_models import PdfErrorCode, PdfExtractionError, PdfLimits
from documents import DocumentSettings, create_documents_router
from main import app
from pdf_extraction import extract_pdf

_EXTRACT_PATH = "/api/documents/extract"


@pytest.fixture
def sample_pdf() -> bytes:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "First page")
        pdf.new_page()
        pdf.new_page().insert_text((72, 72), "Third page")
        pdf.set_metadata(
            {
                "title": "Résumé",
                "author": "Ada",
                "creationDate": "D:20261121",
                "modDate": "D:20261122",
            }
        )
        return pdf.tobytes()


@pytest.fixture
def locked_pdf() -> bytes:
    with pymupdf.open() as pdf:
        pdf.new_page()
        return pdf.tobytes(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="owner-password",
            user_pw="user-password",
        )


def test_extract_pdf_preserves_source_and_page_positions(sample_pdf: bytes):
    document_id = uuid4()
    result = extract_pdf(
        sample_pdf, document_id=document_id, filename="résumé.pdf", limits=PdfLimits()
    )

    assert result.document_id == document_id
    assert result.filename == "résumé.pdf"
    assert result.byte_size == len(sample_pdf)
    assert result.page_count == 3
    assert [(page.page_number, page.text.strip()) for page in result.pages] == [
        (1, "First page"),
        (2, ""),
        (3, "Third page"),
    ]
    assert result.metadata.title == "Résumé"
    assert result.metadata.author == "Ada"
    assert result.metadata.creation_date == "D:20261121"
    assert result.metadata.modification_date == "D:20261122"
    assert result.metadata.subject is None


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", PdfErrorCode.EMPTY),
        (b"not a PDF", PdfErrorCode.NON_PDF),
        (b"%PDF-1.7\ntruncated", PdfErrorCode.INVALID),
    ],
)
def test_extract_pdf_rejects_invalid_input(data: bytes, code: PdfErrorCode):
    with pytest.raises(PdfExtractionError) as caught:
        extract_pdf(
            data, document_id=uuid4(), filename="report.pdf", limits=PdfLimits()
        )

    assert caught.value.code is code


def test_extract_pdf_rejects_password_required(locked_pdf: bytes):
    with pytest.raises(PdfExtractionError) as caught:
        extract_pdf(locked_pdf, document_id=uuid4(), filename=None, limits=PdfLimits())

    assert caught.value.code is PdfErrorCode.PASSWORD_REQUIRED


@pytest.mark.parametrize(
    ("limits", "code"),
    [
        (PdfLimits(max_upload_bytes=1), PdfErrorCode.UPLOAD_TOO_LARGE),
        (PdfLimits(max_pages=2), PdfErrorCode.TOO_MANY_PAGES),
        (PdfLimits(max_output_text_bytes=45), PdfErrorCode.OUTPUT_TOO_LARGE),
    ],
)
def test_extract_pdf_checks_limits_for_direct_callers(
    sample_pdf: bytes, limits: PdfLimits, code: PdfErrorCode
):
    with pytest.raises(PdfExtractionError) as caught:
        extract_pdf(sample_pdf, document_id=uuid4(), filename=None, limits=limits)

    assert caught.value.code is code


def test_upload_returns_extracted_pdf_even_with_generic_file_labels(sample_pdf: bytes):
    with TestClient(app) as client:
        response = client.post(
            _EXTRACT_PATH,
            files={"file": ("résumé.bin", sample_pdf, "application/octet-stream")},
        )

    assert response.status_code == 200
    result = response.json()
    assert UUID(result["document_id"]).version == 4
    assert result["filename"] == "résumé.bin"
    assert result["byte_size"] == len(sample_pdf)
    assert result["page_count"] == 3
    assert [page["page_number"] for page in result["pages"]] == [1, 2, 3]
    assert "Third page" in result["pages"][2]["text"]
    assert result["metadata"]["title"] == "Résumé"
    assert result["metadata"]["creation_date"] == "D:20261121"


@pytest.mark.parametrize(
    ("data", "status", "message"),
    [
        (b"not a PDF", 415, "The uploaded file must be a PDF."),
        (b"", 422, "The PDF is empty."),
        (b"%PDF-1.7\ntruncated", 422, "The PDF is malformed or unreadable."),
    ],
)
def test_upload_maps_extraction_errors(data: bytes, status: int, message: str):
    with TestClient(app) as client:
        response = client.post(
            _EXTRACT_PATH, files={"file": ("report.pdf", data, "application/pdf")}
        )

    assert response.status_code == status
    assert response.json() == {"detail": message}


def test_upload_requires_one_file(sample_pdf: bytes):
    upload = ("file", ("report.pdf", sample_pdf, "application/pdf"))
    with TestClient(app) as client:
        missing = client.post(_EXTRACT_PATH)
        multiple = client.post(_EXTRACT_PATH, files=[upload, upload])

    assert missing.status_code == 422
    assert multiple.status_code == 400


def test_upload_enforces_exact_configured_file_limit(
    sample_pdf: bytes, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("DOCUMENTS_LIMITS__MAX_UPLOAD_BYTES", str(len(sample_pdf)))
    upload_app = FastAPI()
    upload_app.include_router(create_documents_router(DocumentSettings()))

    with TestClient(upload_app) as client:
        at_limit = client.post(
            _EXTRACT_PATH, files={"file": ("report.pdf", sample_pdf)}
        )
        above_limit = client.post(
            _EXTRACT_PATH, files={"file": ("report.pdf", sample_pdf + b" ")}
        )

    assert at_limit.status_code == 200
    assert above_limit.status_code == 413
    assert above_limit.json() == {"detail": "The PDF exceeds the upload size limit."}


def test_upload_caps_request_body_without_content_length():
    upload_app = FastAPI()
    upload_app.include_router(
        create_documents_router(DocumentSettings(limits=PdfLimits(max_upload_bytes=1)))
    )
    boundary = "upload-test"
    header = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="report.pdf"\r\n'
        "Content-Type: application/pdf\r\n\r\n"
    ).encode()

    async def body() -> AsyncIterator[bytes]:
        yield header
        yield b" " * (64 * 1024)
        pytest.fail("The server read past the request body limit")

    async def send_upload() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=upload_app), base_url="http://testserver"
        ) as client:
            request = client.build_request(
                "POST",
                _EXTRACT_PATH,
                headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                content=body(),
            )
            assert "content-length" not in request.headers
            return await client.send(request)

    assert asyncio.run(send_upload()).status_code == 413


def test_extract_recovers_after_subprocess_timeout(
    sample_pdf: bytes, monkeypatch: pytest.MonkeyPatch
):
    upload_app = FastAPI()
    upload_app.include_router(
        create_documents_router(DocumentSettings(extraction_timeout_seconds=0.25))
    )

    with monkeypatch.context() as patch, TestClient(upload_app) as client:
        patch.setattr(
            pdf_runner,
            "_COMMAND",
            (sys.executable, "-c", "import time; time.sleep(60)"),
        )
        timed_out = client.post(
            _EXTRACT_PATH, files={"file": ("report.pdf", sample_pdf)}
        )

    with TestClient(app) as client:
        next_upload = client.post(
            _EXTRACT_PATH, files={"file": ("report.pdf", sample_pdf)}
        )

    assert timed_out.status_code == 503
    assert timed_out.json() == {"detail": "PDF extraction timed out."}
    assert next_upload.status_code == 200
