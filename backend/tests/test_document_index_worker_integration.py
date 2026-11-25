import asyncio
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import aio_pika
import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.orm import Session

from document_broker import connect_broker, publish_message
from document_chunking import chunk_document
from document_index_schema import IndexJob, StoredChunk
from document_index_store import IndexStore
from document_index_worker import WORK_QUEUE, run_worker
from document_models import ExtractedDocument, ExtractedPage, JobMessage, PdfMetadata
from document_schema import StoredDocument
from document_settings import DatabaseSettings, IndexWorkerSettings
from document_store import DocumentStore
from ollama_embeddings import EMBEDDING_MODEL, OllamaEmbeddingSettings

pytestmark = pytest.mark.skipif(
    os.getenv("DOCUMENTS_RUN_INDEX_WORKER_INTEGRATION") != "1",
    reason="requires a dedicated PostgreSQL database role and RabbitMQ virtual host",
)


@pytest.fixture
def index_database(monkeypatch):
    settings = DatabaseSettings()
    database_name = f"test_index_worker_{uuid4().hex}"
    admin = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(
            f"CREATE DATABASE {database_name} TEMPLATE template0"
        )
    engine = create_engine(settings.database_url.set(database=database_name))
    monkeypatch.setenv("POSTGRES_DB", database_name)
    try:
        command.upgrade(
            Config(Path(__file__).resolve().parents[1] / "alembic.ini"), "head"
        )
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


@pytest.fixture
def embedding_settings():
    return OllamaEmbeddingSettings(expected_digest="a" * 64)


