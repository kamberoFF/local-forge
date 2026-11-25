"""Exercise PDF indexing against an isolated stack with the pinned local model."""

import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic, sleep
from uuid import UUID, uuid4, uuid5

import httpx
import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from minio import Minio
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from document_answers import get_document_retrieval
from document_broker import connect_broker, publish_message
from document_chunking import chunk_document
from document_index_store import IndexStore
from document_index_worker import WORK_QUEUE
from document_models import ExtractedDocument, JobMessage
from document_retrieval import DocumentRetrieval
from document_settings import DatabaseSettings, WorkerSettings
from ingestion import get_document_storage, get_document_store
from main import app
from ollama_embeddings import (
    EMBEDDING_MODEL,
    MAX_EMBEDDING_BATCH_SIZE,
    OllamaEmbeddings,
    OllamaEmbeddingSettings,
)
from verification.measure_citations import _measure_case

pytestmark = pytest.mark.skipif(
    os.getenv("DOCUMENTS_RUN_INDEX_END_TO_END") != "1",
    reason="requires a dedicated PostgreSQL, MinIO, RabbitMQ, and local Ollama stack",
)

BACKEND = Path(__file__).resolve().parents[1]
CHUNK_NAMESPACE = UUID("735d6c22-f6c5-4e3b-887a-5a29a5b2739d")
FIXTURE_CHUNKS = {1: 3, 25: 72, 200: 597}
FIXTURE_TEXT_BYTES = {1: 2268, 25: 54110, 200: 448560}


def _pdf(pages: int, token: str = "ledgerprobe") -> bytes:
    font = pymupdf.Font(fontname="cjk")
    with pymupdf.open() as pdf:
        pdf.set_metadata({"title": "Local Forge indexing verification"})
        for number in range(1, pages + 1):
            page = pdf.new_page()
            if number == 2:
                continue
            page.insert_font(fontname="fixture", fontbuffer=font.buffer)
            for row in range(24):
                line = (
                    f"Page {number:03d} row {row:02d} | Quarterly ledger | "
                    "Отчет за тримесечието | 季度报告"
                )
                if (number, row) == (1, 0):
                    line += f" | {token}"
                page.insert_text(
                    (54, 56 + row * 18), line, fontsize=9, fontname="fixture"
                )
        pdf.subset_fonts()
        return pdf.tobytes(garbage=4, deflate=True, no_new_id=True)


def _wait_for[T](observe: Callable[[], T | None], label: str, timeout: float = 30) -> T:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = observe()
        if result is not None:
            return result
        sleep(0.05)
    pytest.fail(f"Timed out waiting for {label}")


def _run(*args: str, cwd: Path = BACKEND, timeout: float = 30) -> str:
    # A server launched by a control script can inherit its descriptors on Windows.
    # Files let the control command exit even while the server keeps running.
    with (
        TemporaryFile(mode="w+", encoding="utf-8") as stdout,
        TemporaryFile(mode="w+", encoding="utf-8") as stderr,
    ):
        result = subprocess.run(
            args, cwd=cwd, stdout=stdout, stderr=stderr, timeout=timeout, check=False
        )
        stdout.seek(0)
        stderr.seek(0)
        assert result.returncode == 0, stderr.read()
        return stdout.read().strip()


@contextmanager
def _worker(
    tmp_path: Path,
    module: str,
    *args: str,
    cwd: Path = BACKEND,
    ready: str = "Listening for",
):
    log_path = tmp_path / f"{module}-{uuid4().hex}.log"
    executable, env = sys.executable, None
    if sys.platform == "win32":
        # The venv launcher starts a second process. Launch the actual interpreter
        # with the locked packages so Popen owns the Python worker PID.
        executable = sys._base_executable
        env = {
            **os.environ,
            "PYTHONPATH": sysconfig.get_path("purelib"),
            "PYTHONNOUSERSITE": "1",
        }
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [executable, "-W", "error::DeprecationWarning", "-m", module, *args],
            cwd=cwd,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )

        def listening() -> bool | None:
            assert process.poll() is None, f"{module} exited during startup"
            if ready in log_path.read_text(encoding="utf-8", errors="replace"):
                return True
            return None

        try:
            _wait_for(listening, f"{module} startup")
            yield process, log_path
        except BaseException:
            print(log_path.read_text(encoding="utf-8", errors="replace"))
            raise
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=10)


@pytest.fixture
def stack(monkeypatch):
    settings = WorkerSettings()
    assert settings.rabbitmq_vhost != "/", "Use a dedicated RabbitMQ virtual host"
    database = f"test_index_end_to_end_{uuid4().hex}"
    admin = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {database} TEMPLATE template0")
    monkeypatch.setenv("POSTGRES_DB", database)
    monkeypatch.setenv("MINIO_BUCKET", f"{database.replace('_', '-')}")
    settings = WorkerSettings()
    engine = create_engine(settings.database_url, hide_parameters=True)
    originals = Minio(
        f"{settings.minio_host}:{settings.minio_port}",
        access_key=settings.minio_user,
        secret_key=settings.minio_password.get_secret_value(),
        secure=settings.minio_secure,
    )
    get_document_store.cache_clear()
    get_document_storage.cache_clear()
    get_document_retrieval.cache_clear()
    try:
        with TestClient(app) as client:
            yield engine, client, settings
    finally:
        get_document_store.cache_clear()
        get_document_storage.cache_clear()
        get_document_retrieval.cache_clear()
        engine.dispose()
        try:
            with admin.connect() as connection:
                connection.exec_driver_sql(f"DROP DATABASE {database} WITH (FORCE)")
        finally:
            admin.dispose()
        if originals.bucket_exists(settings.minio_bucket):
            for original in originals.list_objects(
                settings.minio_bucket, recursive=True
            ):
                originals.remove_object(settings.minio_bucket, original.object_name)
            originals.remove_bucket(settings.minio_bucket)


