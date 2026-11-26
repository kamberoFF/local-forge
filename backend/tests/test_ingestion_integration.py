import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
from io import BytesIO
from threading import Barrier
from time import monotonic, sleep
from uuid import UUID, uuid4

import aio_pika
import pymupdf
import pytest
from fastapi.testclient import TestClient
from minio import Minio
from sqlalchemy import Uuid, bindparam, create_engine, text

from document_models import DeadLetter, JobMessage, PdfErrorCode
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


def _upload(client: TestClient, data: bytes, filename="sample.pdf") -> str:
    response = client.post("/api/documents", files={"file": (filename, data)})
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


def _failure_with_notification(client: TestClient, document_id: str) -> dict:
    def observe():
        status = _status(client, document_id)
        return status if status.get("failure_notification_confirmed") else None

    return _wait_for(observe)


def _replay(client: TestClient, document_id: str, token: str):
    return client.post(
        f"/api/documents/{document_id}/replay", json={"failure_token": token}
    )


def _upload_with_id(client: TestClient, data: bytes, upload_id, filename="sample.pdf"):
    return client.post(
        "/api/documents",
        files={"file": (filename, data)},
        data={"upload_id": str(upload_id)},
    )


def _execute_sql(settings: WorkerSettings, sql: str, **params):
    engine = create_engine(settings.database_url)
    try:
        with engine.begin() as connection:
            connection.execute(text(sql), params)
    finally:
        engine.dispose()


def _request_time(settings: WorkerSettings, document_id: str):
    engine = create_engine(settings.database_url)
    try:
        with engine.connect() as connection:
            return connection.scalar(
                text(
                    "SELECT extraction_requested_at FROM documents "
                    "WHERE document_id = :id"
                ),
                {"id": document_id},
            )
    finally:
        engine.dispose()


def _lifecycle_records(log: str) -> list[dict]:
    return [
        json.loads(line)
        for line in log.splitlines()
        if line.startswith('{"timestamp":')
    ]


async def _open_channel(broker):
    return await broker.channel(publisher_confirms=True, on_return_raises=True)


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
                    text(
                        "DELETE FROM upload_attempts WHERE document_id IN :ids"
                    ).bindparams(bindparam("ids", expanding=True, type_=Uuid())),
                    {"ids": created_ids},
                )
                connection.execute(
                    text("DELETE FROM documents WHERE document_id IN :ids").bindparams(
                        bindparam("ids", expanding=True, type_=Uuid())
                    ),
                    {"ids": created_ids},
                )
        finally:
            engine.dispose()
        if client.bucket_exists(settings.minio_bucket):
            for obj in client.list_objects(settings.minio_bucket, recursive=True):
                client.remove_object(settings.minio_bucket, obj.object_name)
            client.remove_bucket(settings.minio_bucket)


