import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from minio import Minio
from sqlalchemy import create_engine, func, insert, select, text, update

from document_chunking import CHUNKING_REVISION, chunk_document
from document_index_schema import IndexContract, IndexJob, StoredChunk
from document_index_store import IndexStore
from document_models import (
    ExtractedDocument,
    ExtractedPage,
    PdfErrorCode,
    PdfMetadata,
    ProcessingError,
)
from document_schema import StoredDocument
from document_settings import DatabaseSettings, DocumentSettings, IngestionSettings
from ingestion import get_document_storage, get_document_store
from main import app
from pdf_extraction import extract_pdf

_BACKEND = Path(__file__).resolve().parents[1]
_DOCUMENT_TEXT = "sentinel-private-extraction"
_FILENAME = "sentinel-private-filename.pdf"
_ERROR_CODE = "embedding_unavailable"


@pytest.fixture
def index_database(monkeypatch):
    if os.getenv("DOCUMENTS_RUN_INDEX_CLI_INTEGRATION") != "1":
        pytest.skip(
            "requires PostgreSQL with pgvector and a database-creating test role"
        )
    settings = DatabaseSettings()
    database_name = f"test_index_cli_{uuid4().hex}"
    admin = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(
            f"CREATE DATABASE {database_name} TEMPLATE template0"
        )
    engine = create_engine(settings.database_url.set(database=database_name))
    monkeypatch.setenv("POSTGRES_DB", database_name)
    monkeypatch.delenv("RABBITMQ_PASSWORD", raising=False)
    monkeypatch.setenv("RABBITMQ_HOST", "127.0.0.1")
    monkeypatch.setenv("RABBITMQ_PORT", "1")
    try:
        command.upgrade(Config(_BACKEND / "alembic.ini"), "head")
        yield engine
    finally:
        engine.dispose()
        try:
            with admin.connect() as connection:
                connection.exec_driver_sql(
                    f"DROP DATABASE {database_name} WITH (FORCE)"
                )
        finally:
            admin.dispose()


def _cli(*arguments, env=None):
    cli_env = dict(os.environ if env is None else env)
    cli_env.pop("MINIO_PASSWORD", None)
    return subprocess.run(
        [sys.executable, "-m", "document_index", *map(str, arguments)],
        cwd=_BACKEND,
        env=cli_env,
        capture_output=True,
        text=True,
        timeout=15,
    )


@pytest.mark.parametrize(
    "arguments",
    [
        (_DOCUMENT_TEXT,),
        ("status", _DOCUMENT_TEXT),
        ("status", uuid4(), f"--{_DOCUMENT_TEXT}"),
        ("retry", uuid4(), "--failure-token", _DOCUMENT_TEXT),
        ("rebuild", _DOCUMENT_TEXT),
    ],
)
def test_invalid_arguments_do_not_echo_supplied_values(arguments):
    result = _cli(*arguments)

    assert result.returncode == 2
    assert result.stdout == ""
    assert "usage:" in result.stderr
    assert _DOCUMENT_TEXT not in result.stderr


def _save_extraction(connection, page_text=_DOCUMENT_TEXT):
    document_id = uuid4()
    extraction = ExtractedDocument(
        document_id=document_id,
        filename=_FILENAME,
        byte_size=64,
        metadata=PdfMetadata(),
        pages=(ExtractedPage(page_number=1, text=page_text),),
    )
    connection.execute(
        insert(StoredDocument).values(
            document_id=document_id,
            filename=extraction.filename,
            byte_size=extraction.byte_size,
            status="completed",
            attempts=1,
            dispatch_id=uuid4(),
            page_count=extraction.page_count,
            extraction=extraction.model_dump(mode="json"),
        )
    )
    return document_id