def _migrate(revision: str) -> None:
    command.upgrade(Config(BACKEND / "alembic.ini"), revision)


def _upload(client: httpx.Client, pdf: bytes) -> str:
    response = client.post("/api/documents", files={"file": ("ledger.pdf", pdf)})
    assert response.status_code == 202, response.text
    summary = response.json()
    assert summary["status"] == "pending"
    assert summary["byte_size"] == len(pdf)
    location = response.headers["location"]
    assert location == f"/api/documents/{summary['document_id']}"
    return location


def _extraction(
    client: httpx.Client,
    location: str,
    pages: int,
    first_page_contains: str = "Отчет за тримесечието | 季度报告",
) -> ExtractedDocument:
    def completed() -> bool | None:
        response = client.get(location)
        assert response.status_code == 200, response.text
        summary = response.json()
        assert summary["status"] != "failed", summary
        if summary["status"] == "completed":
            assert summary["page_count"] == pages
            assert summary["attempts"] == 1
            return True
        return None

    _wait_for(completed, f"{location} extraction")
    response = client.get(f"{location}/extraction")
    assert response.status_code == 200, response.text
    source = ExtractedDocument.model_validate_json(response.content)
    assert str(source.document_id) == location.rsplit("/", 1)[1]
    assert source.page_count == pages
    assert first_page_contains in source.pages[0].text
    if pages > 1:
        assert source.pages[1].text == ""
    return source


def _job(engine: Engine, document_id: UUID):
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT * FROM document_index_jobs WHERE document_id = :document_id"),
            {"document_id": document_id},
        ).one()


def _wait_for_index(engine: Engine, document_id: UUID, status: str = "indexed"):
    def observe():
        job = _job(engine, document_id)
        if job.status == status:
            return job
        assert job.status != "failed", (job.error_code, job.attempts)
        return None

    return _wait_for(observe, f"{document_id} indexing state {status}", timeout=180)


def _chunk_rows(engine: Engine, document_id: UUID):
    with engine.connect() as connection:
        return connection.execute(
            text("""
                SELECT chunk_id, page_number, start_offset, end_offset, chunk_text,
                       embedding::text AS embedding
                FROM document_chunks WHERE document_id = :document_id
                ORDER BY page_number, start_offset
            """),
            {"document_id": document_id},
        ).all()


def _check_chunks(engine: Engine, source: ExtractedDocument, attempts: int = 1):
    job = _wait_for_index(engine, source.document_id)
    rows = _chunk_rows(engine, source.document_id)
    assert job.attempts == attempts
    assert job.chunk_count == len(rows) == FIXTURE_CHUNKS[source.page_count]
    assert job.embedding_model == EMBEDDING_MODEL
    assert job.embedding_digest == OllamaEmbeddingSettings().expected_digest
    assert job.chunking_revision == 2
    assert len({chunk.chunk_id for chunk in rows}) == len(rows)
    for page in source.pages:
        end = 0
        consumed = []
        for chunk in (row for row in rows if row.page_number == page.page_number):
            start = chunk.start_offset
            assert end <= start < chunk.end_offset <= len(page.text)
            end = chunk.end_offset
            assert chunk.chunk_text == page.text[start:end].replace("\x00", "\ufffd")
            assert 0 < len(chunk.chunk_text.encode("utf-8")) <= 768
            assert chunk.chunk_text == chunk.chunk_text.strip()
            assert chunk.chunk_id == uuid5(
                CHUNK_NAMESPACE,
                f"2:{source.document_id}:{page.page_number}:{start}:{end}",
            )
            consumed.append(chunk.chunk_text)
        assert "".join("".join(consumed).split()) == "".join(page.text.split()).replace(
            "\x00", "\ufffd"
        )
        if not page.text:
            assert consumed == []
    return rows


