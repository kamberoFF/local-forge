import asyncio
import json
import os
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from time import monotonic, sleep
from uuid import UUID, uuid4

import aio_pika
import pymupdf
import pytest
from fastapi.testclient import TestClient
from minio import Minio
from sqlalchemy import Uuid, bindparam, create_engine, text

from document_models import PdfErrorCode
from document_settings import WorkerSettings
from document_storage import DocumentStorageError
from document_store import DocumentStore
from document_worker import DEAD_LETTER_QUEUE, WORK_QUEUE, connect_broker
from ingestion import get_document_storage, get_document_store
from main import app

pytestmark = pytest.mark.skipif(
    os.getenv("DOCUMENTS_RUN_INTEGRATION") != "1",
    reason="requires an isolated, migrated PostgreSQL, MinIO, and RabbitMQ stack",
)


def _wait_for(observe, *, timeout=25):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        value = observe()
        if value is not None:
            return value
        sleep(0.1)
    pytest.fail("Timed out waiting for document processing.")


def _upload(client: TestClient, data: bytes) -> str:
    response = client.post("/api/documents", files={"file": ("sample.pdf", data)})
    assert response.status_code == 202, response.text
    document_id = response.json()["document_id"]
    assert response.headers["location"] == f"/api/documents/{document_id}"
    assert response.json()["status"] == "pending"
    return document_id


def _status(client: TestClient, document_id: str) -> dict:
    response = client.get(f"/api/documents/{document_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _wait_for_status(client: TestClient, document_id: str, state: str, attempts: int):
    def observe():
        status = _status(client, document_id)
        if status["status"] == state and status["attempts"] == attempts:
            return status
        return None

    return _wait_for(observe)


@contextmanager
def _running_worker(tmp_path):
    with (tmp_path / "worker.log").open("w+") as log:
        worker = subprocess.Popen(
            [
                sys.executable,
                "-W",
                "error::DeprecationWarning",
                "-m",
                "document_worker",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            yield
        except BaseException:
            log.seek(0)
            print(log.read())
            raise
        finally:
            worker.terminate()
            worker.wait(timeout=10)


@pytest.fixture
def services(monkeypatch):
    monkeypatch.setenv("MINIO_BUCKET", f"test-documents-{uuid4().hex}")
    settings = WorkerSettings()
    client = Minio(
        f"{settings.minio_host}:{settings.minio_port}",
        access_key=settings.minio_user,
        secret_key=settings.minio_password.get_secret_value(),
        secure=settings.minio_secure,
    )
    created_ids: list[UUID] = []
    get_document_store.cache_clear()
    get_document_storage.cache_clear()
    try:
        yield settings, client, created_ids
    finally:
        get_document_store.cache_clear()
        get_document_storage.cache_clear()
        engine = create_engine(settings.database_url)
        try:
            with engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM documents WHERE document_id IN :ids").bindparams(
                        bindparam("ids", expanding=True, type_=Uuid())
                    ),
                    {"ids": created_ids},
                )
        finally:
            engine.dispose()
        if client.bucket_exists(settings.minio_bucket):
            for obj in client.list_objects(settings.minio_bucket):
                client.remove_object(settings.minio_bucket, obj.object_name)
            client.remove_bucket(settings.minio_bucket)


def test_worker_recovers_original_after_upload_is_interrupted(
    services, tmp_path, monkeypatch
):
    settings, minio, created_ids = services
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Recovered original")
        original = pdf.tobytes()

    storage = get_document_storage()
    save = storage.save

    def interrupt_after_write(document_id, data):
        created_ids.append(document_id)
        save(document_id, data)
        raise DocumentStorageError("Simulated interruption after the object write.")

    with TestClient(app) as client:
        with monkeypatch.context() as fault:
            fault.setattr(storage, "save", interrupt_after_write)
            response = client.post(
                "/api/documents", files={"file": ("sample.pdf", original)}
            )
        assert response.status_code == 503
        (document_id,) = created_ids
        assert minio.stat_object(
            settings.minio_bucket, f"{document_id}.pdf"
        ).size == len(original)
        assert _status(client, str(document_id))["attempts"] == 0
        assert DocumentStore(settings).reserve_dispatch() is None

        engine = create_engine(settings.database_url)
        try:
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE documents SET upload_check_at = clock_timestamp() "
                        "WHERE document_id = :document_id"
                    ),
                    {"document_id": document_id},
                )
        finally:
            engine.dispose()

        with _running_worker(tmp_path):
            _wait_for_status(client, str(document_id), "completed", 1)
            result = client.get(f"/api/documents/{document_id}/extraction")
            assert result.status_code == 200
            assert result.json()["pages"][0]["text"].strip() == "Recovered original"


