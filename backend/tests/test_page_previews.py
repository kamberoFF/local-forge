import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from struct import pack
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4
from zlib import crc32

import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from minio import Minio
from sqlalchemy import create_engine, update

import pdf_preview
from document_models import (
    DocumentSummary,
    ExtractedDocument,
    ExtractedPage,
    PdfMetadata,
    ProcessingStatus,
)
from document_schema import StoredDocument
from document_settings import IngestionSettings
from document_storage import DocumentStorageError
from ingestion import get_document_storage, get_document_store
from main import app, document_settings
from pdf_extraction import extract_pdf

_BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture
def original():
    with pymupdf.open() as pdf:
        for color in [(1, 0, 0), (0, 0, 1)]:
            page = pdf.new_page(width=120, height=180)
            page.draw_rect(page.rect, color=None, fill=color)
        pdf.new_page(width=120, height=180)
        return pdf.tobytes()


@pytest.fixture
def preview_url(monkeypatch, original):
    document_id = uuid4()
    document = DocumentSummary(
        document_id=document_id,
        filename="sample.pdf",
        byte_size=len(original),
        status=ProcessingStatus.COMPLETED,
        attempts=1,
        page_count=3,
        error_code=None,
    )
    store = SimpleNamespace(
        get_confirmed=lambda requested_id: (
            document if requested_id == document_id else None
        )
    )
    storage = SimpleNamespace(load=lambda _document_id, _byte_size: original)
    monkeypatch.setattr("ingestion.get_document_store", lambda: store)
    monkeypatch.setattr("ingestion.get_document_storage", lambda: storage)
    return f"/api/documents/{document_id}/pages"


def test_preview_renders_the_requested_original_page(preview_url):
    with TestClient(app) as client:
        for page, expected in enumerate(
            [(255, 0, 0), (0, 0, 255), (255, 255, 255)], start=1
        ):
            response = client.get(f"{preview_url}/{page}/preview")
            assert response.status_code == 200
            assert response.headers["content-type"] == "image/png"
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-content-type-options"] == "nosniff"
            raster = pymupdf.Pixmap(response.content)
            assert raster.pixel(raster.width // 2, raster.height // 2) == expected


@pytest.mark.parametrize("page", ["0", "-1", "one", "1.5", "1.0", "+1", "%201"])
def test_preview_rejects_invalid_page_parameters(preview_url, page):
    with TestClient(app) as client:
        assert client.get(f"{preview_url}/{page}/preview").status_code == 422


def test_preview_rejects_an_invalid_document_id():
    with TestClient(app) as client:
        response = client.get("/api/documents/invalid/pages/1/preview")
    assert response.status_code == 422


def test_page_text_returns_exact_saved_text_and_rejects_unavailable_pages(monkeypatch):
    document_id = uuid4()
    pending_id = uuid4()
    text = "😀 before\n<img src=x onerror=alert(1)>\n  trailing  \n"
    extraction = ExtractedDocument(
        document_id=document_id,
        filename="sample.pdf",
        byte_size=100,
        metadata=PdfMetadata(),
        pages=(
            ExtractedPage(page_number=1, text=""),
            ExtractedPage(page_number=2, text=text),
        ),
    )
    saved = {
        document_id: (ProcessingStatus.COMPLETED, extraction),
        pending_id: (ProcessingStatus.PENDING, None),
    }

    def get_extraction(requested_id, *, confirmed_only):
        assert confirmed_only
        return saved.get(requested_id)

    monkeypatch.setattr(
        "ingestion.get_document_store",
        lambda: SimpleNamespace(get_extraction=get_extraction),
    )
    with TestClient(app) as client:
        response = client.get(f"/api/documents/{document_id}/pages/2/text")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"page_number": 2, "text": text}

        for source, page, status in [
            (document_id, 3, 404),
            (uuid4(), 1, 404),
            (pending_id, 1, 409),
            (document_id, 0, 422),
            (document_id, "1.0", 422),
            ("invalid", 1, 422),
        ]:
            response = client.get(f"/api/documents/{source}/pages/{page}/text")
            assert response.status_code == status
            assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("fault", ["missing", "corrupt", "oversized geometry"])