def _check_search(engine: Engine, chunk, token: str) -> None:
    coordinates = (
        chunk.chunk_id,
        chunk.page_number,
        chunk.start_offset,
        chunk.end_offset,
    )
    cosine = """
        SELECT chunk_id, page_number, start_offset, end_offset
        FROM document_chunks ORDER BY embedding <=> CAST(:probe AS vector) LIMIT 1
    """
    full_text = """
        SELECT chunk_id, page_number, start_offset, end_offset
        FROM document_chunks
        WHERE to_tsvector('simple'::regconfig, chunk_text)
            @@ plainto_tsquery('simple'::regconfig, :probe)
    """
    with engine.begin() as connection:
        dimension = connection.scalar(
            text("""
            SELECT format_type(atttypid, atttypmod) FROM pg_attribute
            WHERE attrelid = 'document_chunks'::regclass AND attname = 'embedding'
        """)
        )
        assert dimension == "vector(768)"
        definition = connection.scalar(
            text(
                "SELECT pg_get_indexdef('ix_document_chunks_embedding_cosine'::regclass)"
            )
        )
        assert "USING hnsw (embedding vector_cosine_ops)" in definition
        definition = connection.scalar(
            text("SELECT pg_get_indexdef('ix_document_chunks_full_text'::regclass)")
        )
        assert "USING gin (to_tsvector('simple'::regconfig, chunk_text))" in definition
        connection.execute(text("SET LOCAL enable_seqscan = off"))
        for query, probe, index_name in (
            (cosine, chunk.embedding, "ix_document_chunks_embedding_cosine"),
            (full_text, token, "ix_document_chunks_full_text"),
        ):
            assert (
                connection.execute(text(query), {"probe": probe}).one() == coordinates
            )
            plan = connection.execute(text("EXPLAIN " + query), {"probe": probe})
            assert any(index_name in line for line in plan.scalars())


def test_upload_upgrade_and_search(stack, tmp_path):
    engine, client, _ = stack
    legacy = Path(os.environ["INDEX_VERIFICATION_LEGACY_BACKEND"]).resolve()
    assert legacy != BACKEND and (legacy / "document_worker.py").is_file()
    _migrate("0003_document_collection")
    with (
        _worker(tmp_path, "document_worker", cwd=legacy),
        _worker(
            tmp_path,
            "uvicorn",
            "main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            cwd=legacy,
            ready="Uvicorn running on",
        ) as (_, api_log),
    ):
        address = re.search(
            r"http://127\.0\.0\.1:\d+", api_log.read_text(encoding="utf-8")
        )
        assert address is not None
        with httpx.Client(base_url=address[0], trust_env=False) as legacy_api:
            existing_url = _upload(legacy_api, _pdf(1, "legacyprobe"))
            before = _extraction(legacy_api, existing_url, 1)
            before_json = legacy_api.get(f"{existing_url}/extraction").json()

    with engine.begin() as connection:
        connection.execute(
            text("UPDATE documents SET uploaded_at = NULL WHERE document_id = :id"),
            {"id": before.document_id},
        )
    _migrate("head")
    assert _job(engine, before.document_id).status == "pending"
    assert _extraction(client, existing_url, 1) == before
    assert client.get(f"{existing_url}/extraction").json() == before_json
    with (
        _worker(tmp_path, "document_worker"),
        _worker(tmp_path, "document_index_worker"),
    ):
        new_url = _upload(client, _pdf(25, "searchprobe"))
        new = _extraction(client, new_url, 25)
        _check_chunks(engine, before)
        rows = _check_chunks(engine, new)
        assert "searchprobe" in rows[0].chunk_text
        _check_search(engine, rows[0], "searchprobe")


_VALVE_PASSAGE = (
    "The service interval for the FL-9084 sampling valve is exactly forty-seven days."
)
_CABINET_PASSAGE = "Архивният шкаф за сини печати има пет отделения."
_DEPOT_RECORDS = (
    "The intake ledger tracks instruments returned from the municipal maintenance depot.",
    "Depot clerks enter a received date, a bay number, and the initials of the inspector.",
    "Damaged transit containers are photographed with the camera in the receiving office.",
    "A weekly review reconciles completed forms with the depot's paper inventory journal.",
    "Unclaimed transit containers are moved to the lockable shelf beside the west door.",
    "Inspection worksheets remain on the receiving desk until the morning review is done.",
    "Paper labels are supplied in numbered envelopes from the general tools cabinet.",
    "The workshop office keeps the spare keys beside the municipal equipment register.",
)


def _boundary_pdf() -> bytes:
    paragraphs = (
        (
            (*_DEPOT_RECORDS, "The annual review lists replacement kits separately."),
            (
                _VALVE_PASSAGE,
                "The inspection interval for the FL-9082 valve is exactly eighteen days.",
                "1. Check the gasket for chips and replace cracked seals.",
                "2. Enter the meter reading in the inspection journal.",
            ),
        ),
        ((), ()),
        ((_CABINET_PASSAGE,), (*_DEPOT_RECORDS, *_DEPOT_RECORDS[:5])),
    )
    font = pymupdf.Font(fontname="cjk")
    with pymupdf.open() as pdf:
        for before, after in paragraphs:
            page = pdf.new_page(width=700)
            if not before:
                continue
            page.insert_font(fontname="fixture", fontbuffer=font.buffer)
            for row, line in enumerate((*before, *after)):
                page.insert_text(
                    (48, 56 + row * 16 + 32 * (row >= len(before))),
                    line,
                    fontsize=10,
                    fontname="fixture",
                )
        pdf.subset_fonts()
        return pdf.tobytes(garbage=4, deflate=True, no_new_id=True)