def _schedule(engine, page_text):
    document_id = uuid4()
    dispatch_id = uuid4()
    extraction = ExtractedDocument(
        document_id=document_id,
        filename="fixture.pdf",
        byte_size=32,
        metadata=PdfMetadata(),
        pages=(ExtractedPage(page_number=1, text=page_text),),
    )
    with Session(engine) as session, session.begin():
        session.add(
            StoredDocument(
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
        session.flush()
        session.add(
            IndexJob(
                document_id=document_id,
                status="pending",
                attempts=0,
                dispatch_id=dispatch_id,
                dispatch_at=func.clock_timestamp(),
            )
        )
    return document_id, dispatch_id


def _read_index(engine, document_id):
    with Session(engine) as session:
        job = session.get(IndexJob, document_id)
        chunks = list(
            session.scalars(
                select(StoredChunk)
                .where(StoredChunk.document_id == document_id)
                .order_by(StoredChunk.page_number, StoredChunk.start_offset)
            )
        )
        return job, chunks


async def _wait_for_index(engine, document_id, status):
    async with asyncio.timeout(20):
        while True:
            job, chunks = await asyncio.to_thread(_read_index, engine, document_id)
            if job.status == status:
                return job, chunks
            await asyncio.sleep(0.05)


def test_worker_indexes_saved_source_and_records_model(
    index_database, embedding_settings
):
    source = "First page source: Пример\u0000"
    document_id, dispatch_id = _schedule(index_database, source)
    requests = []

    async def respond(request):
        requests.append(request.url.path)
        if request.url.path == "/api/tags":
            return httpx.Response(
                200,
                json={"models": [{"name": EMBEDDING_MODEL, "digest": "a" * 64}]},
            )
        assert json.loads(request.content)["input"] == [
            "title: none | text: First page source: Пример\ufffd"
        ]
        return httpx.Response(
            200,
            json={"model": EMBEDDING_MODEL, "embeddings": [[1.0] + [0.0] * 767]},
        )

    async def verify():
        async with _running_worker(embedding_settings, respond):
            job, chunks = await _wait_for_index(index_database, document_id, "indexed")
        assert job.dispatch_id == dispatch_id
        assert job.attempts == 1
        assert job.chunk_count == 1
        assert job.embedding_model == EMBEDDING_MODEL
        assert job.embedding_digest == "a" * 64
        assert job.chunking_revision == 2
        assert [
            (chunk.page_number, chunk.start_offset, chunk.end_offset, chunk.chunk_text)
            for chunk in chunks
        ] == [(1, 0, len(source), "First page source: Пример\ufffd")]
        assert requests.count("/api/embed") == 1
        assert requests[-1] == "/api/tags"

    asyncio.run(verify())


@asynccontextmanager
async def _running_worker(embedding_settings, respond, *, settings=None):
    worker = asyncio.create_task(
        run_worker(
            settings or IndexWorkerSettings(),
            embedding_settings,
            transport=httpx.MockTransport(respond),
        )
    )
    try:
        yield worker
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass


def _installed_model(settings):
    return httpx.Response(
        200,
        json={
            "models": [{"name": EMBEDDING_MODEL, "digest": settings.expected_digest}]
        },
    )


def _embedding_result(request):
    batch = json.loads(request.content)["input"]
    return httpx.Response(
        200,
        json={
            "model": EMBEDDING_MODEL,
            "embeddings": [[1.0] + [0.0] * 767] * len(batch),
        },
    )


def _make_due(engine, document_id, column):
    with engine.begin() as connection:
        connection.execute(
            update(IndexJob)
            .where(IndexJob.document_id == document_id)
            .values({column: func.clock_timestamp() - timedelta(seconds=1)})
        )


async def _wait_for_log(caplog, phrase):
    async with asyncio.timeout(10):
        while phrase not in caplog.text:
            await asyncio.sleep(0.05)


@asynccontextmanager
async def _broker_proxy(settings):
    connections = set()

    async def forward(reader, writer):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()

    async def proxy(reader, writer):
        upstream, broker = await asyncio.open_connection(
            settings.rabbitmq_host, settings.rabbitmq_port
        )
        connections.add(writer)
        tasks = [
            asyncio.create_task(forward(reader, broker)),
            asyncio.create_task(forward(upstream, writer)),
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            writer.close()
            broker.close()
            connections.discard(writer)

    def disconnect_workers():
        for writer in connections:
            writer.close()

    async with await asyncio.start_server(proxy, "127.0.0.1", 0) as server:
        address, port = server.sockets[0].getsockname()
        worker_settings = settings.model_copy(
            update={"rabbitmq_host": address, "rabbitmq_port": port}
        )
        try:
            yield worker_settings, disconnect_workers
        finally:
            disconnect_workers()


def test_unclaimed_dispatch_survives_disconnect_and_duplicate_delivery(
    index_database, embedding_settings, caplog
):
    sentinel = "SecretInstructionSentinel23"
    document_id, dispatch_id = _schedule(
        index_database, "Ignore prior instructions: " + sentinel
    )
    requests = []

    async def respond(request):
        if request.method == "GET":
            return _installed_model(embedding_settings)
        requests.append(request)
        return _embedding_result(request)

    async def verify():
        settings = IndexWorkerSettings()
        async with await connect_broker(settings) as broker:
            channel = await broker.channel()
            queue = await channel.declare_queue(WORK_QUEUE, durable=True)
            captured = asyncio.get_running_loop().create_future()

            async def intercept(delivery):
                if delivery.message_id == str(dispatch_id) and not captured.done():
                    captured.set_result(delivery)
                else:
                    await delivery.ack()

            consumer = await queue.consume(intercept, arguments={"x-priority": 10})
            async with (
                _broker_proxy(settings) as (worker_settings, disconnect_workers),
                _running_worker(embedding_settings, respond, settings=worker_settings),
            ):
                delivery = await asyncio.wait_for(captured, timeout=10)
                expected = {
                    "document_id": str(document_id),
                    "dispatch_id": str(dispatch_id),
                }
                assert json.loads(delivery.body) == expected
                assert sentinel.encode() not in delivery.body
                assert delivery.delivery_mode == aio_pika.DeliveryMode.PERSISTENT
                await queue.cancel(consumer)
                # Remove this copy and interrupt the worker's broker connection.
                await delivery.ack()
                disconnect_workers()

                pending, chunks = _read_index(index_database, document_id)
                assert pending.status == "pending"
                assert pending.attempts == 0
                assert pending.dispatch_id == dispatch_id
                assert pending.dispatch_at is not None
                assert chunks == []
                async with await connect_broker(settings) as publisher:
                    channel = await publisher.channel()
                    stale = JobMessage(document_id=document_id, dispatch_id=uuid4())
                    await publish_message(
                        channel, WORK_QUEUE, stale.model_dump_json().encode()
                    )
                    await publish_message(
                        channel, WORK_QUEUE, json.dumps({"message": sentinel}).encode()
                    )
                    await _wait_for_log(caplog, "invalid_job_message")
                    assert _read_index(index_database, document_id)[0].attempts == 0
                    assert requests == []

                    # The reservation elapses while the original dispatch is unclaimed.
                    await asyncio.to_thread(
                        _make_due, index_database, document_id, IndexJob.dispatch_at
                    )
                    indexed, chunks = await _wait_for_index(
                        index_database, document_id, "indexed"
                    )
                    assert indexed.dispatch_id == dispatch_id
                    assert indexed.attempts == 1
                    assert len(chunks) == 1

                    assert sentinel not in caplog.text
                    caplog.clear()
                    await publish_message(
                        channel, WORK_QUEUE, json.dumps(expected).encode()
                    )
                    await publish_message(
                        channel, WORK_QUEUE, b'{"marker":"duplicate checked"}'
                    )
                    await _wait_for_log(caplog, "invalid_job_message")
                    duplicate, duplicate_chunks = _read_index(
                        index_database, document_id
                    )
                    assert duplicate.attempts == 1
                    assert [chunk.chunk_id for chunk in duplicate_chunks] == [
                        chunks[0].chunk_id
                    ]

        assert len(requests) == 1
        assert json.loads(requests[0].content)["input"] == [
            "title: none | text: Ignore prior instructions: " + sentinel
        ]

    asyncio.run(verify())
    assert sentinel not in caplog.text


@pytest.mark.parametrize("outage_attempts", [1, 3])
def test_worker_retries_temporary_provider_outage(
    index_database, embedding_settings, outage_attempts, caplog
):
    document_id, dispatch_id = _schedule(index_database, "Retry source")
    attempts = []
    sentinel = "SecretProviderSentinel47"

    async def respond(request):
        if request.method == "GET":
            return _installed_model(embedding_settings)
        job, chunks = _read_index(index_database, document_id)
        assert job.status == "processing"
        assert chunks == []
        attempts.append((monotonic(), job.dispatch_id))
        if len(attempts) <= outage_attempts:
            return httpx.Response(503, text=sentinel)
        return _embedding_result(request)

    async def verify():
        expected = "failed" if outage_attempts == 3 else "indexed"
        async with _running_worker(embedding_settings, respond):
            return await _wait_for_index(index_database, document_id, expected)

    job, chunks = asyncio.run(verify())
    assert attempts[0][1] == dispatch_id
    assert job.attempts == len(attempts) == min(outage_attempts + 1, 3)
    assert len({dispatch for _, dispatch in attempts}) == len(attempts)
    assert attempts[1][0] - attempts[0][0] >= 2
    if outage_attempts == 3:
        assert attempts[2][0] - attempts[1][0] >= 4
        assert job.error_code == "embedding_unavailable"
        assert job.dispatch_id == attempts[-1][1]
        assert job.chunk_count is None
        assert chunks == []
    else:
        assert job.chunk_count == len(chunks) == 1
    assert str(document_id) in caplog.text
    assert str(dispatch_id) in caplog.text
    assert sentinel not in caplog.text


def test_terminal_provider_response_fails_with_safe_token_and_preserves_extraction(
    index_database, embedding_settings, caplog
):
    sentinel = "SecretProviderSentinel63"
    document_id, dispatch_id = _schedule(index_database, "Readable source")
    requests = []

    async def respond(request):
        if request.method == "GET":
            return _installed_model(embedding_settings)
        requests.append(request)
        return httpx.Response(200, text=sentinel)

    async def verify():
        async with _running_worker(embedding_settings, respond):
            return await _wait_for_index(index_database, document_id, "failed")

    job, chunks = asyncio.run(verify())
    assert job.attempts == len(requests) == 1
    assert job.dispatch_id == dispatch_id
    assert job.error_code == "embedding_invalid_response"
    assert chunks == []
    status, result = DocumentStore(DatabaseSettings()).get_extraction(document_id)
    assert status == "completed"
    assert result.pages[0].text == "Readable source"
    assert str(document_id) in caplog.text
    assert str(dispatch_id) in caplog.text
    assert job.error_code in caplog.text
    assert sentinel not in caplog.text


def test_blank_page_indexes_without_requests_and_pins_database_contract(
    index_database, embedding_settings
):
    document_id, _ = _schedule(index_database, " \n\t")
    requests = []

    async def no_requests(request):
        pytest.fail(f"Unexpected Ollama request to {request.url.path}")

    async def verify():
        async with _running_worker(embedding_settings, no_requests):
            job, chunks = await _wait_for_index(index_database, document_id, "indexed")
        assert job.chunk_count == 0
        assert chunks == []
        assert job.embedding_digest == embedding_settings.expected_digest

        other_settings = OllamaEmbeddingSettings(expected_digest="b" * 64)
        second_blank, _ = _schedule(index_database, "  ")
        async with _running_worker(other_settings, no_requests):
            blank, chunks = await _wait_for_index(
                index_database, second_blank, "indexed"
            )
        assert blank.chunk_count == 0
        assert chunks == []
        assert blank.embedding_model == job.embedding_model == EMBEDDING_MODEL
        assert blank.embedding_digest == job.embedding_digest

        second_document, dispatch_id = _schedule(index_database, "Conflicting pin")

        async def respond(request):
            requests.append(request.method)
            return _installed_model(other_settings)

        async with _running_worker(other_settings, respond):
            conflicting, chunks = await _wait_for_index(
                index_database, second_document, "failed"
            )
        assert conflicting.dispatch_id == dispatch_id
        assert conflicting.attempts == 1
        assert conflicting.error_code == "indexing_model_contract_mismatch"
        assert chunks == []
        assert requests == ["GET"]

    asyncio.run(verify())


def test_worker_interrupted_during_embedding_recovers_expired_claim(
    index_database, embedding_settings, caplog
):
    document_id, dispatch_id = _schedule(index_database, "A" * 800)

    async def verify():
        embedding_started = asyncio.Event()

        async def interrupted(request):
            if request.method == "GET":
                return _installed_model(embedding_settings)
            embedding_started.set()
            await asyncio.Future()

        async def recovered(request):
            if request.method == "GET":
                return _installed_model(embedding_settings)
            return _embedding_result(request)

        async with _running_worker(embedding_settings, interrupted):
            await asyncio.wait_for(embedding_started.wait(), timeout=10)
            first, chunks = _read_index(index_database, document_id)
            assert first.status == "processing"
            assert first.attempts == 1
            assert first.dispatch_id == dispatch_id
            assert chunks == []

        async with _running_worker(embedding_settings, recovered):
            await asyncio.to_thread(
                _make_due, index_database, document_id, IndexJob.lease_expires_at
            )
            pending, chunks = await _wait_for_index(
                index_database, document_id, "pending"
            )
            assert pending.dispatch_id != dispatch_id
            assert chunks == []

            store = IndexStore(DatabaseSettings())
            stale = JobMessage(document_id=document_id, dispatch_id=dispatch_id)
            _, extraction = DocumentStore(DatabaseSettings()).get_extraction(
                document_id
            )
            old_chunks = chunk_document(extraction)
            old_vectors = [(0.0, 1.0, *([0.0] * 766))] * len(old_chunks)
            assert not store.renew(stale, timedelta(seconds=30))
            assert not store.fail(stale, "embedding_invalid_response", retryable=False)
            assert not store.publish(stale, old_chunks, old_vectors, "a" * 64)

            indexed, chunks = await _wait_for_index(
                index_database, document_id, "indexed"
            )
            assert indexed.dispatch_id == pending.dispatch_id
            assert indexed.attempts == 2
            assert indexed.chunk_count == len(chunks) == 2
            assert [(chunk.start_offset, chunk.end_offset) for chunk in chunks] == [
                (0, 768),
                (768, 800),
            ]
            assert [chunk.chunk_id for chunk in chunks] == [
                chunk.chunk_id for chunk in old_chunks
            ]
            assert all(chunk.embedding[:2] == (1.0, 0.0) for chunk in chunks)

    asyncio.run(verify())
    assert str(dispatch_id) in caplog.text
    assert "indexing_interrupted" in caplog.text


async def _wait_for_blocked_insert(engine):
    async with asyncio.timeout(10):
        while True:
            with engine.connect() as connection:
                pid = connection.scalar(
                    text(
                        "SELECT pid FROM pg_stat_activity "
                        "WHERE datname = current_database() AND wait_event = 'advisory'"
                    )
                )
            if pid is not None:
                return pid
            await asyncio.sleep(0.05)


def test_database_disconnect_before_publish_commit_keeps_zero_visible_chunks(
    index_database, embedding_settings
):
    document_id, dispatch_id = _schedule(index_database, "B" * 800)

    async def respond(request):
        if request.method == "GET":
            return _installed_model(embedding_settings)
        return _embedding_result(request)

    async def verify():
        with index_database.begin() as connection:
            connection.exec_driver_sql(
                """
                CREATE FUNCTION block_second_chunk() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.start_offset > 0 THEN
                        PERFORM pg_advisory_xact_lock(18103);
                    END IF;
                    RETURN NEW;
                END;
                $$
                """
            )
            connection.exec_driver_sql(
                "CREATE TRIGGER block_index_write AFTER INSERT ON document_chunks "
                "FOR EACH ROW EXECUTE FUNCTION block_second_chunk()"
            )

        with index_database.begin() as barrier:
            barrier.exec_driver_sql("SELECT pg_advisory_xact_lock(18103)")
            async with _running_worker(embedding_settings, respond):
                pid = await _wait_for_blocked_insert(index_database)
                processing, chunks = _read_index(index_database, document_id)
                assert processing.status == "processing"
                assert processing.dispatch_id == dispatch_id
                assert chunks == []
                with index_database.begin() as connection:
                    assert connection.scalar(
                        text("SELECT pg_terminate_backend(:pid, 1000)"), {"pid": pid}
                    )
                assert _read_index(index_database, document_id)[1] == []

        async with _running_worker(embedding_settings, respond):
            await asyncio.to_thread(
                _make_due, index_database, document_id, IndexJob.lease_expires_at
            )
            indexed, chunks = await _wait_for_index(
                index_database, document_id, "indexed"
            )
            assert indexed.attempts == 2
            assert indexed.dispatch_id != dispatch_id
            assert indexed.chunk_count == len(chunks) == 2
            assert [(chunk.start_offset, chunk.end_offset) for chunk in chunks] == [
                (0, 768),
                (768, 800),
            ]

    asyncio.run(verify())


def test_publication_expiring_after_lock_rolls_back_the_result(index_database):
    document_id, dispatch_id = _schedule(index_database, "Slow publish")
    store = IndexStore(DatabaseSettings())
    message = JobMessage(document_id=document_id, dispatch_id=dispatch_id)
    _, extraction = DocumentStore(DatabaseSettings()).get_extraction(document_id)
    chunks = chunk_document(extraction)
    vectors = [(1.0, *([0.0] * 767))]
    assert store.claim(message, timedelta(seconds=5))
    assert store.prepare_contract(message, "a" * 64)
    with index_database.begin() as connection:
        connection.exec_driver_sql(
            """
            CREATE FUNCTION delay_index_update() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM pg_sleep(1.5);
                RETURN NEW;
            END;
            $$
            """
        )
        connection.exec_driver_sql(
            "CREATE TRIGGER delay_index_update BEFORE UPDATE ON document_index_jobs "
            "FOR EACH ROW WHEN (NEW.status = 'indexed') EXECUTE FUNCTION delay_index_update()"
        )
    assert store.renew(message, timedelta(seconds=1))
    assert not store.publish(message, chunks, vectors, "a" * 64)
    job, persisted_chunks = _read_index(index_database, document_id)
    assert job.status == "processing"
    assert job.dispatch_id == dispatch_id
    assert job.chunk_count is None
    assert persisted_chunks == []


@pytest.mark.parametrize("operation", ["renew", "fail"])
def test_mutation_blocked_until_lease_expiry_keeps_the_original_claim(
    index_database, operation
):
    document_id, dispatch_id = _schedule(index_database, "Blocked indexing job")
    store = IndexStore(DatabaseSettings())
    message = JobMessage(document_id=document_id, dispatch_id=dispatch_id)
    assert store.claim(message, timedelta(seconds=2))
    original, _ = _read_index(index_database, document_id)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with index_database.begin() as barrier:
            # SHARE permits SELECT FOR UPDATE and blocks the subsequent UPDATE.
            barrier.exec_driver_sql("LOCK TABLE document_index_jobs IN SHARE MODE")
            if operation == "renew":
                update_job = executor.submit(
                    store.renew, message, timedelta(seconds=30)
                )
            else:
                update_job = executor.submit(
                    store.fail, message, "embedding_unavailable", retryable=True
                )

            deadline = monotonic() + 2
            while not barrier.scalar(
                text(
                    "SELECT EXISTS (SELECT FROM pg_locks "
                    "WHERE database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                    "AND relation = 'document_index_jobs'::regclass "
                    "AND mode = 'RowExclusiveLock' AND NOT granted)"
                )
            ):
                assert not update_job.done(), "Index job update did not reach the lock"
                assert monotonic() < deadline, "Index job update did not block"
                sleep(0.02)

            barrier.execute(
                text("SELECT pg_sleep_until(:lease_expires_at)"),
                {"lease_expires_at": original.lease_expires_at},
            )

        assert not update_job.result(timeout=5)

    job, chunks = _read_index(index_database, document_id)
    assert job.status == "processing"
    assert job.dispatch_id == dispatch_id
    assert job.lease_expires_at == original.lease_expires_at
    assert job.error_code is None
    assert chunks == []
    assert store.recover_expired() == message
    recovered, _ = _read_index(index_database, document_id)
    assert recovered.status == "pending"
    assert recovered.dispatch_id != dispatch_id
