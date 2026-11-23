import json
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from minio import Minio
from sqlalchemy import create_engine

import audit_originals
from document_settings import IngestionSettings
from document_storage import DocumentStorage
from ingestion import get_document_storage, get_document_store
from main import app

pytestmark = pytest.mark.skipif(
    os.getenv("DOCUMENTS_RUN_INTEGRATION") != "1",
    reason="requires an isolated PostgreSQL with pgvector and a MinIO server",
)
PDF_DATA = b"%PDF-private-fixture-content"
FILENAME = "private-fixture-filename.pdf"


@pytest.fixture
def services(monkeypatch):
    settings = IngestionSettings()
    admin = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    database = f"test_cleanup_{uuid4().hex}"
    bucket = f"test-cleanup-{uuid4().hex}"
    monkeypatch.setenv("POSTGRES_DB", database)
    monkeypatch.setenv("MINIO_BUCKET", bucket)
    minio = Minio(
        f"{settings.minio_host}:{settings.minio_port}",
        access_key=settings.minio_user,
        secret_key=settings.minio_password.get_secret_value(),
        secure=settings.minio_secure,
    )
    with admin.connect() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE {database} TEMPLATE template0")
    get_document_store.cache_clear()
    get_document_storage.cache_clear()
    try:
        config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
        command.upgrade(config, "head")
        with TestClient(app) as api:
            yield api, minio, bucket
    finally:
        get_document_store.cache_clear()
        get_document_storage.cache_clear()
        try:
            with admin.connect() as connection:
                connection.exec_driver_sql(f"DROP DATABASE {database} WITH (FORCE)")
        finally:
            admin.dispose()
        if minio.bucket_exists(bucket):
            for original in minio.list_objects(bucket):
                minio.remove_object(bucket, original.object_name)
            minio.remove_bucket(bucket)


def _upload(api):
    response = api.post("/api/documents", files={"file": (FILENAME, PDF_DATA)})
    assert response.status_code == 202
    return response.json()["document_id"]


def _keys(minio, bucket):
    return {original.object_name for original in minio.list_objects(bucket)}


@contextmanager
def _worker(log_path, **env):
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, "-m", "document_worker"],
            stdout=log,
            stderr=subprocess.STDOUT,
            env={
                **os.environ,
                "RABBITMQ_PORT": "1",
                "RABBITMQ_PASSWORD": "unused-broker-fixture-password",
                **env,
            },
        )
        try:
            yield process
        finally:
            process.terminate()
            process.wait(timeout=10)


def _wait_for(predicate, worker, log):
    deadline = monotonic() + 15
    while monotonic() < deadline and worker.poll() is None:
        if predicate():
            return
        sleep(0.1)
    pytest.fail(f"Timed out waiting for cleanup. Worker output:\n{log.read_text()}")


def _records(log):
    return [
        json.loads(line)
        for line in log.splitlines()
        if line.startswith('{"timestamp":')
    ]


def test_worker_retries_storage_and_completes_deletion_without_broker(
    services, tmp_path, capsys
):
    api, minio, bucket = services
    target = _upload(api)
    other = _upload(api)
    path = f"/api/documents/{target}"
    status_url = f"{path}/deletion"

    active = api.get(status_url)
    assert active.status_code == 409
    assert active.headers["cache-control"] == "no-store"

    for _ in range(2):
        accepted = api.delete(path)
        assert accepted.status_code == 202
        assert accepted.headers["location"] == status_url
    pending = api.get(status_url)
    assert pending.status_code == 200
    assert pending.json() == {"status": "pending"}
    assert pending.headers["cache-control"] == "no-store"

    failure_log = tmp_path / "failed-worker.log"
    with _worker(failure_log, MINIO_PORT="1") as worker:
        _wait_for(
            lambda: '"event":"original_cleanup_failed"' in failure_log.read_text(),
            worker,
            failure_log,
        )
        assert api.get(status_url).json() == {"status": "pending"}
    assert _keys(minio, bucket) == {f"{target}.pdf", f"{other}.pdf"}

    success_log = tmp_path / "successful-worker.log"
    with _worker(success_log) as worker:
        _wait_for(lambda: api.get(status_url).status_code == 204, worker, success_log)
        _wait_for(
            lambda: '"event":"original_cleanup_completed"' in success_log.read_text(),
            worker,
            success_log,
        )
    complete = api.get(status_url)
    assert complete.headers["cache-control"] == "no-store"
    assert complete.content == b""
    assert api.delete(path).status_code == 204
    assert _keys(minio, bucket) == {f"{other}.pdf"}

    log = capsys.readouterr().err + failure_log.read_text() + success_log.read_text()
    for secret in (
        FILENAME,
        PDF_DATA.decode(),
        "unused-broker-fixture-password",
        IngestionSettings().minio_password.get_secret_value(),
    ):
        assert secret not in log
    events = [
        record
        for record in _records(log)
        if record.get("document_id") == target
        and record.get("event")
        in {
            "deletion_accepted",
            "original_cleanup_failed",
            "original_cleanup_completed",
        }
    ]
    accepted, failed, completed = events
    assert accepted["event"] == "deletion_accepted"
    assert failed["event"] == "original_cleanup_failed"
    assert failed["attempt"] == 1
    assert failed["error_code"] == "storage_unavailable"
    assert completed["event"] == "original_cleanup_completed"
    assert completed["attempt"] == 2


@pytest.mark.parametrize("remove_bucket", [False, True], ids=["object", "bucket"])
def test_worker_completes_cleanup_when_storage_is_already_absent(
    services, tmp_path, remove_bucket
):
    api, minio, bucket = services
    target = _upload(api)
    minio.remove_object(bucket, f"{target}.pdf")
    if remove_bucket:
        minio.remove_bucket(bucket)
    accepted = api.delete(f"/api/documents/{target}")
    assert accepted.status_code == 202
    status_url = accepted.headers["location"]

    log = tmp_path / "worker.log"
    with _worker(log) as worker:
        _wait_for(lambda: api.get(status_url).status_code == 204, worker, log)

    assert minio.bucket_exists(bucket) == (not remove_bucket)


def test_audit_protects_pending_cleanup_without_removing_any_key(services, capsys):
    api, minio, bucket = services
    pending = _upload(api)
    active = _upload(api)
    orphan = uuid4()
    DocumentStorage(IngestionSettings()).save(orphan, PDF_DATA)
    assert api.delete(f"/api/documents/{pending}").status_code == 202

    assert audit_originals.main() == 0
    assert capsys.readouterr().out == f"{orphan}.pdf\n"
    assert _keys(minio, bucket) == {f"{pending}.pdf", f"{active}.pdf", f"{orphan}.pdf"}