def test_worker_recovers_original_after_upload_is_interrupted(
    services, tmp_path, monkeypatch, capsys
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
        assert client.get("/api/documents").json() == {"items": [], "next_cursor": None}
        assert DocumentStore(settings).reserve_dispatch() is None
        request_time = _request_time(settings, str(document_id))
        assert request_time is not None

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
            assert client.get("/api/documents").json()["items"][0][
                "document_id"
            ] == str(document_id)
            _wait_for(
                lambda: (
                    '"event":"extraction_finished"'
                    in (tmp_path / "worker.log").read_text()
                    or None
                )
            )

        store = get_document_store()
        store.confirm_upload(document_id)
        assert _request_time(settings, str(document_id)) == request_time

    api_log = capsys.readouterr().err
    worker_log = (tmp_path / "worker.log").read_text()
    reserved, unavailable = _lifecycle_records(api_log)
    confirmed, claimed, completed = _lifecycle_records(worker_log)
    assert [
        row["event"] for row in (reserved, unavailable, confirmed, claimed, completed)
    ] == [
        "upload_reserved",
        "upload_unavailable",
        "upload_confirmed",
        "extraction_claimed",
        "extraction_finished",
    ]
    assert {row["service"] for row in (reserved, unavailable)} == {"api"}
    assert {row["service"] for row in (confirmed, claimed, completed)} == {
        "extraction_worker"
    }
    assert all(
        row["document_id"] == str(document_id)
        for row in (reserved, unavailable, confirmed, claimed, completed)
    )
    assert reserved["dispatch_id"] == confirmed["dispatch_id"] == claimed["dispatch_id"]
    assert unavailable["error_code"] == "upload_unavailable"
    assert "Simulated interruption after the object write" not in api_log


def test_real_worker_recovers_and_persists_processing_outcomes(
    services, tmp_path, monkeypatch, capsys
):
    settings, minio, created_ids = services
    with pymupdf.open() as pdf:
        pdf.set_metadata({"title": "Private integration PDF metadata"})
        pdf.new_page().insert_text((72, 72), "Private stored page text")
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

        channel = runner.run(_open_channel(broker))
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
            document_id = _upload(client, data, "private-filename.pdf")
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
        retry_request_time = _request_time(settings, retry)
        for document_id in (retry, exhausted):
            minio.remove_object(settings.minio_bucket, f"{document_id}.pdf")

        with _running_worker(tmp_path):
            _wait_for_status(client, retry, "pending", 1)
            get_document_storage().save(UUID(retry), original)
            _wait_for_status(client, good, "completed", 1)
            _wait_for_status(client, retry, "completed", 2)
            assert retry_request_time is not None
            assert _request_time(settings, retry) == retry_request_time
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
            invalid_status = _failure_with_notification(client, invalid)
            _failure_with_notification(client, exhausted)
            _wait_for(
                lambda: (
                    (tmp_path / "worker.log")
                    .read_text()
                    .count('"event":"failure_notification_confirmed"')
                    == 2
                    or None
                )
            )

    api_log = capsys.readouterr().err
    worker_log = (tmp_path / "worker.log").read_text()
    records = _lifecycle_records(api_log) + _lifecycle_records(worker_log)
    reservation, confirmation, claim, failure, notification = [
        row for row in records if row["document_id"] == invalid
    ]
    assert [
        row["event"]
        for row in (reservation, confirmation, claim, failure, notification)
    ] == [
        "upload_reserved",
        "upload_confirmed",
        "extraction_claimed",
        "extraction_finished",
        "failure_notification_confirmed",
    ]
    assert {row["service"] for row in (reservation, confirmation)} == {"api"}
    assert {row["service"] for row in (claim, failure, notification)} == {
        "extraction_worker"
    }
    assert (
        len({row["dispatch_id"] for row in (reservation, confirmation, claim, failure)})
        == 1
    )
    assert failure["outcome"] == "failed"
    assert failure["error_code"] == "invalid"
    assert (
        failure["next_dispatch_id"]
        == notification["dispatch_id"]
        == invalid_status["failure_token"]
    )
    assert all(
        datetime.fromisoformat(row["timestamp"]).utcoffset() == timedelta(0)
        for row in records
    )
    assert all(
        row.keys()
        <= {
            "timestamp",
            "event",
            "service",
            "document_id",
            "dispatch_id",
            "attempt",
            "next_dispatch_id",
            "error_code",
            "outcome",
        }
        for row in records
    )
    good_events = [row["event"] for row in records if row["document_id"] == good]
    assert good_events == [
        "upload_reserved",
        "upload_confirmed",
        "extraction_claimed",
        "extraction_finished",
    ]
    recovered_retry, recovered_claim, recovered_finish = [
        row
        for row in _lifecycle_records(worker_log)
        if row["document_id"] == interrupted
    ]
    assert recovered_retry["event"] == "extraction_retry_scheduled"
    assert recovered_retry["error_code"] == "processing_interrupted"
    assert recovered_retry["attempt"] == 1
    assert recovered_retry["dispatch_id"] == str(stale.dispatch_id)
    assert recovered_retry["next_dispatch_id"] == recovered_claim["dispatch_id"]
    assert recovered_finish["outcome"] == "completed"
    for sentinel in (
        "private-filename.pdf",
        "Private stored page text",
        "Private integration PDF metadata",
    ):
        assert sentinel not in api_log + worker_log

    get_document_store.cache_clear()
    with TestClient(app) as fresh_client:
        result = fresh_client.get(f"/api/documents/{good}/extraction")
        assert result.status_code == 200
        extraction = result.json()
        assert extraction["document_id"] == good
        assert extraction["metadata"]["title"] == "Private integration PDF metadata"
        assert [
            (page["page_number"], page["text"].strip()) for page in extraction["pages"]
        ] == [
            (1, "Private stored page text"),
            (2, ""),
        ]


def test_upload_id_recovers_the_accepted_document_and_converges(services):
    _, _, created_ids = services
    original = b"%PDF-1.7\nstable upload"
    upload_id = uuid4()

    with TestClient(app) as client:
        first = _upload_with_id(client, original, upload_id)
        assert first.status_code == 202, first.text
        document_id = first.json()["document_id"]
        created_ids.append(UUID(document_id))
        assert first.headers["location"] == f"/api/documents/{document_id}"

        accepted = client.get(f"/api/documents/uploads/{upload_id}")
        assert accepted.status_code == 200
        assert accepted.json() == {
            "status": "accepted",
            "document_id": document_id,
        }
        assert accepted.headers["cache-control"] == "no-store"

        replay = _upload_with_id(client, original, upload_id)
        assert replay.status_code == 202, replay.text
        assert replay.json()["document_id"] == document_id
        assert replay.headers["location"] == f"/api/documents/{document_id}"

        assert client.get(f"/api/documents/uploads/{uuid4()}").json() == {
            "status": "absent"
        }

        other = _upload(client, original)
        created_ids.append(UUID(other))
        assert other != document_id
        assert client.get(f"/api/documents/{document_id}").status_code == 200


def test_upload_id_replays_after_a_partial_write(services, monkeypatch):
    settings, minio, created_ids = services
    original = b"%PDF-1.7\npartial write"
    upload_id = uuid4()
    storage = get_document_storage()
    save = storage.save

    def interrupt_after_write(document_id, data):
        created_ids.append(document_id)
        save(document_id, data)
        raise DocumentStorageError("Simulated interruption after the object write.")

    with TestClient(app) as client:
        with monkeypatch.context() as fault:
            fault.setattr(storage, "save", interrupt_after_write)
            interrupted = _upload_with_id(client, original, upload_id)
        assert interrupted.status_code == 503
        (document_id,) = created_ids
        assert client.get(f"/api/documents/uploads/{upload_id}").json() == {
            "status": "pending"
        }

        retry = _upload_with_id(client, original, upload_id)
        assert retry.status_code == 202, retry.text
        assert retry.json()["document_id"] == str(document_id)
        assert client.get(f"/api/documents/uploads/{upload_id}").json() == {
            "status": "accepted",
            "document_id": str(document_id),
        }
        assert minio.stat_object(
            settings.minio_bucket, f"{document_id}.pdf"
        ).size == len(original)


def test_upload_id_rejects_a_different_payload(services):
    _, _, created_ids = services
    original = b"%PDF-1.7\noriginal payload"
    upload_id = uuid4()

    with TestClient(app) as client:
        first = _upload_with_id(client, original, upload_id)
        assert first.status_code == 202, first.text
        document_id = first.json()["document_id"]
        created_ids.append(UUID(document_id))

        conflict = _upload_with_id(client, b"%PDF-1.7\ndifferent payload", upload_id)
        assert conflict.status_code == 409
        assert conflict.json() == {
            "detail": "This upload ID was already used for a different file."
        }
        assert client.get(f"/api/documents/uploads/{upload_id}").json() == {
            "status": "accepted",
            "document_id": document_id,
        }
        assert client.get(f"/api/documents/{document_id}").status_code == 200


def test_concurrent_uploads_with_the_same_id_converge(services, monkeypatch):
    _, _, created_ids = services
    original = b"%PDF-1.7\nconcurrent upload"
    upload_id = uuid4()
    start = Barrier(4, timeout=10)
    reserved = Barrier(4, timeout=10)
    store = get_document_store()
    storage = get_document_storage()
    reserve = store.reserve_upload
    save = storage.save
    writes = []

    def reserve_before_any_write(*args, **kwargs):
        reservation = reserve(*args, **kwargs)
        reserved.wait()
        return reservation

    def record_write(document_id, data):
        writes.append(document_id)
        save(document_id, data)

    monkeypatch.setattr(store, "reserve_upload", reserve_before_any_write)
    monkeypatch.setattr(storage, "save", record_write)

    with TestClient(app) as client:

        def request(_):
            start.wait()
            return _upload_with_id(client, original, upload_id)

        with ThreadPoolExecutor(max_workers=4) as requests:
            responses = list(requests.map(request, range(4)))

    assert {response.status_code for response in responses} == {202}
    document_ids = {response.json()["document_id"] for response in responses}
    assert len(document_ids) == 1
    created_ids.append(UUID(document_ids.pop()))
    assert writes == created_ids


def test_deleted_upload_id_stays_closed(services):
    _, _, created_ids = services
    original = b"%PDF-1.7\ndeleted upload"
    upload_id = uuid4()

    with TestClient(app) as client:
        first = _upload_with_id(client, original, upload_id)
        assert first.status_code == 202, first.text
        document_id = first.json()["document_id"]
        created_ids.append(UUID(document_id))

        deleted = client.delete(f"/api/documents/{document_id}")
        assert deleted.status_code == 202
        assert client.get(f"/api/documents/uploads/{upload_id}").json() == {
            "status": "absent"
        }

        retry = _upload_with_id(client, original, upload_id)
        assert retry.status_code == 410
        assert retry.json() == {"detail": "This upload attempt was deleted."}
        assert client.get(f"/api/documents/{document_id}").status_code == 404


def test_collection_pages_tied_and_undated_uploads_during_new_upload(services):
    settings, _, created_ids = services
    original = b"%PDF-1.7\nfixture"

    with TestClient(app) as client:
        empty = client.get("/api/documents")
        assert empty.status_code == 200
        assert empty.headers["cache-control"] == "no-store"
        assert empty.json() == {"items": [], "next_cursor": None}

        reserved_id = uuid4()
        created_ids.append(reserved_id)
        DocumentStore(settings).reserve_upload(
            reserved_id, "reserved.pdf", len(original)
        )
        assert _status(client, str(reserved_id))["status"] == "pending"

        first = _upload(client, original)
        created_ids.append(UUID(first))
        single = client.get("/api/documents?limit=1").json()
        assert single["next_cursor"] is None
        assert [item["document_id"] for item in single["items"]] == [first]

        saved = [first]
        for _ in range(5):
            document_id = _upload(client, original)
            created_ids.append(UUID(document_id))
            saved.append(document_id)
        dated, undated = saved[:3], saved[3:]
        for document_id in dated:
            _execute_sql(
                settings,
                "UPDATE documents SET uploaded_at = '2024-01-01T12:00:00Z' "
                "WHERE document_id = :id",
                id=document_id,
            )
        for document_id in undated:
            _execute_sql(
                settings,
                "UPDATE documents SET uploaded_at = NULL WHERE document_id = :id",
                id=document_id,
            )

        response = client.get("/api/documents?limit=2")
        assert response.status_code == 200, response.text
        page = response.json()
        collected = []
        sizes = []
        new_document = _upload(client, original)
        created_ids.append(UUID(new_document))
        for _ in range(3):
            sizes.append(len(page["items"]))
            for summary in page["items"]:
                assert summary.keys() == {
                    "document_id",
                    "filename",
                    "byte_size",
                    "status",
                    "attempts",
                    "page_count",
                    "error_code",
                    "index",
                }
                collected.append(summary["document_id"])
            if page["next_cursor"] is None:
                break
            response = client.get(
                "/api/documents", params={"limit": 2, "cursor": page["next_cursor"]}
            )
            assert response.status_code == 200, response.text
            page = response.json()
        assert sizes == [2, 2, 2]
        assert page["next_cursor"] is None
        assert collected == sorted(dated, reverse=True) + sorted(undated, reverse=True)
        refreshed = client.get("/api/documents?limit=1").json()
        assert refreshed["items"][0]["document_id"] == new_document
        assert (
            client.get(
                "/api/documents?limit=2",
                params={
                    "cursor": client.get("/api/documents?limit=5").json()[
                        "next_cursor"
                    ],
                },
            ).json()["next_cursor"]
            is None
        )

        get_document_store.cache_clear()
        with pytest.MonkeyPatch.context() as fault:
            fault.setenv("POSTGRES_PORT", "1")
            response = client.get("/api/documents")
            assert response.status_code == 503
            assert response.json() == {"detail": "Document services are unavailable."}
        get_document_store.cache_clear()


def test_failed_replay_rejects_pending_notification_duplicates_and_stale_jobs(
    services, tmp_path, capsys
):
    settings, _, created_ids = services
    original = b"%PDF-1.7\ntruncated"
    store = DocumentStore(settings)

    with TestClient(app) as client, asyncio.Runner() as runner, ExitStack() as cleanup:
        invalid = _upload(client, original)
        created_ids.append(UUID(invalid))
        original_request_time = _request_time(settings, invalid)
        missing = _replay(client, str(uuid4()), str(uuid4()))
        assert missing.status_code == 404
        assert _replay(client, invalid, str(uuid4())).status_code == 409
        old_job = store.reserve_dispatch()
        assert isinstance(old_job, JobMessage)
        assert store.claim(old_job, timedelta(seconds=30)) is not None
        store.finish(old_job, PdfErrorCode.INVALID)
        failure = _status(client, invalid)
        token = failure["failure_token"]
        assert failure["error_code"] == "invalid"
        assert failure["failure_notification_confirmed"] is False
        assert _replay(client, invalid, token).status_code == 409
        with _running_worker(tmp_path):
            assert _failure_with_notification(client, invalid)["failure_token"] == token
        assert _replay(client, invalid, str(uuid4())).status_code == 409

        start = Barrier(2, timeout=5)

        def request_replay(_):
            start.wait()
            return _replay(client, invalid, token)

        with ThreadPoolExecutor(max_workers=2) as requests:
            responses = list(requests.map(request_replay, range(2)))
        assert sorted(response.status_code for response in responses) == [202, 409]
        accepted = next(
            response for response in responses if response.status_code == 202
        )
        assert accepted.headers["location"] == f"/api/documents/{invalid}"
        assert accepted.json() == {
            "document_id": invalid,
            "filename": "sample.pdf",
            "byte_size": len(original),
            "status": "pending",
            "attempts": 0,
            "page_count": None,
            "error_code": None,
        }
        assert "failure_token" not in _status(client, invalid)
        replay_time = _request_time(settings, invalid)
        assert original_request_time < replay_time
        (_, _, replay_record) = _lifecycle_records(capsys.readouterr().err)
        assert replay_record["event"] == "extraction_replay_accepted"
        assert replay_record["document_id"] == invalid
        assert replay_record["dispatch_id"] == token
        assert datetime.fromisoformat(replay_record["timestamp"]) == replay_time

        # Hold the new dispatch so the real worker sees the stale delivery first.
        _execute_sql(
            settings,
            "UPDATE documents SET dispatch_at = clock_timestamp() + interval '1 minute' "
            "WHERE document_id = :id",
            id=invalid,
        )
        broker = runner.run(connect_broker(settings))
        cleanup.callback(lambda: runner.run(broker.close()))
        channel = runner.run(_open_channel(broker))
        runner.run(
            channel.default_exchange.publish(
                aio_pika.Message(old_job.model_dump_json().encode()),
                routing_key=WORK_QUEUE,
                mandatory=True,
            )
        )
        store.confirm_dead_letter(
            DeadLetter(
                document_id=UUID(invalid),
                dispatch_id=UUID(token),
                attempts=1,
                error_code=PdfErrorCode.INVALID,
            )
        )
        with _running_worker(tmp_path):
            worker_log = tmp_path / "worker.log"
            _wait_for(
                lambda: (
                    "Listening for PDF processing jobs." in worker_log.read_text()
                    or None
                )
            )
            # A one-message marker enqueued behind the stale delivery also goes through
            # the worker. Its dead letter proves the earlier delivery was handled.
            runner.run(
                channel.default_exchange.publish(
                    aio_pika.Message(b"invalid-marker"),
                    routing_key=WORK_QUEUE,
                    mandatory=True,
                )
            )
            letters = runner.run(channel.declare_queue(DEAD_LETTER_QUEUE, durable=True))

            def saw_marker():
                delivery = runner.run(letters.get(fail=False, timeout=5))
                if delivery is None:
                    return None
                runner.run(delivery.ack())
                return (
                    json.loads(delivery.body)["error_code"] == "invalid_job_message"
                    or None
                )

            _wait_for(saw_marker)
            assert _status(client, invalid)["attempts"] == 0
            (diagnostic,) = _lifecycle_records(worker_log.read_text())
            assert (
                diagnostic["event"] == diagnostic["error_code"] == "invalid_job_message"
            )
            assert diagnostic.keys() == {"timestamp", "event", "service", "error_code"}
            assert "invalid-marker" not in worker_log.read_text()
            _execute_sql(
                settings,
                "UPDATE documents SET dispatch_at = clock_timestamp() "
                "WHERE document_id = :id AND dispatch_at IS NOT NULL",
                id=invalid,
            )
            next_failure = _failure_with_notification(client, invalid)
            assert next_failure["attempts"] == 1
            assert next_failure["error_code"] == "invalid"
            assert next_failure["failure_token"] != token
            assert _request_time(settings, invalid) == replay_time
            assert _replay(client, invalid, token).status_code == 409
        assert (
            _replay(client, invalid, next_failure["failure_token"]).status_code == 202
        )
        current_job = store.reserve_dispatch()
        assert isinstance(current_job, JobMessage)
        claim = next(
            row
            for row in _lifecycle_records(worker_log.read_text())
            if row["event"] == "extraction_claimed"
        )
        assert replay_record["next_dispatch_id"] == claim["dispatch_id"]
        assert store.claim(current_job, timedelta(seconds=30))
        store.finish(old_job, PdfErrorCode.INVALID)
        assert _status(client, invalid)["status"] == "processing"
        assert get_document_storage().load(UUID(invalid), len(original)) == original


def test_transient_failure_replays_with_the_same_original_after_broker_outage(
    services, tmp_path, monkeypatch
):
    _, _, created_ids = services
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Replay recovered original")
        original = pdf.tobytes()

    with TestClient(app) as client:
        document_id = _upload(client, original)
        created_ids.append(UUID(document_id))
        with monkeypatch.context() as fault:
            fault.setenv("DOCUMENTS_EXTRACTION_TIMEOUT_SECONDS", "0.001")
            with _running_worker(tmp_path):
                failure = _failure_with_notification(client, document_id)
        assert failure["error_code"] == "processing_unavailable"
        assert failure["attempts"] == 3
        assert get_document_storage().load(UUID(document_id), len(original)) == original

        with monkeypatch.context() as disconnected:
            disconnected.setenv("RABBITMQ_PORT", "1")
            with _running_worker(tmp_path):
                _wait_for(
                    lambda: (
                        "Worker connection interrupted"
                        in (tmp_path / "worker.log").read_text()
                        or None
                    )
                )
                accepted = _replay(client, document_id, failure["failure_token"])
                assert accepted.status_code == 202
                pending = _status(client, document_id)
                assert pending["status"] == "pending"
                assert pending["attempts"] == 0

        with _running_worker(tmp_path):
            _wait_for_status(client, document_id, "completed", 1)
        result = client.get(f"/api/documents/{document_id}/extraction")
        assert result.status_code == 200
        assert result.json()["document_id"] == document_id
        assert result.json()["pages"][0]["text"].strip() == "Replay recovered original"
        assert get_document_storage().load(UUID(document_id), len(original)) == original


def test_originals_audit_preserves_every_object_on_success_and_interruption(services):
    settings, minio, created_ids = services
    store = DocumentStore(settings)
    minio.make_bucket(settings.minio_bucket)

    def audit(*command, **env):
        return subprocess.run(
            [sys.executable, *(command or ("-m", "audit_originals"))],
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, **env},
        )

    empty = audit()
    assert (empty.returncode, empty.stdout, empty.stderr) == (0, "", "")
    absent = audit(MINIO_BUCKET=f"missing-{uuid4().hex}")
    assert (absent.returncode, absent.stdout, absent.stderr) == (0, "", "")

    confirmed, failed, reserved = [uuid4() for _ in range(3)]
    created_ids.extend((confirmed, failed, reserved))
    data = b"Original bytes"
    for document_id in (confirmed, failed, reserved):
        store.reserve_upload(document_id, "fixture.pdf", len(data))
    store.confirm_upload(failed)
    job = store.reserve_dispatch()
    assert isinstance(job, JobMessage) and job.document_id == failed
    assert store.claim(job, timedelta(seconds=30))
    store.finish(job, PdfErrorCode.INVALID)
    store.confirm_upload(confirmed)

    orphans = [f"{UUID(int=index)}.pdf" for index in (1, 2)]
    keys = {
        *orphans,
        "notes.txt",
        f"backup/{uuid4()}.pdf",
        f"{str(uuid4()).upper()}.pdf",
        *(f"{document_id}.pdf" for document_id in (confirmed, failed, reserved)),
    }
    for key in keys:
        minio.put_object(settings.minio_bucket, key, BytesIO(data), len(data))

    def snapshot():
        return {
            obj.object_name: (obj.etag, obj.size)
            for obj in minio.list_objects(settings.minio_bucket, recursive=True)
        }

    before = snapshot()
    assert before.keys() == keys
    result = audit()
    assert (result.returncode, result.stdout.splitlines(), result.stderr) == (
        0,
        orphans,
        "",
    )
    assert snapshot() == before

    interrupted = audit(
        "-c",
        """
import audit_originals
from document_store import DocumentStore

class InterruptedStore(DocumentStore):
    calls = 0

    def existing_document_ids(self, ids):
        self.calls += 1
        if self.calls == 2:
            raise KeyboardInterrupt
        return super().existing_document_ids(ids)

audit_originals.BATCH_SIZE = 1
audit_originals.DocumentStore = InterruptedStore
raise SystemExit(audit_originals.main())
""",
    )
    assert interrupted.returncode == 130
    assert interrupted.stdout.splitlines() == [orphans[0]]
    assert "incomplete" in interrupted.stderr
    assert snapshot() == before

    for env in ({"MINIO_PORT": "1"}, {"POSTGRES_PORT": "1"}):
        result = audit(**env)
        assert (result.returncode, result.stdout) == (1, "")
        assert (
            result.stderr.strip()
            == "Originals audit could not finish. Any output is incomplete."
        )