def test_boundary_pdf_indexing_and_ask(stack, tmp_path):
    engine, client, _ = stack
    _migrate("head")
    baseline = os.getenv("INDEX_VERIFICATION_REVISION_ONE_BACKEND")
    worker_backend = Path(baseline).resolve() if baseline else BACKEND
    revision = 1 if baseline else 2
    pdf = _boundary_pdf()
    with (
        _worker(tmp_path, "document_worker"),
        _worker(tmp_path, "document_index_worker", cwd=worker_backend),
    ):
        url = _upload(client, pdf)
        source = _extraction(client, url, 3, first_page_contains=_VALVE_PASSAGE)
        job = _wait_for_index(engine, source.document_id)

    assert job.chunking_revision == revision
    rows = _chunk_rows(engine, source.document_id)
    assert len(rows) == job.chunk_count
    ranges = [(row.page_number, row.start_offset, row.end_offset) for row in rows]
    if revision == 2:
        assert ranges == [
            (1, 0, 721),
            (1, 725, 988),
            (3, 0, 48),
            (3, 52, 804),
            (3, 805, 1142),
        ]
    print(
        json.dumps(
            {
                "revision": revision,
                "pdf_sha256": sha256(pdf).hexdigest(),
                "page_sha256": [
                    sha256(page.text.encode("utf-8")).hexdigest()
                    for page in source.pages
                ],
                "chunk_ranges": ranges,
            }
        )
    )
    retrieval = DocumentRetrieval(DatabaseSettings())
    for key, question, passage, page_number in (
        (
            "valve",
            "What is the service interval for the FL-9084 sampling valve?",
            _VALVE_PASSAGE,
            1,
        ),
        (
            "cabinet",
            "Колко отделения има архивният шкаф за сини печати?",
            _CABINET_PASSAGE,
            3,
        ),
    ):
        page = source.pages[page_number - 1]
        start = page.text.index(passage)
        expected = {
            "document_id": str(source.document_id),
            "page_number": page_number,
            "start": start,
            "end": start + len(passage),
        }
        result = _measure_case(client, retrieval, question, expected)
        print(json.dumps({"revision": revision, "question": key, **result}))
        if revision == 2:
            assert result["final_hit_ranks"]
            assert result["outcome"] == "answered"
            assert result["highlight_coverage_hits"] >= 1


async def _publish(settings: WorkerSettings, *messages: bytes) -> None:
    async with await connect_broker(settings) as broker:
        channel = await broker.channel(publisher_confirms=True, on_return_raises=True)
        for body in messages:
            await publish_message(channel, WORK_QUEUE, body)


def _cli_process(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "document_index", *args],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=15,
    )


def _cli(*args: str) -> dict:
    process = _cli_process(*args)
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout)


def _message(document_id: UUID, dispatch_id: UUID) -> bytes:
    return (
        JobMessage(document_id=document_id, dispatch_id=dispatch_id)
        .model_dump_json()
        .encode()
    )


def _ollama() -> httpx.Client:
    return httpx.Client(
        base_url=str(OllamaEmbeddingSettings().base_url), trust_env=False, timeout=60
    )


@contextmanager
def _offline(control: Callable[[str], None], ready: Callable[[], bool], name: str):
    try:
        control("stop")
        _wait_for(lambda: True if not ready() else None, f"{name} to stop")
        yield
    finally:
        control("start")
        _wait_for(lambda: True if ready() else None, f"{name} to restart")


async def _verify_installed_model() -> None:
    async with OllamaEmbeddings() as embeddings:
        await embeddings.verify_model()


def _revision_one_backend() -> Path:
    backend = Path(os.environ["INDEX_VERIFICATION_REVISION_ONE_BACKEND"]).resolve()
    assert backend != BACKEND and (backend / "document_index_worker.py").is_file()
    return backend


def _broker_ready(settings: WorkerSettings) -> bool:
    try:
        with socket.create_connection(
            (settings.rabbitmq_host, settings.rabbitmq_port), timeout=0.25
        ):
            return True
    except OSError:
        return False


def test_outage_preserves_extraction_and_brokerless_retry(stack, tmp_path):
    engine, client, settings = stack
    control_script = str(
        Path(os.environ["INDEX_VERIFICATION_OLLAMA_CONTROL"]).resolve()
    )
    broker_container = os.environ["INDEX_VERIFICATION_RABBITMQ_CONTAINER"]

    def ollama_control(action: str) -> None:
        _run("pwsh", "-NoProfile", "-File", control_script, action, timeout=60)

    def broker_control(action: str) -> None:
        _run("docker", action, broker_container, timeout=60)

    def ollama_ready() -> bool:
        with _ollama() as api:
            try:
                return api.get("/api/version", timeout=1).is_success
            except httpx.TransportError:
                return False

    _migrate("head")
    with (
        _worker(tmp_path, "document_worker"),
        _worker(tmp_path, "document_index_worker"),
    ):
        with _offline(ollama_control, ollama_ready, "Ollama"):
            url = _upload(client, _pdf(1))
            source = _extraction(client, url, 1)
            doc_id = str(source.document_id)
            failure = _wait_for_index(engine, source.document_id, "failed")
            status = _cli("status", doc_id)
            assert status == {
                "document_id": doc_id,
                "status": "failed",
                "attempts": 3,
                "chunk_count": None,
                "error_code": "embedding_unavailable",
                "failure_token": str(failure.dispatch_id),
            }
            assert _extraction(client, url, 1) == source
            assert _chunk_rows(engine, source.document_id) == []

        asyncio.run(_verify_installed_model())
        with _offline(broker_control, lambda: _broker_ready(settings), "RabbitMQ"):
            status = _cli("retry", doc_id, "--failure-token", status["failure_token"])
            assert status == {
                "document_id": doc_id,
                "status": "pending",
                "attempts": 0,
                "chunk_count": None,
            }
            pending = _job(engine, source.document_id)
            assert pending.status == "pending"
            assert pending.attempts == 0
            assert pending.dispatch_id != failure.dispatch_id
            assert pending.error_code is None
            assert _chunk_rows(engine, source.document_id) == []
            assert _extraction(client, url, 1) == source

        _check_chunks(engine, source)
        assert _job(engine, source.document_id).dispatch_id == pending.dispatch_id
        assert _extraction(client, url, 1) == source