@pytest.mark.parametrize(
    ("status", "attempts", "chunk_count"),
    [
        ("pending", 0, None),
        ("processing", 1, None),
        ("indexed", 1, 0),
        ("indexed", 2, 1),
        ("failed", 3, None),
    ],
)
def test_status_reports_current_job(index_database, status, attempts, chunk_count):
    dispatch_id = uuid4()
    with index_database.begin() as connection:
        document_id = _save_extraction(
            connection, "" if chunk_count == 0 else _DOCUMENT_TEXT
        )
        fields = {}
        if status == "pending":
            fields["dispatch_at"] = func.clock_timestamp()
        if status == "processing":
            fields["lease_expires_at"] = func.clock_timestamp() + text(
                "INTERVAL '30 seconds'"
            )
        if status == "indexed":
            model = {
                "embedding_model": "embeddinggemma:300m",
                "embedding_digest": "1" * 64,
            }
            connection.execute(insert(IndexContract).values(singleton=True, **model))
            fields.update(model, chunking_revision=1, chunk_count=chunk_count)
        if status == "failed":
            fields["error_code"] = _ERROR_CODE
        connection.execute(
            insert(IndexJob).values(
                document_id=document_id,
                status=status,
                attempts=attempts,
                dispatch_id=dispatch_id,
                **fields,
            )
        )
        if chunk_count == 1:
            connection.execute(
                insert(StoredChunk).values(
                    chunk_id=uuid4(),
                    document_id=document_id,
                    page_number=1,
                    start_offset=0,
                    end_offset=len(_DOCUMENT_TEXT),
                    chunk_text=_DOCUMENT_TEXT,
                    embedding=(1.0,) + (0.0,) * 767,
                )
            )

    result = _cli("status", document_id)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    expected = {
        "document_id": str(document_id),
        "status": status,
        "attempts": attempts,
        "chunk_count": chunk_count,
    }
    if status == "failed":
        expected.update(error_code=_ERROR_CODE, failure_token=str(dispatch_id))
    assert json.loads(result.stdout) == expected


def _save_failed_job(connection):
    document_id = _save_extraction(connection)
    failure_token = uuid4()
    connection.execute(
        insert(IndexJob).values(
            document_id=document_id,
            status="failed",
            attempts=3,
            dispatch_id=failure_token,
            error_code=_ERROR_CODE,
        )
    )
    return document_id, failure_token


def test_http_search_readiness_and_publication(index_database, monkeypatch):
    if not os.getenv("MINIO_PASSWORD"):
        pytest.skip("requires dedicated MinIO for confirmed uploads")
    monkeypatch.setenv("MINIO_BUCKET", f"readiness-{uuid4().hex}")
    settings = IngestionSettings()
    originals = Minio(
        f"{settings.minio_host}:{settings.minio_port}",
        access_key=settings.minio_user,
        secret_key=settings.minio_password.get_secret_value(),
        secure=settings.minio_secure,
    )
    get_document_store.cache_clear()
    get_document_storage.cache_clear()
    try:
        with TestClient(app) as client:
            _exercise_readiness(client, index_database)
    finally:
        get_document_store.cache_clear()
        get_document_storage.cache_clear()
        if originals.bucket_exists(settings.minio_bucket):
            for original in originals.list_objects(
                settings.minio_bucket, recursive=True
            ):
                originals.remove_object(settings.minio_bucket, original.object_name)
            originals.remove_bucket(settings.minio_bucket)


