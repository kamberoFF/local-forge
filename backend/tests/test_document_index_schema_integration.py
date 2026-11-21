import os
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import JSON, bindparam, create_engine, insert, inspect, select, text
from sqlalchemy.exc import DBAPIError

from document_index_schema import StoredChunk
from document_models import ExtractedDocument, ExtractedPage, PdfMetadata
from document_settings import DatabaseSettings
from ingestion import get_document_store
from main import app

pytestmark = pytest.mark.skipif(
    os.getenv("DOCUMENTS_RUN_INDEX_SCHEMA_INTEGRATION") != "1",
    reason="requires PostgreSQL with pgvector available and a database-creating test role",
)

_PREVIOUS_REVISION = "0003_document_collection"


@pytest.fixture
def index_database(monkeypatch):
    settings = DatabaseSettings()
    database_name = f"test_index_{uuid4().hex}"
    admin = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(
            f"CREATE DATABASE {database_name} TEMPLATE template0"
        )
    engine = create_engine(settings.database_url.set(database=database_name))
    config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
    monkeypatch.setenv("POSTGRES_DB", database_name)
    get_document_store.cache_clear()
    try:
        yield engine, config
    finally:
        get_document_store.cache_clear()
        engine.dispose()
        try:
            with admin.connect() as connection:
                connection.exec_driver_sql(
                    f"DROP DATABASE {database_name} WITH (FORCE)"
                )
        finally:
            admin.dispose()


def _extraction(document_id, page_text):
    return ExtractedDocument(
        document_id=document_id,
        filename="fixture.pdf",
        byte_size=32,
        metadata=PdfMetadata(title="Saved extraction"),
        pages=(ExtractedPage(page_number=1, text=page_text),),
    )


def test_upgrade_schedules_only_completed_documents_and_preserves_extractions(
    index_database,
):
    engine, config = index_database
    command.upgrade(config, _PREVIOUS_REVISION)
    dated = _extraction(uuid4(), "Dated extraction")
    undated = _extraction(uuid4(), "Undated extraction")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO documents "
                "(document_id, byte_size, status, attempts, dispatch_id, uploaded_at, "
                "page_count, extraction) "
                "VALUES (:document_id, 32, 'completed', 1, gen_random_uuid(), "
                "CASE WHEN :dated THEN clock_timestamp() END, 1, :extraction)"
            ).bindparams(bindparam("extraction", type_=JSON)),
            [
                {
                    "document_id": extraction.document_id,
                    "dated": extraction == dated,
                    "extraction": extraction.model_dump(mode="json"),
                }
                for extraction in (dated, undated)
            ],
        )
        connection.execute(
            text(
                "INSERT INTO documents "
                "(document_id, byte_size, status, attempts, dispatch_id, dispatch_at, "
                "error_code, upload_check_at) VALUES "
                "(gen_random_uuid(), 32, 'pending', 0, gen_random_uuid(), "
                "clock_timestamp(), NULL, NULL), "
                "(gen_random_uuid(), 32, 'failed', 1, gen_random_uuid(), NULL, 'invalid', NULL), "
                "(gen_random_uuid(), 32, 'pending', 0, gen_random_uuid(), NULL, NULL, "
                "clock_timestamp())"
            )
        )

    with TestClient(app) as client:
        paths = [
            f"/api/documents/{extraction.document_id}/extraction"
            for extraction in (dated, undated)
        ]
        before_upgrade = [client.get(path) for path in paths]
        assert [response.status_code for response in before_upgrade] == [200, 200]

        command.upgrade(config, "head")

        for path, before, extraction in zip(
            paths, before_upgrade, (dated, undated), strict=True
        ):
            after = client.get(path)
            assert after.status_code == 200
            assert after.json() == before.json() == extraction.model_dump(mode="json")

    with engine.connect() as connection:
        jobs = (
            connection.execute(
                text(
                    "SELECT job.document_id, job.status, job.attempts, job.dispatch_id, "
                    "job.dispatch_id <> documents.dispatch_id AS fresh_dispatch, "
                    "job.dispatch_at <= clock_timestamp() AS due "
                    "FROM document_index_jobs AS job JOIN documents USING (document_id)"
                )
            )
            .mappings()
            .all()
        )
    assert {job["document_id"] for job in jobs} == {
        dated.document_id,
        undated.document_id,
    }
    assert len({job["dispatch_id"] for job in jobs}) == 2
    assert all(
        job["status"] == "pending"
        and job["attempts"] == 0
        and job["fresh_dispatch"]
        and job["due"]
        for job in jobs
    )


