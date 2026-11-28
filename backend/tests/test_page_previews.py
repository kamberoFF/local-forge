import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from struct import pack
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import UUID, uuid4
from zlib import crc32

import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from minio import Minio
from minio.error import S3Error
from sqlalchemy import create_engine, update

import pdf_preview
from document_chunking import chunk_document
from document_index_store import IndexStore
from document_models import (
    DocumentSummary,
    ExtractedDocument,
    ExtractedPage,
    PdfMetadata,
    ProcessingStatus,
)
from document_retrieval import DocumentRetrieval
from document_schema import StoredDocument
from document_settings import IngestionSettings
from document_storage import DocumentStorage, DocumentStorageError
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


def _save_text_fixture(monkeypatch, original, text=None):
    document_id = uuid4()
    extraction = extract_pdf(
        original,
        document_id=document_id,
        filename="passages.pdf",
        limits=document_settings.limits,
    )
    if text is not None:
        extraction = extraction.model_copy(
            update={"pages": (ExtractedPage(page_number=1, text=text),)}
        )
    document = DocumentSummary(
        document_id=document_id,
        filename="passages.pdf",
        byte_size=len(original),
        status=ProcessingStatus.COMPLETED,
        attempts=1,
        page_count=1,
        error_code=None,
    )
    store = SimpleNamespace(
        get_confirmed=lambda _: document,
        get_extraction=lambda _, *, confirmed_only: (
            ProcessingStatus.COMPLETED,
            extraction,
        ),
    )
    monkeypatch.setattr("ingestion.get_document_store", lambda: store)
    monkeypatch.setattr(
        "ingestion.get_document_storage",
        lambda: SimpleNamespace(load=lambda *_: original),
    )
    return f"/api/documents/{document_id}/pages/1", extraction.pages[0].text


def test_preview_marks_the_selected_occurrence_across_lines_in_raster_space(
    monkeypatch,
):
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=180, height=150)
        page.insert_text((40, 95), "Repeat token", fontsize=12)
        page.insert_text((40, 115), "Second line", fontsize=12)
        page.insert_text((40, 40), "Repeat token", fontsize=12)
        page.set_cropbox(pymupdf.Rect(20, 10, 160, 130))
        page.set_rotation(90)
        original = pdf.tobytes()
        expected_plain = page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")

    path, text = _save_text_fixture(monkeypatch, original)
    start = text.rindex("Repeat") + 2
    end = text.index(" line") + 2
    with TestClient(app) as client:
        marked = client.get(
            f"{path}/preview", params={"start": f"{start:016}", "end": f"{end:016}"}
        )
        plain = client.get(f"{path}/preview")

    assert marked.status_code == 200
    assert marked.headers["x-pdf-highlight"] == "applied"
    assert plain.content == expected_plain
    plain_image = pymupdf.Pixmap(plain.content)
    marked_image = pymupdf.Pixmap(marked.content)
    assert (marked_image.width, marked_image.height) == (240, 280)
    assert (marked_image.width, marked_image.height) == (
        plain_image.width,
        plain_image.height,
    )
    # Rotation puts the three left-aligned lines in vertical strips, from right to left.
    for sample in [(80, 90), (40, 69)]:
        assert plain_image.pixel(*sample)[2] > 245
        assert marked_image.pixel(*sample)[2] < 235
    # The first repeated line and the unselected prefix and suffix remain untouched.
    for sample in [(190, 90), (80, 45), (40, 150)]:
        assert marked_image.pixel(*sample) == plain_image.pixel(*sample)


def test_valid_preview_range_with_unaligned_saved_text_keeps_the_plain_raster(
    monkeypatch,
):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 60), "first followed by repeated text")
        original = pdf.tobytes()
    path, saved = _save_text_fixture(
        monkeypatch, original, "different extraction followed by repeated text"
    )
    start = saved.index("repeated text")
    with TestClient(app) as client:
        marked = client.get(
            f"{path}/preview", params={"start": start, "end": len(saved)}
        )
        plain = client.get(f"{path}/preview")
        text = client.get(f"{path}/text")

    assert marked.status_code == 200
    assert marked.headers["x-pdf-highlight"] == "unavailable"
    assert marked.content == plain.content
    assert text.json()["text"][start:] == "repeated text"


def test_valid_preview_range_with_overlapping_words_keeps_the_plain_raster(
    monkeypatch,
):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 60), "first phrase")
        page.insert_text((45, 60), "second phrase")
        original = pdf.tobytes()
    path, saved = _save_text_fixture(monkeypatch, original)
    start = saved.index("second")
    with TestClient(app) as client:
        marked = client.get(
            f"{path}/preview", params={"start": start, "end": start + 6}
        )
        plain = client.get(f"{path}/preview")

    assert marked.status_code == 200
    assert marked.headers["x-pdf-highlight"] == "unavailable"
    assert marked.content == plain.content


@pytest.mark.parametrize(
    "query",
    [
        "?start=0",
        "?start=1&end=1",
        "?start=-1&end=4",
        "?start=+0&end=4",
        "?start=0.0&end=4",
        "?start=٠&end=4",
        "?start=00000000000000000&end=4",
        "?start=0&end=00000000000000004",
        "?start=0&start=1&end=4",
        "?start=0&end=9007199254740992",
        "?start=0&end=999999999999999999",
        "?start=0&end=9",
    ],
)
def test_invalid_preview_ranges_use_the_plain_response(monkeypatch, query):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 60), "evidence")
        original = pdf.tobytes()
    path, _ = _save_text_fixture(monkeypatch, original)
    with TestClient(app) as client:
        invalid = client.get(f"{path}/preview{query}")
        plain = client.get(f"{path}/preview")

    assert invalid.status_code == 200
    assert "x-pdf-highlight" not in invalid.headers
    assert invalid.content == plain.content