def _exercise_readiness(client, engine):
    def library(expected):
        response = client.get("/api/documents/readiness")
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"status": expected}

    def upload(page_text):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            if page_text:
                page.insert_text((72, 72), page_text)
            data = pdf.tobytes()
        accepted = client.post("/api/documents", files={"file": ("fixture.pdf", data)})
        assert accepted.status_code == 202, accepted.text
        return accepted.headers["location"]

    def check(status_path, extraction_status, index_status=None, attempts=None):
        detail = client.get(status_path)
        assert detail.status_code == 200, detail.text
        summary = detail.json()
        listed = client.get("/api/documents").json()["items"]
        assert next(
            row for row in listed if row["document_id"] == summary["document_id"]
        ) == {
            key: value
            for key, value in summary.items()
            if key not in {"failure_token", "failure_notification_confirmed"}
        }
        assert summary["status"] == extraction_status
        if index_status is None:
            assert summary["index"] is None
        else:
            assert summary["index"]["status"] == index_status
            if attempts is not None:
                assert summary["index"]["attempts"] == attempts
        return summary

    def extract(status_path, *, exercise_retry=False):
        message = store.reserve_dispatch()
        assert str(message.document_id) == status_path.rsplit("/", 1)[1]
        claimed = store.claim(message, timedelta(seconds=30))
        assert claimed is not None
        check(status_path, "processing")
        if exercise_retry:
            store.finish(message, ProcessingError.UNAVAILABLE)
            assert check(status_path, "pending")["attempts"] == 1
            with engine.begin() as connection:
                connection.execute(
                    update(StoredDocument)
                    .where(StoredDocument.document_id == message.document_id)
                    .values(dispatch_at=func.clock_timestamp())
                )
            message = store.reserve_dispatch()
            assert store.claim(message, timedelta(seconds=30))
        document = extract_pdf(
            storage.load(message.document_id, claimed.byte_size),
            document_id=message.document_id,
            filename=claimed.filename,
            limits=DocumentSettings().limits,
        )
        store.finish(message, document)
        check(status_path, "completed", "pending", 0)
        return document

    def claim_index():
        message = indexes.reserve_dispatch()
        assert indexes.claim(message, timedelta(seconds=30))
        return message

    store = get_document_store()
    storage = get_document_storage()
    indexes = IndexStore(DatabaseSettings())
    library("empty")
    first = upload("A searchable ledger")
    assert check(first, "pending")["attempts"] == 0
    library("preparing")
    document = extract(first, exercise_retry=True)
    message = claim_index()
    check(first, "completed", "processing", 1)
    assert indexes.fail(message, _ERROR_CODE, retryable=True)
    check(first, "completed", "pending", 1)
    with engine.begin() as connection:
        connection.execute(
            update(IndexJob)
            .where(IndexJob.document_id == document.document_id)
            .values(dispatch_at=func.clock_timestamp())
        )
    message = claim_index()
    chunks = chunk_document(document)
    assert indexes.prepare_contract(message, "a" * 64)
    assert indexes.publish(
        message, chunks, [(1.0,) + (0.0,) * 767] * len(chunks), "a" * 64
    )
    check(first, "completed", "ready", 2)

    blank = upload("")
    extract(blank)
    assert indexes.publish(claim_index(), [], [], "a" * 64)
    check(blank, "completed", "no_text", 1)
    assert client.get(f"{blank}/extraction").status_code == 200
    newer = client.get("/api/documents?limit=1").json()
    assert newer["items"][0]["document_id"] == blank.rsplit("/", 1)[1]
    older = client.get(
        "/api/documents", params={"limit": 1, "cursor": newer["next_cursor"]}
    )
    assert older.json()["items"][0]["index"]["status"] == "ready"
    library("ready")
    assert client.delete(first).status_code == 202
    library("needs_attention")

    failed = upload("invalid extraction fixture")
    message = store.reserve_dispatch()
    assert store.claim(message, timedelta(seconds=30))
    store.finish(message, PdfErrorCode.INVALID)
    assert check(failed, "failed")["error_code"] == "invalid"
    with engine.begin() as connection:
        unavailable = _save_extraction(connection)
    check(f"/api/documents/{unavailable}", "completed")
    library("needs_attention")


def test_http_index_retry_converges_with_repeats_and_deletion(index_database):
    get_document_store.cache_clear()
    try:
        with index_database.begin() as connection:
            document, token = _save_failed_job(connection)
            deleted, deleted_token = _save_failed_job(connection)

        with TestClient(app) as client, ThreadPoolExecutor(max_workers=2) as workers:
            path = f"/api/documents/{document}"
            detail = client.get(path).json()
            assert detail["index"]["status"] == "failed"
            assert detail["index"]["failure_token"] == str(token)

            def retry(target, failure_token):
                return client.post(
                    f"/api/documents/{target}/retry-index",
                    json={"failure_token": str(failure_token)},
                )

            assert retry(document, uuid4()).status_code == 409
            results = list(workers.map(lambda _: retry(document, token), range(2)))
            assert sorted(result.status_code for result in results) == [202, 409]
            accepted = next(
                result.json() for result in results if result.status_code == 202
            )
            assert accepted["index"] == {
                "status": "pending",
                "attempts": 0,
                "failure_token": None,
            }
            assert retry(document, token).status_code == 409
            assert client.get(path).json() == accepted

            with index_database.begin() as lock:
                lock.execute(
                    select(StoredDocument.document_id)
                    .where(StoredDocument.document_id == deleted)
                    .with_for_update()
                ).one()
                deletion = workers.submit(client.delete, f"/api/documents/{deleted}")
                racing_retry = workers.submit(retry, deleted, deleted_token)
                deadline = monotonic() + 2
                with index_database.connect().execution_options(
                    isolation_level="AUTOCOMMIT"
                ) as observer:
                    while (
                        observer.scalar(
                            text(
                                "SELECT count(*) FROM pg_stat_activity "
                                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                            )
                        )
                        < 2
                    ):
                        assert monotonic() < deadline, (
                            "Both requests must wait on deletion"
                        )
                        sleep(0.02)
            assert racing_retry.result().status_code in {202, 404}
            assert deletion.result().status_code == 202
            assert retry(deleted, deleted_token).status_code == 404
            assert client.get(f"/api/documents/{deleted}").status_code == 404
    finally:
        get_document_store.cache_clear()