def test_preview_fails_safely_for_unreadable_original(
    preview_url, monkeypatch, fault, caplog
):
    def load(_document_id, _byte_size):
        if fault == "missing":
            raise DocumentStorageError("private object and service details")
        if fault == "corrupt":
            return b"%PDF-1.7\ntruncated private original"
        with pymupdf.open() as pdf:
            pdf.new_page(width=40_000, height=100)
            return pdf.tobytes()

    monkeypatch.setattr(
        "ingestion.get_document_storage", lambda: SimpleNamespace(load=load)
    )
    with TestClient(app) as client:
        response = client.get(f"{preview_url}/1/preview")

    assert response.status_code == 503
    assert response.json() == {"detail": "Document services are unavailable."}
    assert "private" not in caplog.text


def test_preview_scales_large_page_to_fit_raster_cap(preview_url, monkeypatch):
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=1_400, height=2_800)
        page.draw_rect(page.rect, color=None, fill=(1, 0, 0))
        large_original = pdf.tobytes()
    monkeypatch.setattr(
        "ingestion.get_document_storage",
        lambda: SimpleNamespace(load=lambda _document_id, _byte_size: large_original),
    )
    with TestClient(app) as client:
        response = client.get(f"{preview_url}/1/preview")

    assert response.status_code == 200
    assert len(response.content) <= 8 * 1024 * 1024
    raster = pymupdf.Pixmap(response.content)
    assert (raster.width, raster.height) == (800, 1_600)
    assert raster.pixel(400, 800) == (255, 0, 0)


@pytest.mark.parametrize(
    "fault", ["non-PNG", "truncated", "invalid pixels", "raster cap", "byte cap"]
)
def test_preview_rejects_invalid_renderer_output(
    preview_url, monkeypatch, tmp_path, fault
):
    output = tmp_path / "child-output"
    if fault == "non-PNG":
        output.write_bytes(b"private renderer details")
    else:
        size = 1_601 if fault == "raster cap" else 20
        pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, size, 20), False)
        pixmap.clear_with(255)
        png = pixmap.tobytes("png")
        if fault == "truncated":
            png = png[:33]
        elif fault == "invalid pixels":
            invalid_data = b"IDATprivate invalid compressed data"
            png = (
                png[:33]
                + pack(">I", len(invalid_data) - 4)
                + invalid_data
                + pack(">I", crc32(invalid_data))
                + png[-12:]
            )
        elif fault == "byte cap":
            png += bytes(8 * 1024 * 1024)
        output.write_bytes(png)
    monkeypatch.setattr(
        pdf_preview,
        "_COMMAND",
        (
            sys.executable,
            "-c",
            f"import sys; sys.stdout.buffer.write(open({str(output)!r}, 'rb').read())",
        ),
    )

    with TestClient(app) as client:
        response = client.get(f"{preview_url}/1/preview")
    assert response.status_code == 503
    assert response.json() == {"detail": "Document services are unavailable."}


