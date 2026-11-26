from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import create_engine, func, insert, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.orm import Session, sessionmaker

from document_chunking import CHUNKING_REVISION, DocumentChunk
from document_index_schema import IndexContract, IndexJob, IndexStatus, StoredChunk
from document_models import JobMessage, ProcessingStatus
from document_schema import CONFIRMED_UPLOAD, StoredDocument
from document_settings import DatabaseSettings
from ollama_embeddings import EMBEDDING_MODEL, MAX_EMBEDDING_BATCH_SIZE

_MAX_ATTEMPTS = 3
_DISPATCH_RESERVATION = timedelta(seconds=30)
INTERRUPTED = "indexing_interrupted"


class IndexRetryConflict(Exception):
    pass


def schedule_index_job(session: Session, job: IndexJob) -> None:
    job.dispatch_at = _database_time(session)
    job.status = IndexStatus.PENDING
    job.attempts = 0
    job.dispatch_id = uuid4()


def retry_index_job(
    session: Session, document_id: UUID, failure_token: UUID
) -> IndexJob | None:
    # Publication and deletion also acquire the document lock before the job lock.
    document = session.scalar(
        select(StoredDocument)
        .where(StoredDocument.document_id == document_id, CONFIRMED_UPLOAD)
        .with_for_update()
    )
    if document is None:
        return None
    job = session.get(IndexJob, document_id, with_for_update=True)
    if job is None:
        raise IndexRetryConflict("No indexing job exists for this document.")
    if (
        document.status != ProcessingStatus.COMPLETED
        or job.status != IndexStatus.FAILED
    ):
        raise IndexRetryConflict("Retry requires a failed indexing job.")
    if job.dispatch_id != failure_token:
        raise IndexRetryConflict(
            "The failure token is stale. Run status to get the current token."
        )
    schedule_index_job(session, job)
    job.error_code = None
    return job


def _database_time(session: Session) -> datetime:
    return session.execute(select(func.clock_timestamp())).scalar_one()


def _live_job(
    session: Session, message: JobMessage
) -> tuple[IndexJob, datetime, datetime] | None:
    job = session.scalar(
        select(IndexJob)
        .where(
            IndexJob.document_id == message.document_id,
            IndexJob.dispatch_id == message.dispatch_id,
            IndexJob.status == IndexStatus.PROCESSING,
        )
        .with_for_update()
    )
    if job is None or job.lease_expires_at is None:
        return None
    expires_at = job.lease_expires_at
    now = _database_time(session)
    return (job, now, expires_at) if expires_at > now else None


def _flush_with_live_lease(session: Session, expires_at: datetime) -> bool:
    session.flush()
    # A blocked write can outlive the original lease.
    if expires_at <= _database_time(session):
        session.rollback()
        return False
    return True


def _get_or_create_contract(session: Session, digest: str) -> IndexContract:
    session.execute(
        postgres_insert(IndexContract)
        .values(
            singleton=True,
            embedding_model=EMBEDDING_MODEL,
            embedding_digest=digest,
        )
        .on_conflict_do_nothing(index_elements=[IndexContract.singleton])
    )
    return session.get_one(IndexContract, True)


def _record_failure(
    job: IndexJob, error_code: str, retryable: bool, now: datetime
) -> None:
    job.lease_expires_at = None
    if retryable and job.attempts < _MAX_ATTEMPTS:
        job.status = IndexStatus.PENDING
        job.dispatch_id = uuid4()
        job.dispatch_at = now + timedelta(seconds=2**job.attempts)
    else:
        job.status = IndexStatus.FAILED
        job.error_code = error_code