@pytest.mark.parametrize(
    "revision_delta", [-1, 0, 1], ids=["older", "current", "newer"]
)
def test_rebuild_only_retires_chunks_from_an_older_revision(
    index_database, revision_delta
):
    dispatch_id = uuid4()
    chunk_id = uuid4()
    with index_database.begin() as connection:
        document_id = _save_extraction(connection)
        model = {
            "embedding_model": "embeddinggemma:300m",
            "embedding_digest": "1" * 64,
        }
        connection.execute(insert(IndexContract).values(singleton=True, **model))
        connection.execute(
            insert(IndexJob).values(
                document_id=document_id,
                status="indexed",
                attempts=2,
                dispatch_id=dispatch_id,
                chunking_revision=CHUNKING_REVISION + revision_delta,
                chunk_count=1,
                **model,
            )
        )
        connection.execute(
            insert(StoredChunk).values(
                chunk_id=chunk_id,
                document_id=document_id,
                page_number=1,
                start_offset=0,
                end_offset=len(_DOCUMENT_TEXT),
                chunk_text=_DOCUMENT_TEXT,
                embedding=(1.0,) + (0.0,) * 767,
            )
        )

    first = _cli("rebuild", document_id)
    assert first.returncode == 0, first.stderr
    assert first.stderr == ""
    if revision_delta >= 0:
        assert json.loads(first.stdout) == {
            "document_id": str(document_id),
            "status": "indexed",
            "attempts": 2,
            "chunk_count": 1,
        }
        with index_database.connect() as connection:
            indexed = connection.execute(select(IndexJob)).one()
            assert indexed.dispatch_id == dispatch_id
            assert indexed.chunking_revision == CHUNKING_REVISION + revision_delta
            assert connection.scalars(select(StoredChunk.chunk_id)).one() == chunk_id
        return
    assert json.loads(first.stdout) == {
        "document_id": str(document_id),
        "status": "pending",
        "attempts": 0,
        "chunk_count": None,
    }
    with index_database.connect() as connection:
        replacement = connection.execute(select(IndexJob)).one()
        assert replacement.dispatch_id != dispatch_id
        assert replacement.dispatch_at <= connection.scalar(
            select(func.clock_timestamp())
        )
        assert replacement.chunking_revision is None
        assert replacement.embedding_model is None
        assert replacement.embedding_digest is None
        assert connection.execute(select(StoredChunk.chunk_id)).all() == []
        assert (
            connection.scalar(select(StoredDocument.extraction))["pages"][0]["text"]
            == _DOCUMENT_TEXT
        )
        assert connection.scalar(select(IndexContract.embedding_digest)) == "1" * 64

    repeat = _cli("rebuild", document_id)
    assert repeat.returncode == 0, repeat.stderr
    assert repeat.stdout == first.stdout
    with index_database.connect() as connection:
        assert connection.execute(select(IndexJob)).one() == replacement


def test_concurrent_retries_schedule_one_pending_job_without_broker_settings(
    index_database,
):
    with index_database.begin() as connection:
        document_id, failure_token = _save_failed_job(connection)

    retry_env = {**os.environ, "PGAPPNAME": "local-forge-index-retry-test"}
    with ThreadPoolExecutor(max_workers=2) as executor:
        with index_database.begin() as lock:
            lock.execute(
                select(IndexJob.document_id)
                .where(IndexJob.document_id == document_id)
                .with_for_update()
            ).one()
            retries = [
                executor.submit(
                    _cli,
                    "retry",
                    document_id,
                    "--failure-token",
                    failure_token,
                    env=retry_env,
                )
                for _ in range(2)
            ]
            deadline = monotonic() + 10
            with index_database.connect().execution_options(
                isolation_level="AUTOCOMMIT"
            ) as observer:
                while (
                    observer.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE datname = current_database() AND application_name = :name "
                            "AND wait_event_type = 'Lock'"
                        ),
                        {"name": retry_env["PGAPPNAME"]},
                    )
                    != 2
                ):
                    assert not any(retry.done() for retry in retries), (
                        "A retry exited before waiting on the job lock"
                    )
                    assert monotonic() < deadline, (
                        "Both retries must compete for the job lock"
                    )
                    sleep(0.05)
        first, second = sorted(
            (retry.result() for retry in retries), key=lambda result: result.returncode
        )

    assert first.returncode == 0, first.stderr
    assert second.returncode != 0
    assert first.stderr == second.stdout == ""
    assert "failed indexing job" in second.stderr
    assert json.loads(first.stdout) == {
        "document_id": str(document_id),
        "status": "pending",
        "attempts": 0,
        "chunk_count": None,
    }
    assert _cli("status", document_id).stdout == first.stdout

    with index_database.connect() as connection:
        job = connection.execute(
            select(
                IndexJob.dispatch_id,
                (IndexJob.dispatch_at <= func.clock_timestamp()).label("due"),
                IndexJob.error_code,
            ).where(IndexJob.document_id == document_id)
        ).one()
    assert job.dispatch_id != failure_token
    assert job.due
    assert job.error_code is None