def test_real_worker_recovers_and_persists_processing_outcomes(
    services, tmp_path, monkeypatch
):
    settings, minio, created_ids = services
    with pymupdf.open() as pdf:
        pdf.set_metadata({"title": "Integration PDF"})
        pdf.new_page().insert_text((72, 72), "Stored page")
        pdf.new_page()
        original = pdf.tobytes()

    store = DocumentStore(settings)
    with (
        TestClient(app) as client,
        asyncio.Runner() as runner,
        ExitStack() as cleanup,
    ):
        broker = runner.run(connect_broker(settings))
        cleanup.callback(lambda: runner.run(broker.close()))

        async def open_channel():
            return await broker.channel(publisher_confirms=True, on_return_raises=True)

        channel = runner.run(open_channel())
        runner.run(channel.declare_queue(WORK_QUEUE, durable=True))
        dead_letters = runner.run(
            channel.declare_queue(DEAD_LETTER_QUEUE, durable=True)
        )

        with monkeypatch.context() as fault:
            fault.setenv("POSTGRES_PORT", "1")
            response = client.post(
                "/api/documents", files={"file": ("sample.pdf", original)}
            )
            assert response.status_code == 503
            assert not minio.bucket_exists(settings.minio_bucket)
        get_document_store.cache_clear()

        def upload(data):
            document_id = _upload(client, data)
            created_ids.append(UUID(document_id))
            return document_id

        assert client.get(f"/api/documents/{uuid4()}").status_code == 404
        good = upload(original)
        assert client.get(f"/api/documents/{good}/extraction").status_code == 409
        response = minio.get_object(settings.minio_bucket, f"{good}.pdf")
        try:
            assert response.read() == original
        finally:
            response.close()
            response.release_conn()

        # Simulate a publisher delivering the same message twice around a confirm.
        message = store.reserve_dispatch()
        assert str(message.document_id) == good
        for _ in range(2):
            runner.run(
                channel.default_exchange.publish(
                    aio_pika.Message(
                        message.model_dump_json().encode(),
                        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
                    ),
                    routing_key=WORK_QUEUE,
                    mandatory=True,
                    timeout=10,
                )
            )

        # Simulate a crashed worker and ensure an expired producer cannot write.
        interrupted = upload(original)
        stale = store.reserve_dispatch()
        assert str(stale.document_id) == interrupted
        assert store.claim(stale, timedelta(seconds=-1)) is not None
        store.finish(stale, PdfErrorCode.INVALID)
        assert _status(client, interrupted)["status"] == "processing"

        invalid = upload(b"%PDF-1.7\ntruncated")
        retry = upload(original)
        exhausted = upload(original)
        for document_id in (retry, exhausted):
            minio.remove_object(settings.minio_bucket, f"{document_id}.pdf")

        with _running_worker(tmp_path):
            _wait_for_status(client, retry, "pending", 1)
            get_document_storage().save(UUID(retry), original)
            _wait_for_status(client, good, "completed", 1)
            _wait_for_status(client, retry, "completed", 2)
            _wait_for_status(client, interrupted, "completed", 2)
            failure = _wait_for_status(client, invalid, "failed", 1)
            assert failure["error_code"] == "invalid"
            failure = _wait_for_status(client, exhausted, "failed", 3)
            assert failure["error_code"] == "processing_unavailable"

            expected = {
                invalid: ("invalid", 1),
                exhausted: ("processing_unavailable", 3),
            }

            def read_dead_letters():
                delivery = runner.run(dead_letters.get(fail=False, timeout=5))
                if delivery is None:
                    return None
                letter = json.loads(delivery.body)
                if letter.get("document_id") in expected:
                    code, attempts = expected.pop(letter["document_id"])
                    assert (letter["error_code"], letter["attempts"]) == (
                        code,
                        attempts,
                    )
                    runner.run(delivery.ack())
                return True if not expected else None

            _wait_for(read_dead_letters)

    get_document_store.cache_clear()
    with TestClient(app) as fresh_client:
        result = fresh_client.get(f"/api/documents/{good}/extraction")
        assert result.status_code == 200
        extraction = result.json()
        assert extraction["document_id"] == good
        assert extraction["metadata"]["title"] == "Integration PDF"
        assert [
            (page["page_number"], page["text"].strip()) for page in extraction["pages"]
        ] == [
            (1, "Stored page"),
            (2, ""),
        ]