class IndexStore:
    def __init__(self, settings: DatabaseSettings) -> None:
        engine = create_engine(
            settings.database_url,
            hide_parameters=True,
            pool_pre_ping=True,
            connect_args={
                "connect_timeout": 3,
                "options": "-c statement_timeout=5000 -c lock_timeout=3000",
            },
        )
        self._sessions = sessionmaker(engine)

    def reserve_dispatch(self) -> JobMessage | None:
        with self._sessions.begin() as session:
            job = session.scalar(
                select(IndexJob)
                .where(IndexJob.dispatch_at <= _database_time(session))
                .order_by(IndexJob.dispatch_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            job.dispatch_at = _database_time(session) + _DISPATCH_RESERVATION
            return JobMessage(document_id=job.document_id, dispatch_id=job.dispatch_id)

    def claim(self, message: JobMessage, lease: timedelta) -> bool:
        with self._sessions.begin() as session:
            job = session.scalar(
                select(IndexJob)
                .where(
                    IndexJob.document_id == message.document_id,
                    IndexJob.dispatch_id == message.dispatch_id,
                    IndexJob.status == IndexStatus.PENDING,
                )
                .with_for_update()
            )
            if job is None:
                return False
            now = _database_time(session)
            job.status = IndexStatus.PROCESSING
            job.attempts += 1
            job.dispatch_at = None
            job.lease_expires_at = now + lease
            return True

    def renew(self, message: JobMessage, lease: timedelta) -> bool:
        with self._sessions.begin() as session:
            live = _live_job(session, message)
            if live is None:
                return False
            job, now, expires_at = live
            job.lease_expires_at = now + lease
            return _flush_with_live_lease(session, expires_at)

    def prepare_contract(self, message: JobMessage, digest: str) -> bool | None:
        """Return None if the claim expired, or whether the database uses this model."""
        with self._sessions.begin() as session:
            live = _live_job(session, message)
            if live is None:
                return None
            _, _, expires_at = live
            contract = _get_or_create_contract(session, digest)
            if expires_at <= _database_time(session):
                session.rollback()
                return None
            return (contract.embedding_model, contract.embedding_digest) == (
                EMBEDDING_MODEL,
                digest,
            )

    def publish(
        self,
        message: JobMessage,
        chunks: list[DocumentChunk],
        vectors: list[tuple[float, ...]],
        digest: str,
    ) -> bool:
        with self._sessions.begin() as session:
            # Chunk inserts take this lock for their foreign key. Take it before
            # locking the job so a cascading document delete uses the same order.
            document_id = session.scalar(
                select(StoredDocument.document_id)
                .where(StoredDocument.document_id == message.document_id)
                .with_for_update(read=True, key_share=True)
            )
            if document_id is None:
                return False
            live = _live_job(session, message)
            if live is None:
                return False
            job, _, expires_at = live
            model = EMBEDDING_MODEL
            if not chunks:
                contract = _get_or_create_contract(session, digest)
                model, digest = contract.embedding_model, contract.embedding_digest
            for start in range(0, len(chunks), MAX_EMBEDDING_BATCH_SIZE):
                end = start + MAX_EMBEDDING_BATCH_SIZE
                session.execute(
                    insert(StoredChunk),
                    [
                        {
                            "chunk_id": chunk.chunk_id,
                            "document_id": chunk.document_id,
                            "page_number": chunk.page_number,
                            "start_offset": chunk.start,
                            "end_offset": chunk.end,
                            "chunk_text": chunk.text,
                            "embedding": vector,
                        }
                        for chunk, vector in zip(
                            chunks[start:end], vectors[start:end], strict=True
                        )
                    ],
                )
            job.status = IndexStatus.INDEXED
            job.lease_expires_at = None
            job.chunk_count = len(chunks)
            job.embedding_model = model
            job.embedding_digest = digest
            job.chunking_revision = CHUNKING_REVISION
            return _flush_with_live_lease(session, expires_at)

    def fail(self, message: JobMessage, error_code: str, *, retryable: bool) -> bool:
        with self._sessions.begin() as session:
            live = _live_job(session, message)
            if live is None:
                return False
            job, now, expires_at = live
            _record_failure(job, error_code, retryable, now)
            return _flush_with_live_lease(session, expires_at)

    def recover_expired(self) -> JobMessage | None:
        with self._sessions.begin() as session:
            job = session.scalar(
                select(IndexJob)
                .where(IndexJob.lease_expires_at <= _database_time(session))
                .order_by(IndexJob.lease_expires_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            message = JobMessage(
                document_id=job.document_id, dispatch_id=job.dispatch_id
            )
            _record_failure(job, INTERRUPTED, True, _database_time(session))
            return message