@pytest.mark.parametrize("extension_enabled", [False, True])
def test_chunk_schema_and_search_work_on_postgresql(index_database, extension_enabled):
    engine, config = index_database
    command.upgrade(config, _PREVIOUS_REVISION)
    if extension_enabled:
        with engine.begin() as connection:
            connection.execute(text("CREATE EXTENSION vector"))
    command.upgrade(config, "head")

    schema = inspect(engine)
    assert schema.get_pk_constraint("document_index_jobs")["constrained_columns"] == [
        "document_id"
    ]
    assert schema.get_pk_constraint("document_chunks")["constrained_columns"] == [
        "chunk_id"
    ]
    for table in ("document_index_jobs", "document_chunks"):
        assert any(
            key["constrained_columns"] == ["document_id"]
            and key["referred_table"] == "documents"
            and key["referred_columns"] == ["document_id"]
            for key in schema.get_foreign_keys(table)
        )
    assert any(
        constraint["column_names"]
        == ["document_id", "page_number", "start_offset", "end_offset"]
        for constraint in schema.get_unique_constraints("document_chunks")
    )

    document_id = uuid4()
    first_chunk, second_chunk = uuid4(), uuid4()
    first_vector = "[" + ",".join(["1"] + ["0"] * 767) + "]"
    with engine.begin() as connection:
        assert (
            connection.scalar(
                text(
                    "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                    "WHERE attrelid = 'document_chunks'::regclass AND attname = 'embedding'"
                )
            )
            == "vector(768)"
        )
        definitions = dict(
            connection.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'document_chunks'"
                )
            ).all()
        )
        assert (
            "USING hnsw (embedding vector_cosine_ops)"
            in definitions["ix_document_chunks_embedding_cosine"]
        )
        assert (
            "USING gin (to_tsvector('simple'::regconfig, chunk_text))"
            in definitions["ix_document_chunks_full_text"]
        )

        connection.execute(
            text(
                "INSERT INTO documents (document_id, byte_size, status, attempts, dispatch_id) "
                "VALUES (:document_id, 32, 'pending', 0, gen_random_uuid())"
            ),
            {"document_id": document_id},
        )
        connection.execute(
            insert(StoredChunk),
            [
                {
                    "chunk_id": first_chunk,
                    "document_id": document_id,
                    "page_number": 1,
                    "start_offset": 10,
                    "end_offset": 15,
                    "chunk_text": "amber",
                    "embedding": (1.0,) + (0.0,) * 767,
                },
                {
                    "chunk_id": second_chunk,
                    "document_id": document_id,
                    "page_number": 3,
                    "start_offset": 0,
                    "end_offset": 6,
                    "chunk_text": "quartz",
                    "embedding": (0.0, 1.0) + (0.0,) * 766,
                },
            ],
        )
        assert (
            connection.scalar(
                select(StoredChunk.embedding).where(StoredChunk.chunk_id == first_chunk)
            )
            == (1.0,) + (0.0,) * 767
        )
        cosine = connection.execute(
            text(
                "SELECT chunk_id, page_number, start_offset, end_offset FROM document_chunks "
                "ORDER BY embedding <=> CAST(:query_vector AS vector) LIMIT 1"
            ),
            {"query_vector": first_vector},
        ).one()
        assert cosine == (first_chunk, 1, 10, 15)

        full_text = connection.execute(
            text(
                "SELECT chunk_id, page_number, start_offset, end_offset FROM document_chunks "
                "WHERE to_tsvector('simple'::regconfig, chunk_text) @@ "
                "plainto_tsquery('simple'::regconfig, :query_text)"
            ),
            {"query_text": "QUARTZ"},
        ).one()
        assert full_text == (second_chunk, 3, 0, 6)


def test_extraction_completion_and_indexing_schedule_commit_together(index_database):
    engine, config = index_database
    command.upgrade(config, "head")
    document_id = uuid4()
    extraction = _extraction(document_id, "New extraction")
    store = get_document_store()
    store.reserve_upload(document_id, extraction.filename, extraction.byte_size)
    store.confirm_upload(document_id)
    delivery = store.reserve_dispatch()
    assert delivery is not None and delivery.document_id == document_id
    assert store.claim(delivery, timedelta(seconds=30)) is not None

    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION reject_index_schedule() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Index schedule blocked'; END $$"
            )
        )
        connection.execute(
            text(
                "CREATE CONSTRAINT TRIGGER reject_index_schedule "
                "AFTER INSERT ON document_index_jobs DEFERRABLE INITIALLY DEFERRED "
                "FOR EACH ROW EXECUTE FUNCTION reject_index_schedule()"
            )
        )
    with pytest.raises(DBAPIError, match="Index schedule blocked"):
        store.finish(delivery, extraction)

    with TestClient(app) as client:
        base_path = f"/api/documents/{document_id}"
        processing = client.get(base_path)
        assert processing.status_code == 200
        assert processing.json()["status"] == "processing"
        assert client.get(f"{base_path}/extraction").status_code == 409

        with engine.begin() as connection:
            assert (
                connection.scalar(text("SELECT count(*) FROM document_index_jobs")) == 0
            )
            connection.execute(
                text("DROP TRIGGER reject_index_schedule ON document_index_jobs")
            )

        store.finish(delivery, extraction)

        completed = client.get(base_path)
        assert completed.status_code == 200
        assert completed.json()["status"] == "completed"
        saved = client.get(f"{base_path}/extraction")
        assert saved.status_code == 200
        assert saved.json() == extraction.model_dump(mode="json")

        store.finish(delivery, _extraction(document_id, "Stale delivery"))
        assert client.get(f"{base_path}/extraction").json() == saved.json()

    with engine.connect() as connection:
        job = connection.execute(
            text(
                "SELECT document_id, status, attempts, dispatch_id, "
                "dispatch_at <= clock_timestamp() AS due FROM document_index_jobs"
            )
        ).one()
    assert job.document_id == document_id
    assert job.status == "pending"
    assert job.attempts == 0
    assert job.dispatch_id != delivery.dispatch_id
    assert job.due