@contextmanager
def _pause_chunk_publication(engine: Engine):
    with engine.begin() as connection:
        connection.execute(
            text("""
            CREATE FUNCTION pause_publication() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_advisory_xact_lock(7106);
                RETURN NEW;
            END;
            $$
        """)
        )
        connection.execute(
            text("""
            CREATE TRIGGER pause_publication AFTER INSERT ON document_chunks
            FOR EACH ROW EXECUTE FUNCTION pause_publication()
        """)
        )
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(7106)"))
            yield connection.scalar(text("SELECT pg_backend_pid()"))
    finally:
        with engine.begin() as connection:
            connection.execute(
                text("DROP TRIGGER pause_publication ON document_chunks")
            )
            connection.execute(text("DROP FUNCTION pause_publication()"))


def _blocked_backend(engine: Engine, blocker: int) -> int | None:
    with engine.connect() as connection:
        return connection.scalar(
            text("""
                SELECT pid FROM pg_stat_activity
                WHERE datname = current_database()
                  AND :blocker = ANY(pg_blocking_pids(pid))
            """),
            {"blocker": blocker},
        )


def _wait_for_queue_marker(log: Path) -> None:
    # With prefetch 1, the marker is processed after the preceding messages.
    _wait_for(
        lambda: True if "invalid_job_message" in log.read_text() else None,
        "the worker to handle messages before the marker",
    )


_REBUILD_QUESTION = "What is the service interval for the FL-9084 sampling valve?"
_SURVIVOR_PASSAGE = "The freight elevator emergency code is tangerine eighty-one."
_SURVIVOR_QUESTION = "What is the freight elevator emergency code?"


def _rebuild_pdfs(stack, tmp_path: Path):
    engine, client, _ = stack
    _migrate("head")
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((54, 56), _SURVIVOR_PASSAGE)
        survivor_pdf = pdf.tobytes()
    original = _boundary_pdf()
    with (
        _worker(tmp_path, "document_worker"),
        _worker(tmp_path, "document_index_worker", cwd=_revision_one_backend()),
    ):
        url = _upload(client, original)
        source = _extraction(client, url, 3, first_page_contains=_VALVE_PASSAGE)
        survivor_url = _upload(client, survivor_pdf)
        survivor = _extraction(
            client, survivor_url, 1, first_page_contains=_SURVIVOR_PASSAGE
        )
        assert _wait_for_index(engine, source.document_id).chunking_revision == 1
        assert _wait_for_index(engine, survivor.document_id).chunking_revision == 1
    return url, source, original, survivor


def _expected_passage(
    source: ExtractedDocument, passage: str, page_number: int = 1
) -> dict:
    start = source.pages[page_number - 1].text.index(passage)
    return {
        "document_id": str(source.document_id),
        "page_number": page_number,
        "start": start,
        "end": start + len(passage),
    }