def test_retry_rejects_an_earlier_failure_token(index_database):
    with index_database.begin() as connection:
        document_id, old_token = _save_failed_job(connection)
    scheduled = _cli("retry", document_id, "--failure-token", old_token)
    assert scheduled.returncode == 0, scheduled.stderr
    with index_database.begin() as connection:
        current_token = connection.execute(
            update(IndexJob)
            .where(IndexJob.document_id == document_id)
            .values(
                status="failed", attempts=1, dispatch_at=None, error_code=_ERROR_CODE
            )
            .returning(IndexJob.dispatch_id)
        ).scalar_one()
    assert current_token != old_token

    rejected = _cli("retry", document_id, "--failure-token", old_token)

    assert rejected.returncode != 0
    assert rejected.stdout == ""
    assert "failure token is stale" in rejected.stderr
    current = _cli("status", document_id)
    assert current.returncode == 0, current.stderr
    assert json.loads(current.stdout) == {
        "document_id": str(document_id),
        "status": "failed",
        "attempts": 1,
        "chunk_count": None,
        "error_code": _ERROR_CODE,
        "failure_token": str(current_token),
    }


def test_commands_report_when_there_is_no_indexing_job(index_database):
    with index_database.begin() as connection:
        existing = _save_extraction(connection)

    for document_id in (existing, uuid4()):
        for result in (
            _cli("status", document_id),
            _cli("retry", document_id, "--failure-token", uuid4()),
        ):
            assert result.returncode != 0
            assert result.stdout == ""
            assert "No indexing job exists" in result.stderr


def test_retry_reports_database_failure_without_printing_extraction(index_database):
    with index_database.begin() as connection:
        document_id, failure_token = _save_failed_job(connection)
        connection.exec_driver_sql(
            "CREATE FUNCTION reject_index_retry() RETURNS trigger LANGUAGE plpgsql AS $$ "
            "BEGIN RAISE EXCEPTION USING MESSAGE = "
            "(SELECT extraction #>> '{pages,0,text}' FROM documents "
            "WHERE document_id = NEW.document_id); END $$"
        )
        connection.exec_driver_sql(
            "CREATE CONSTRAINT TRIGGER reject_index_retry AFTER UPDATE ON document_index_jobs "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION reject_index_retry()"
        )

    failed = _cli("retry", document_id, "--failure-token", failure_token)

    assert failed.returncode != 0
    assert failed.stdout == ""
    assert failed.stderr == "Could not access the indexing job in PostgreSQL.\n"
    current = _cli("status", document_id)
    assert current.returncode == 0, current.stderr
    assert json.loads(current.stdout)["failure_token"] == str(failure_token)


def test_database_connection_error_omits_credentials(index_database):
    result = _cli(
        "status",
        uuid4(),
        env={
            **os.environ,
            "POSTGRES_USER": "sentinel-private-user",
            "POSTGRES_PASSWORD": "sentinel-private-password",
        },
    )

    assert result.returncode != 0
    assert result.stdout == ""
    assert result.stderr == "Could not access the indexing job in PostgreSQL.\n"


@pytest.mark.parametrize("blocked_by", ["row_lock", "slow_statement"])
def test_retry_has_database_deadlines(index_database, blocked_by):
    with index_database.begin() as connection:
        document_id, failure_token = _save_failed_job(connection)

    with index_database.begin() as barrier:
        if blocked_by == "row_lock":
            barrier.execute(
                select(IndexJob.document_id)
                .where(IndexJob.document_id == document_id)
                .with_for_update()
            )
            failed = _cli("retry", document_id, "--failure-token", failure_token)
        else:
            barrier.exec_driver_sql(
                """
                CREATE FUNCTION slow_index_retry() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    PERFORM pg_sleep(6);
                    RETURN NEW;
                END;
                $$
                """
            )
            barrier.exec_driver_sql(
                "CREATE TRIGGER slow_index_retry BEFORE UPDATE ON document_index_jobs "
                "FOR EACH ROW EXECUTE FUNCTION slow_index_retry()"
            )

    if blocked_by == "slow_statement":
        failed = _cli("retry", document_id, "--failure-token", failure_token)

    assert failed.returncode == 1
    assert failed.stdout == ""
    assert failed.stderr == "Could not access the indexing job in PostgreSQL.\n"
    current = _cli("status", document_id)
    assert current.returncode == 0, current.stderr
    assert json.loads(current.stdout)["failure_token"] == str(failure_token)