def test_preview_releases_its_single_slot_after_a_timeout(
    preview_url, monkeypatch, tmp_path
):
    started = tmp_path / "renderer-started"
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as requests:
        with monkeypatch.context() as fault:
            fault.setattr(document_settings, "extraction_timeout_seconds", 2)
            fault.setattr(
                pdf_preview,
                "_COMMAND",
                (
                    sys.executable,
                    "-c",
                    f"from pathlib import Path; import time; Path({str(started)!r}).touch(); time.sleep(30)",
                ),
            )
            stalled = requests.submit(client.get, f"{preview_url}/1/preview")
            deadline = monotonic() + 5
            while (
                not started.exists() and not stalled.done() and monotonic() < deadline
            ):
                sleep(0.01)
            assert started.exists()
            busy = client.get(f"{preview_url}/2/preview")
            timed_out = stalled.result(timeout=5)
        recovered = client.get(f"{preview_url}/2/preview")

    assert busy.status_code == timed_out.status_code == 503
    assert (
        busy.json()
        == timed_out.json()
        == {"detail": "Document services are unavailable."}
    )
    assert recovered.status_code == 200
    raster = pymupdf.Pixmap(recovered.content)
    assert raster.pixel(raster.width // 2, raster.height // 2) == (0, 0, 255)


@pytest.fixture
def preview_services(monkeypatch):
    if os.getenv("DOCUMENTS_RUN_INTEGRATION") != "1":
        pytest.skip("requires isolated PostgreSQL with pgvector and MinIO")

    settings = IngestionSettings()
    database = f"test_previews_{uuid4().hex}"
    bucket = f"test-previews-{uuid4().hex}"
    admin = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {database} TEMPLATE template0")
    engine = create_engine(settings.database_url.set(database=database))
    minio = Minio(
        f"{settings.minio_host}:{settings.minio_port}",
        access_key=settings.minio_user,
        secret_key=settings.minio_password.get_secret_value(),
        secure=settings.minio_secure,
    )
    monkeypatch.setenv("POSTGRES_DB", database)
    monkeypatch.setenv("MINIO_BUCKET", bucket)
    get_document_store.cache_clear()
    get_document_storage.cache_clear()
    try:
        command.upgrade(Config(_BACKEND / "alembic.ini"), "head")
        yield engine, minio, bucket
    finally:
        get_document_store.cache_clear()
        get_document_storage.cache_clear()
        engine.dispose()
        try:
            with admin.connect() as connection:
                connection.exec_driver_sql(f"DROP DATABASE {database} WITH (FORCE)")
        finally:
            admin.dispose()
        if minio.bucket_exists(bucket):
            for obj in minio.list_objects(bucket, recursive=True):
                minio.remove_object(bucket, obj.object_name)
            minio.remove_bucket(bucket)


def test_preview_uses_saved_confirmation_and_extraction(preview_services, original):
    engine, minio, bucket = preview_services
    store = get_document_store()
    unconfirmed_id = uuid4()
    store.reserve_upload(unconfirmed_id, "reserved.pdf", len(original))

    with TestClient(app) as client:
        unknown = client.get(f"/api/documents/{uuid4()}/pages/1/preview")
        unconfirmed = client.get(f"/api/documents/{unconfirmed_id}/pages/1/preview")
        assert unknown.status_code == unconfirmed.status_code == 404
        assert unknown.json() == unconfirmed.json()
        assert (
            client.get(f"/api/documents/{unconfirmed_id}/pages/1/text").status_code
            == 404
        )

        uploaded = client.post(
            "/api/documents", files={"file": ("uploaded.pdf", original)}
        )
        assert uploaded.status_code == 202
        document_id = uploaded.json()["document_id"]
        pages = f"/api/documents/{document_id}/pages"
        assert client.get(f"{pages}/1/preview").status_code == 409
        assert client.get(f"{pages}/1/text").status_code == 409

        job = store.reserve_dispatch()
        assert str(job.document_id) == document_id
        assert store.claim(job, timedelta(seconds=30)) is not None
        assert client.get(f"{pages}/1/preview").status_code == 409
        assert client.get(f"{pages}/1/text").status_code == 409
        extraction = extract_pdf(
            original,
            document_id=job.document_id,
            filename="uploaded.pdf",
            limits=document_settings.limits,
        )
        store.finish(job, extraction)

        preview = client.get(f"{pages}/2/preview")
        assert preview.status_code == 200
        raster = pymupdf.Pixmap(preview.content)
        assert raster.pixel(raster.width // 2, raster.height // 2) == (0, 0, 255)
        page_text = client.get(f"{pages}/2/text")
        assert page_text.status_code == 200
        assert page_text.headers["cache-control"] == "no-store"
        assert page_text.json() == {"page_number": 2, "text": ""}

        # Before upload timestamps were recorded, confirmed rows had a NULL value.
        with engine.begin() as connection:
            connection.execute(
                update(StoredDocument)
                .where(StoredDocument.document_id == job.document_id)
                .values(uploaded_at=None)
            )
        assert client.get(f"{pages}/1/preview").status_code == 200
        assert client.get(f"{pages}/1/text").status_code == 200

        minio.remove_object(bucket, f"{document_id}.pdf")
        assert client.get(f"{pages}/4/preview").status_code == 404
        assert client.get(f"{pages}/4/text").status_code == 404
        missing = client.get(f"{pages}/1/preview")
        assert missing.status_code == 503
        assert missing.json() == {"detail": "Document services are unavailable."}
        assert client.get(f"{pages}/1/text").status_code == 200

        assert client.delete(f"/api/documents/{document_id}").status_code == 202
        deleted = client.get(f"{pages}/2/text")
        assert deleted.status_code == 404
        assert deleted.headers["cache-control"] == "no-store"
        assert deleted.json() == {"detail": "Document not found."}