def test_ranged_preview_uses_generic_unavailable_when_the_renderer_fails(
    monkeypatch,
):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 60), "evidence")
        original = pdf.tobytes()
    path, _ = _save_text_fixture(monkeypatch, original)
    monkeypatch.setattr(
        pdf_preview,
        "_COMMAND",
        (sys.executable, "-c", "import sys; sys.exit(3)"),
    )
    with TestClient(app) as client:
        response = client.get(f"{path}/preview?start=0&end=4")

    assert response.status_code == 503
    assert response.json() == {"detail": "Document services are unavailable."}
    assert "x-pdf-highlight" not in response.headers


def test_ranged_preview_uses_generic_unavailable_for_a_storage_failure(
    monkeypatch,
):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 60), "evidence")
        original = pdf.tobytes()
    path, _ = _save_text_fixture(monkeypatch, original)

    def load(_document_id, _byte_size):
        raise DocumentStorageError("private object and service details")

    monkeypatch.setattr(
        "ingestion.get_document_storage", lambda: SimpleNamespace(load=load)
    )
    with TestClient(app) as client:
        response = client.get(f"{path}/preview?start=0&end=4")

    assert response.status_code == 503
    assert response.json() == {"detail": "Document services are unavailable."}
    assert "x-pdf-highlight" not in response.headers


@pytest.mark.parametrize("code", ["NoSuchKey", "NoSuchBucket"])
def test_preview_reports_missing_original_as_not_found(monkeypatch, preview_url, code):
    def get_object(*_args):
        raise S3Error(
            code=code,
            message="private object detail",
            resource=None,
            request_id=None,
            host_id=None,
            response=None,
        )

    monkeypatch.setattr(Minio, "get_object", get_object)
    settings = IngestionSettings(postgres_password="test", minio_password="test")
    monkeypatch.setattr(
        "ingestion.get_document_storage", lambda: DocumentStorage(settings)
    )
    with TestClient(app) as client:
        response = client.get(f"{preview_url}/1/preview")
    assert response.status_code == 404
    assert response.json() == {"detail": "Original PDF not found."}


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


def test_preview_releases_its_single_slot_after_a_timeout(monkeypatch, tmp_path):
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 60), "evidence")
        original = pdf.tobytes()
    path, _ = _save_text_fixture(monkeypatch, original)
    ranged_path = f"{path}/preview?start=0&end=4"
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
            stalled = requests.submit(client.get, ranged_path)
            deadline = monotonic() + 5
            while (
                not started.exists() and not stalled.done() and monotonic() < deadline
            ):
                sleep(0.01)
            assert started.exists()
            busy = client.get(f"{path}/preview")
            timed_out = stalled.result(timeout=5)
        recovered = client.get(ranged_path)

    assert busy.status_code == timed_out.status_code == 503
    assert (
        busy.json()
        == timed_out.json()
        == {"detail": "Document services are unavailable."}
    )
    assert recovered.status_code == 200
    assert recovered.headers["x-pdf-highlight"] == "applied"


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


def test_indexed_pdf_serves_reloadable_highlights_without_mutating_original(
    preview_services,
):
    store = get_document_store()
    storage = get_document_storage()
    index = IndexStore(IngestionSettings())
    filename = "indexed.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=240, height=150)
        page.insert_text((20, 40), "First sentence. Evidence follows.")
        original = pdf.tobytes()
        plain = page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")

    with TestClient(app) as client:
        response = client.post("/api/documents", files={"file": (filename, original)})
        assert response.status_code == 202
        document_id = UUID(response.json()["document_id"])
        path = f"/api/documents/{document_id}/pages/1"
        assert client.get(f"{path}/preview?start=0&end=4").status_code == 409

        lease = timedelta(seconds=30)
        job = store.reserve_dispatch()
        assert job.document_id == document_id
        assert store.claim(job, lease) is not None
        extraction = extract_pdf(
            original,
            document_id=document_id,
            filename=filename,
            limits=document_settings.limits,
        )
        store.finish(job, extraction)
        indexing = index.reserve_dispatch()
        assert indexing.document_id == document_id
        assert index.claim(indexing, lease)
        digest = "7" * 64
        vector = (1.0,) + (0.0,) * 767
        assert index.prepare_contract(indexing, digest)
        chunks = chunk_document(extraction)
        assert index.publish(indexing, chunks, [vector], digest)

        (chunk,) = DocumentRetrieval(IngestionSettings()).search_embedded(
            "evidence", vector, digest
        )
        assert chunk.document_id == document_id
        ranged_path = (
            f"{path}/preview?start={chunk.start_offset}&end={chunk.end_offset}"
        )
        marked = client.get(ranged_path)
        reloaded = client.get(ranged_path)
        assert marked.status_code == reloaded.status_code == 200
        assert marked.headers["x-pdf-highlight"] == "applied"
        assert reloaded.headers["x-pdf-highlight"] == "applied"
        assert marked.content == reloaded.content
        assert marked.content != plain
        sentence_start = chunk.start_offset + chunk.text.index("Evidence follows.")
        narrowed = client.get(
            f"{path}/preview",
            params={"start": sentence_start, "end": chunk.end_offset},
        )
        assert narrowed.status_code == 200
        assert narrowed.headers["x-pdf-highlight"] == "applied"
        assert narrowed.content not in (plain, marked.content)
        assert client.get(f"{path}/preview").content == plain
        assert storage.load(document_id, len(original)) == original

        assert client.delete(f"/api/documents/{document_id}").status_code == 202
        assert client.get(ranged_path).status_code == 404