def test_rebuild_preserves_source_while_replacing_search_evidence(
    stack, tmp_path, monkeypatch
):
    engine, client, settings = stack
    url, source, original, survivor = _rebuild_pdfs(stack, tmp_path)
    document_id = source.document_id
    old = _job(engine, document_id)
    retired = _chunk_rows(engine, document_id)
    survivor_rows = _chunk_rows(engine, survivor.document_id)
    expected = _expected_passage(source, _VALVE_PASSAGE)
    survivor_expected = _expected_passage(survivor, _SURVIVOR_PASSAGE)
    retrieval = DocumentRetrieval(DatabaseSettings())
    before = _measure_case(
        client,
        retrieval,
        "Колко отделения има архивният шкаф за сини печати?",
        _expected_passage(source, _CABINET_PASSAGE, page_number=3),
    )
    assert before["outcome"] == "answered"
    assert before["highlight_coverage_hits"]
    old_citation = next(
        citation
        for citation in before["streamed_citations"]
        if citation["document_id"] == str(document_id) and citation["page_number"] == 3
    )
    start = old_citation.get("highlight_start_offset", old_citation["start_offset"])
    end = old_citation.get("highlight_end_offset", old_citation["end_offset"])
    preview = f"{url}/pages/3/preview?start={start}&end={end}"
    old_preview = client.get(preview)
    assert old_preview.status_code == 200
    assert old_preview.headers["X-PDF-Highlight"] == "applied"

    def check_saved_source() -> None:
        assert _extraction(client, url, 3, first_page_contains=_VALVE_PASSAGE) == source
        assert client.get(f"{url}/pages/3/text").json() == source.pages[2].model_dump()
        response = client.get(preview)
        assert response.status_code == 200
        assert response.headers["X-PDF-Highlight"] == "applied"
        assert response.content == old_preview.content
        assert get_document_storage().load(document_id, len(original)) == original

    def broker_control(action: str) -> None:
        container = os.environ["INDEX_VERIFICATION_RABBITMQ_CONTAINER"]
        _run("docker", action, container, timeout=60)

    with _offline(broker_control, lambda: _broker_ready(settings), "RabbitMQ"):
        with ThreadPoolExecutor(max_workers=2) as pool:
            rebuilds = list(
                pool.map(lambda _: _cli("rebuild", str(document_id)), range(2))
            )
        assert (
            rebuilds[0]
            == rebuilds[1]
            == {
                "document_id": str(document_id),
                "status": "pending",
                "attempts": 0,
                "chunk_count": None,
            }
        )
        pending = _job(engine, document_id)
        assert pending.dispatch_id != old.dispatch_id
        assert _chunk_rows(engine, document_id) == []

        missing = _measure_case(client, retrieval, _REBUILD_QUESTION, expected)
        assert missing["outcome"] == "insufficient_evidence"
        assert not missing["final_hit_ranks"] and not missing["streamed_citations"]
        assert all(
            result["document_id"] != str(document_id)
            for result in missing["final_retrieval"]
        )
        still_searchable = _measure_case(
            client, retrieval, _SURVIVOR_QUESTION, survivor_expected
        )
        assert still_searchable["outcome"] == "answered"
        assert still_searchable["highlight_coverage_hits"]
        check_saved_source()

    with monkeypatch.context() as wrong_model:
        wrong_model.setenv("OLLAMA_EMBEDDING_EXPECTED_DIGEST", "0" * 64)
        with _worker(tmp_path, "document_index_worker"):
            failure = _wait_for_index(engine, document_id, "failed")
    assert failure.dispatch_id == pending.dispatch_id
    assert failure.error_code == "embedding_model_mismatch"
    assert _chunk_rows(engine, document_id) == []
    failure_token = _cli("status", str(document_id))["failure_token"]
    denied = _cli_process("rebuild", str(document_id))
    assert denied.returncode == 1 and "retry" in denied.stderr
    stale_retry = _cli_process(
        "retry", str(document_id), "--failure-token", str(old.dispatch_id)
    )
    assert stale_retry.returncode == 1 and "stale" in stale_retry.stderr
    assert _job(engine, document_id) == failure
    assert (
        _cli("retry", str(document_id), "--failure-token", failure_token)["status"]
        == "pending"
    )
    replacement = _job(engine, document_id)
    assert replacement.dispatch_id != pending.dispatch_id

    with _worker(tmp_path, "document_index_worker") as (_, log):
        indexed = _wait_for_index(engine, document_id)
        assert indexed.attempts == 1
        assert indexed.chunking_revision == 2
        assert indexed.dispatch_id == replacement.dispatch_id
        rows = _chunk_rows(engine, document_id)
        assert len(rows) == indexed.chunk_count == 5
        assert {row.chunk_id for row in rows}.isdisjoint(
            row.chunk_id for row in retired
        )
        duplicate = _message(document_id, indexed.dispatch_id)
        asyncio.run(
            _publish(
                settings,
                _message(document_id, old.dispatch_id),
                _message(document_id, pending.dispatch_id),
                duplicate,
                duplicate,
                b"{}",
            )
        )
        _wait_for_queue_marker(log)
        assert _cli("rebuild", str(document_id))["status"] == "indexed"
        assert _job(engine, document_id) == indexed
        assert _chunk_rows(engine, document_id) == rows

    check_saved_source()
    after = _measure_case(client, retrieval, _REBUILD_QUESTION, expected)
    assert after["outcome"] == "answered" and after["highlight_coverage_hits"]
    assert {
        citation["chunk_id"] for citation in after["streamed_citations"]
    }.isdisjoint(str(row.chunk_id) for row in retired)
    assert _chunk_rows(engine, survivor.document_id) == survivor_rows


@pytest.mark.parametrize("rebuild", [False, True], ids=["initial", "rebuild"])
def test_killed_worker_rolls_back_and_redelivery_converges(
    stack, tmp_path, monkeypatch, rebuild
):
    engine, client, settings = stack
    # Keep the test bounded while letting the real lease deadline elapse.
    monkeypatch.setenv("OLLAMA_EMBEDDING_REQUEST_TIMEOUT", "10")
    _migrate("head")
    with _worker(tmp_path, "document_worker"):
        url = _upload(client, _pdf(1))
        source = _extraction(client, url, 1)
    doc_id = source.document_id
    if rebuild:
        with _worker(tmp_path, "document_index_worker", cwd=_revision_one_backend()):
            assert _wait_for_index(engine, doc_id).chunking_revision == 1
        assert _cli("rebuild", str(doc_id))["status"] == "pending"

    with (
        _pause_chunk_publication(engine) as blocker,
        _worker(tmp_path, "document_index_worker") as (worker, _),
    ):
        backend_pid = _wait_for(
            lambda: _blocked_backend(engine, blocker),
            "index worker publication to block",
        )
        old = _job(engine, doc_id)
        assert old.status == "processing"
        assert old.attempts == 1
        assert _chunk_rows(engine, doc_id) == []
        worker.kill()
        worker.wait(timeout=10)
        # A blocked server-side statement can outlive the disconnected client.
        # End only this harness database's backend before releasing the gate.
        with engine.connect() as connection:
            if _blocked_backend(engine, blocker) == backend_pid:
                connection.execute(
                    text("SELECT pg_terminate_backend(:pid, 2000)"),
                    {"pid": backend_pid},
                )

    assert _job(engine, doc_id).status == "processing"
    assert _chunk_rows(engine, doc_id) == []
    if rebuild:
        assert _cli("rebuild", str(doc_id))["status"] == "processing"
        assert _job(engine, doc_id) == old

    def lease_expired() -> bool | None:
        with engine.connect() as connection:
            now = connection.scalar(text("SELECT clock_timestamp()"))
        return True if now >= old.lease_expires_at else None

    _wait_for(lease_expired, "the interrupted indexing lease to expire", timeout=60)
    stale = JobMessage(document_id=doc_id, dispatch_id=old.dispatch_id)
    chunks = chunk_document(source)
    vectors = [(1.0, *([0.0] * 767))] * len(chunks)
    assert not IndexStore(settings).publish(
        stale, chunks, vectors, OllamaEmbeddingSettings().expected_digest
    )
    assert _chunk_rows(engine, doc_id) == []

    with _worker(tmp_path, "document_index_worker") as (_, log):
        before = _check_chunks(engine, source, attempts=2)
        indexed = _job(engine, doc_id)
        assert indexed.dispatch_id != old.dispatch_id
        duplicate = _message(doc_id, indexed.dispatch_id)
        asyncio.run(
            _publish(
                settings, stale.model_dump_json().encode(), duplicate, duplicate, b"{}"
            )
        )
        _wait_for_queue_marker(log)
        assert _job(engine, doc_id) == indexed
        assert _chunk_rows(engine, doc_id) == before
        assert _extraction(client, url, 1) == source


@pytest.mark.parametrize("first", ["rebuild", "delete", "publish"])
def test_rebuild_deletion_race_leaves_no_index(stack, tmp_path, first):
    engine, client, settings = stack
    url, source, _, survivor = _rebuild_pdfs(stack, tmp_path)
    doc_id = source.document_id
    old = _job(engine, doc_id)
    survivor_rows = _chunk_rows(engine, survivor.document_id)
    messages = [_message(doc_id, old.dispatch_id)]
    with ThreadPoolExecutor(max_workers=2) as operations:
        if first == "publish":
            assert _cli("rebuild", str(doc_id))["status"] == "pending"
            replacement = _job(engine, doc_id)
            messages.append(_message(doc_id, replacement.dispatch_id))
            with _worker(tmp_path, "document_index_worker") as (_, log):
                with _pause_chunk_publication(engine) as blocker:
                    publication = _wait_for(
                        lambda: _blocked_backend(engine, blocker),
                        "replacement publication after its first insert",
                    )
                    assert _job(engine, doc_id).status == "processing"
                    assert _chunk_rows(engine, doc_id) == []
                    deletion = operations.submit(client.delete, url)
                    _wait_for(
                        lambda: _blocked_backend(engine, publication),
                        "deletion behind replacement publication",
                    )
                assert deletion.result(timeout=10).status_code == 202
                _wait_for(
                    lambda: (
                        True
                        if f"Indexed document {doc_id}" in log.read_text()
                        else None
                    ),
                    "replacement publication to report success",
                )
        else:
            actions = {
                "rebuild": lambda: _cli_process("rebuild", str(doc_id)),
                "delete": lambda: client.delete(url),
            }
            second = "delete" if first == "rebuild" else "rebuild"
            with engine.begin() as connection:
                blocker = connection.scalar(text("SELECT pg_backend_pid()"))
                connection.execute(
                    text(
                        "SELECT document_id FROM document_index_jobs "
                        "WHERE document_id = :id FOR UPDATE"
                    ),
                    {"id": doc_id},
                )
                started = operations.submit(actions[first])
                parent_lock = _wait_for(
                    lambda: _blocked_backend(engine, blocker),
                    f"{first} with document lock and waiting for job lock",
                )
                waiting = operations.submit(actions[second])
                _wait_for(
                    lambda: _blocked_backend(engine, parent_lock),
                    f"{second} behind {first}'s document lock",
                )
            results = {
                first: started.result(timeout=10),
                second: waiting.result(timeout=10),
            }
            assert results["delete"].status_code == 202
            rebuild = results["rebuild"]
            if first == "rebuild":
                assert rebuild.returncode == 0, rebuild.stderr
                assert json.loads(rebuild.stdout)["status"] == "pending"
            else:
                assert rebuild.returncode == 1
                assert "completed document" in rebuild.stderr

    with _worker(tmp_path, "document_index_worker") as (_, log):
        asyncio.run(_publish(settings, *messages, *messages, b"{}"))
        _wait_for_queue_marker(log)
    assert _chunk_rows(engine, doc_id) == []
    assert _cli_process("status", str(doc_id)).returncode == 1
    for suffix in (
        "",
        "/extraction",
        "/pages/1/text",
        "/pages/1/preview?start=0&end=16",
    ):
        assert client.get(f"{url}{suffix}").status_code == 404
    retrieval = DocumentRetrieval(DatabaseSettings())
    formerly_visible = asyncio.run(retrieval.search(_REBUILD_QUESTION))
    assert all(chunk.document_id != doc_id for chunk in formerly_visible)
    available = asyncio.run(retrieval.search(_SURVIVOR_QUESTION))
    assert any(chunk.document_id == survivor.document_id for chunk in available)
    assert _chunk_rows(engine, survivor.document_id) == survivor_rows


def _resident_model(api: httpx.Client) -> dict | None:
    response = api.get("/api/ps").raise_for_status()
    return next(
        (
            model
            for model in response.json()["models"]
            if model["name"] == EMBEDDING_MODEL
        ),
        None,
    )


async def _preload_model() -> None:
    async with OllamaEmbeddings() as embeddings:
        await embeddings.embed_batch(["Untimed model preload"])


def _prepare_ollama(api: httpx.Client, residency: str) -> None:
    if residency == "cold":
        response = api.post(
            "/api/generate", json={"model": EMBEDDING_MODEL, "keep_alive": 0}
        ).raise_for_status()
        assert response.json()["done_reason"] == "unload"
        _wait_for(
            lambda: True if _resident_model(api) is None else None,
            "the embedding model to unload",
        )
    else:
        asyncio.run(_preload_model())
        assert (
            _resident_model(api)["digest"] == OllamaEmbeddingSettings().expected_digest
        )


def _commits(engine: Engine, source: ExtractedDocument):
    with engine.connect() as connection:
        return connection.execute(
            text("""
                SELECT pg_xact_commit_timestamp(d.xmin) AS extracted,
                       pg_xact_commit_timestamp(j.xmin) AS indexed,
                       (SELECT count(*) FROM document_chunks c
                        WHERE c.document_id = d.document_id AND c.xmin = j.xmin) AS chunks
                FROM documents d JOIN document_index_jobs j USING (document_id)
                WHERE d.document_id = :id AND d.status = 'completed' AND j.status = 'indexed'
            """),
            {"id": source.document_id},
        ).one()


@pytest.mark.skipif(sys.platform != "win32", reason="uses the Windows peak working set")
@pytest.mark.parametrize(
    ("pages", "residency"),
    [(pages, residency) for pages in (1, 25, 200) for residency in ("cold", "warm")],
)
def test_indexing_baseline(stack, tmp_path, pages, residency):
    engine, client, _ = stack
    _migrate("head")
    with engine.connect() as connection:
        assert connection.scalar(text("SHOW track_commit_timestamp")) == "on"

    pdf = _pdf(pages)
    assert pdf == _pdf(pages), "The PDF fixture must be byte-for-byte reproducible"
    settings = OllamaEmbeddingSettings()
    with (
        _ollama() as api,
        _worker(tmp_path, "document_worker"),
        _worker(tmp_path, "document_index_worker") as (worker, _),
    ):
        version = api.get("/api/version").raise_for_status().json()["version"]
        _prepare_ollama(api, residency)
        url = _upload(client, pdf)
        source = _extraction(client, url, pages)
        job = _wait_for_index(engine, source.document_id)
        peak = int(
            _run(
                "pwsh",
                "-NoProfile",
                "-Command",
                f"(Get-Process -Id {worker.pid} -ErrorAction Stop).PeakWorkingSet64",
            )
        )
        placement = _resident_model(api)
        assert placement["digest"] == settings.expected_digest
        assert peak > 0

    # The completion and publication tuple versions date the transitions on the
    # same clock. All chunks must share the indexed job version's transaction.
    commits = _commits(engine, source)
    assert commits.extracted is not None and commits.indexed is not None
    elapsed = (commits.indexed - commits.extracted).total_seconds()
    assert elapsed > 0
    assert commits.chunks == job.chunk_count == FIXTURE_CHUNKS[pages]
    text_bytes = sum(len(page.text.encode("utf-8")) for page in source.pages)
    assert text_bytes == FIXTURE_TEXT_BYTES[pages]
    _check_chunks(engine, source, attempts=job.attempts)
    print(
        "\n"
        + json.dumps(
            {
                "pages": pages,
                "residency": residency,
                "extracted_utc": commits.extracted.isoformat(),
                "indexed_utc": commits.indexed.isoformat(),
                "pdf_sha256": sha256(pdf).hexdigest(),
                "pdf_bytes": len(pdf),
                "text_bytes": text_bytes,
                "chunks": commits.chunks,
                "seconds": elapsed,
                "chunks_per_second": round(commits.chunks / elapsed, 3),
                "worker_peak_bytes": peak,
                "worker_pid": worker.pid,
                "attempts": job.attempts,
                "status": job.status,
                "ollama_version": version,
                "model_digest": placement["digest"],
                "model_bytes": placement["size"],
                "model_vram_bytes": placement["size_vram"],
                "batch_size": MAX_EMBEDDING_BATCH_SIZE,
                "request_timeout_seconds": settings.request_timeout,
            }
        )
    )
