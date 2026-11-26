from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import (
    Row,
    case,
    create_engine,
    delete,
    func,
    literal_column,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from document_cursor import DocumentCursor
from document_index_schema import PUBLISHED_CHUNKS, IndexJob, IndexStatus
from document_index_store import retry_index_job
from document_lifecycle import DocumentLifecycle, DocumentTransition, LifecycleEvent
from document_models import (
    DeadLetter,
    DocumentIndexSummary,
    DocumentPage,
    DocumentRead,
    DocumentSummary,
    ExtractedDocument,
    FailedDocumentStatus,
    JobMessage,
    LibraryReadiness,
    PdfErrorCode,
    ProcessingError,
    ProcessingStatus,
    UploadAttempt,
    UploadAttemptAbsent,
    UploadAttemptAccepted,
    UploadAttemptPending,
)
from document_schema import (
    COLLECTION_ORDER,
    CONFIRMED_UPLOAD,
    DocumentCleanup,
    StoredDocument,
)
from document_schema import (
    UploadAttempt as StoredUploadAttempt,
)
from document_settings import DatabaseSettings

_MAX_ATTEMPTS = 3
_DELIVERY_TIMEOUT = timedelta(seconds=30)
_UPLOAD_GRACE_PERIOD = timedelta(seconds=30)
_UPLOAD_RECHECK_INTERVAL = timedelta(minutes=5)
_CLEANUP_LEASE = timedelta(seconds=30)


@dataclass(frozen=True)
class ClaimedDocument:
    filename: str | None
    byte_size: int


@dataclass(frozen=True)
class CleanupLease:
    document_id: UUID
    token: UUID


@dataclass(frozen=True)
class UploadReservation:
    document_id: UUID
    summary: DocumentSummary | None = None


class ReplayConflict(Exception):
    pass


class DeletionConflict(Exception):
    pass


class UploadConflict(Exception):
    pass


class UploadClosed(Exception):
    pass


_DOCUMENTS = select(
    StoredDocument.document_id,
    StoredDocument.filename,
    StoredDocument.byte_size,
    StoredDocument.status,
    StoredDocument.attempts,
    StoredDocument.page_count,
    StoredDocument.error_code,
    StoredDocument.uploaded_at,
)
_CONFIRMED_DOCUMENTS = _DOCUMENTS.where(CONFIRMED_UPLOAD)
_HAS_PUBLISHED_DOCUMENT_CHUNKS = literal_column(
    f"EXISTS (SELECT 1 {PUBLISHED_CHUNKS} AND chunk.document_id = documents.document_id)"
)
_DOCUMENT_READS = _DOCUMENTS.add_columns(
    IndexJob,
    case(
        (IndexJob.status == IndexStatus.INDEXED, _HAS_PUBLISHED_DOCUMENT_CHUNKS),
        else_=False,
    ).label("has_published_chunks"),
).outerjoin(IndexJob, IndexJob.document_id == StoredDocument.document_id)
_COLLECTION_QUERY = _DOCUMENT_READS.where(CONFIRMED_UPLOAD).order_by(*COLLECTION_ORDER)
_PREPARING_DOCUMENTS = (
    select(StoredDocument.document_id)
    .outerjoin(IndexJob, IndexJob.document_id == StoredDocument.document_id)
    .where(
        CONFIRMED_UPLOAD,
        or_(
            StoredDocument.status.in_(
                [ProcessingStatus.PENDING, ProcessingStatus.PROCESSING]
            ),
            (StoredDocument.status == ProcessingStatus.COMPLETED)
            & IndexJob.status.in_([IndexStatus.PENDING, IndexStatus.PROCESSING]),
        ),
    )
    .exists()
)
_LIBRARY_READINESS = select(
    case(
        (literal_column(f"EXISTS (SELECT 1 {PUBLISHED_CHUNKS})"), "ready"),
        (_PREPARING_DOCUMENTS, "preparing"),
        (
            select(StoredDocument.document_id).where(CONFIRMED_UPLOAD).exists(),
            "needs_attention",
        ),
        else_="empty",
    )
)


def _document_read(row: Row) -> DocumentRead:
    job = row.IndexJob
    index = None
    if job is not None and row.status == ProcessingStatus.COMPLETED:
        if job.status == IndexStatus.INDEXED:
            if row.has_published_chunks:
                index = DocumentIndexSummary(status="ready", attempts=job.attempts)
            elif job.chunk_count == 0:
                index = DocumentIndexSummary(status="no_text", attempts=job.attempts)
        else:
            index = DocumentIndexSummary(
                status=job.status,
                attempts=job.attempts,
                failure_token=job.dispatch_id
                if job.status == IndexStatus.FAILED
                else None,
            )
    return DocumentRead.model_validate({**row._mapping, "index": index})


def _schedule_failure(
    document: StoredDocument, error: PdfErrorCode | ProcessingError, now: datetime
) -> DocumentTransition:
    dispatch_id = document.dispatch_id
    document.lease_expires_at = None
    document.dispatch_id = uuid4()
    if isinstance(error, ProcessingError) and document.attempts < _MAX_ATTEMPTS:
        document.status = ProcessingStatus.PENDING
        document.dispatch_at = now + timedelta(seconds=2**document.attempts)
        return DocumentTransition(
            LifecycleEvent.EXTRACTION_RETRY_SCHEDULED,
            now,
            document.document_id,
            dispatch_id,
            attempt=document.attempts,
            next_dispatch_id=document.dispatch_id,
            error_code=error,
        )
    document.status = ProcessingStatus.FAILED
    document.error_code = error
    document.dispatch_at = now
    return DocumentTransition(
        LifecycleEvent.EXTRACTION_FINISHED,
        now,
        document.document_id,
        dispatch_id,
        attempt=document.attempts,
        next_dispatch_id=document.dispatch_id,
        error_code=error,
        outcome=ProcessingStatus.FAILED,
        extraction_requested_at=document.extraction_requested_at,
    )


class DocumentStore:
    def __init__(
        self, settings: DatabaseSettings, *, lifecycle: DocumentLifecycle | None = None
    ) -> None:
        engine = create_engine(
            settings.database_url,
            pool_pre_ping=True,
            connect_args={
                "connect_timeout": 3,
                "options": "-c statement_timeout=5000 -c lock_timeout=3000",
            },
        )
        self._sessions = sessionmaker(engine)
        self._lifecycle = lifecycle

    def _report(self, transition: DocumentTransition) -> None:
        if self._lifecycle is not None:
            self._lifecycle.report(transition)

    @staticmethod
    def _reserve_document(
        session: Session, document_id: UUID, filename: str | None, byte_size: int
    ) -> DocumentTransition:
        now = session.execute(select(func.clock_timestamp())).scalar_one()
        dispatch_id = uuid4()
        session.add(
            StoredDocument(
                document_id=document_id,
                filename=filename,
                byte_size=byte_size,
                status=ProcessingStatus.PENDING,
                attempts=0,
                dispatch_id=dispatch_id,
                uploaded_at=now,
                extraction_requested_at=now,
                upload_check_at=now + _UPLOAD_GRACE_PERIOD,
            )
        )
        return DocumentTransition(
            LifecycleEvent.UPLOAD_RESERVED, now, document_id, dispatch_id
        )

    @staticmethod
    def _existing_reservation(
        session: Session,
        attempt: StoredUploadAttempt,
        byte_size: int,
        content_sha256: str,
    ) -> UploadReservation:
        if attempt.deleted_at is not None:
            raise UploadClosed
        if attempt.byte_size != byte_size or attempt.content_sha256 != content_sha256:
            raise UploadConflict
        document = session.get(StoredDocument, attempt.document_id)
        if document is None:
            raise UploadClosed
        summary = (
            DocumentSummary.model_validate(document)
            if document.upload_check_at is None
            else None
        )
        return UploadReservation(attempt.document_id, summary)

    def reserve_upload(
        self,
        document_id: UUID,
        filename: str | None,
        byte_size: int,
        *,
        upload_id: UUID | None = None,
        content_sha256: str | None = None,
    ) -> UploadReservation:
        transition: DocumentTransition | None = None
        reservation: UploadReservation
        with self._sessions.begin() as session:
            if upload_id is None:
                transition = self._reserve_document(
                    session, document_id, filename, byte_size
                )
                reservation = UploadReservation(document_id)
            else:
                if content_sha256 is None:
                    raise ValueError("A content hash is required for upload IDs.")
                attempt = session.scalar(
                    select(StoredUploadAttempt)
                    .where(StoredUploadAttempt.upload_id == upload_id)
                    .with_for_update()
                )
                if attempt is not None:
                    reservation = self._existing_reservation(
                        session, attempt, byte_size, content_sha256
                    )
                else:
                    try:
                        with session.begin_nested():
                            session.add(
                                StoredUploadAttempt(
                                    upload_id=upload_id,
                                    document_id=document_id,
                                    byte_size=byte_size,
                                    content_sha256=content_sha256,
                                )
                            )
                            session.flush()
                    except IntegrityError:
                        attempt = session.scalar(
                            select(StoredUploadAttempt)
                            .where(StoredUploadAttempt.upload_id == upload_id)
                            .with_for_update()
                        )
                        if attempt is None:
                            raise
                        reservation = self._existing_reservation(
                            session, attempt, byte_size, content_sha256
                        )
                    else:
                        transition = self._reserve_document(
                            session, document_id, filename, byte_size
                        )
                        reservation = UploadReservation(document_id)
        if transition is not None:
            self._report(transition)
        return reservation

    def confirm_upload(
        self, document_id: UUID, *, ensure_original: Callable[[], None] | None = None
    ) -> DocumentSummary:
        with self._sessions.begin() as session:
            document = session.execute(
                select(StoredDocument)
                .where(StoredDocument.document_id == document_id)
                .with_for_update()
            ).scalar_one_or_none()
            if document is None:
                raise UploadClosed
            if document.upload_check_at is None:
                return DocumentSummary.model_validate(document)
            # A replay must not write after another request makes the PDF deletable.
            if ensure_original is not None:
                ensure_original()
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document.upload_check_at = None
            document.dispatch_at = now
            summary = DocumentSummary.model_validate(document)
            transition = DocumentTransition(
                LifecycleEvent.UPLOAD_CONFIRMED, now, document_id, document.dispatch_id
            )
        self._report(transition)
        return summary

    def reserve_upload_check(self) -> tuple[UUID, int] | None:
        with self._sessions.begin() as session:
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document = session.scalar(
                select(StoredDocument)
                .where(StoredDocument.upload_check_at <= now)
                .order_by(StoredDocument.upload_check_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if document is None:
                return None
            document.upload_check_at = now + _UPLOAD_RECHECK_INTERVAL
            return document.document_id, document.byte_size

    def list_documents(self, limit: int, after: DocumentCursor | None) -> DocumentPage:
        with self._sessions() as session:
            batch_size = limit + 1
            if after is None:
                rows = list(session.execute(_COLLECTION_QUERY.limit(batch_size)))
            elif after.uploaded_at is None:
                rows = list(
                    session.execute(
                        _COLLECTION_QUERY.where(
                            StoredDocument.uploaded_at.is_(None),
                            StoredDocument.document_id < after.document_id,
                        ).limit(batch_size)
                    )
                )
            else:
                rows = list(
                    session.execute(
                        _COLLECTION_QUERY.where(
                            tuple_(
                                StoredDocument.uploaded_at, StoredDocument.document_id
                            )
                            < (after.uploaded_at, after.document_id)
                        ).limit(batch_size)
                    )
                )
                if len(rows) < batch_size:
                    rows.extend(
                        session.execute(
                            _COLLECTION_QUERY.where(
                                StoredDocument.uploaded_at.is_(None)
                            ).limit(batch_size - len(rows))
                        )
                    )

            page = rows[:limit]
            next_cursor = None
            if len(rows) > limit:
                last = page[-1]
                next_cursor = DocumentCursor(
                    uploaded_at=last.uploaded_at, document_id=last.document_id
                ).encode()
            return DocumentPage(
                items=[_document_read(row) for row in page],
                next_cursor=next_cursor,
            )

    def get(self, document_id: UUID) -> DocumentRead | FailedDocumentStatus | None:
        with self._sessions() as session:
            row = session.execute(
                _DOCUMENT_READS.add_columns(
                    StoredDocument.dispatch_id, StoredDocument.dispatch_at
                ).where(StoredDocument.document_id == document_id)
            ).one_or_none()
            if row is None:
                return None
            summary = _document_read(row)
            if summary.status == ProcessingStatus.FAILED:
                return FailedDocumentStatus(
                    **summary.model_dump(),
                    failure_token=row.dispatch_id,
                    failure_notification_confirmed=row.dispatch_at is None,
                )
            return summary

    def library_readiness(self) -> LibraryReadiness:
        with self._sessions() as session:
            return LibraryReadiness(
                status=session.execute(_LIBRARY_READINESS).scalar_one()
            )

    def upload_status(self, upload_id: UUID) -> UploadAttempt:
        with self._sessions() as session:
            attempt = session.get(StoredUploadAttempt, upload_id)
            if attempt is None or attempt.deleted_at is not None:
                return UploadAttemptAbsent(status="absent")
            document = session.get(StoredDocument, attempt.document_id)
            if document is None:
                return UploadAttemptAbsent(status="absent")
            if document.upload_check_at is None:
                return UploadAttemptAccepted(
                    status="accepted", document_id=attempt.document_id
                )
            return UploadAttemptPending(status="pending")

    def retry_index(
        self, document_id: UUID, failure_token: UUID
    ) -> DocumentRead | None:
        with self._sessions.begin() as session:
            if retry_index_job(session, document_id, failure_token) is None:
                return None
            row = session.execute(
                _DOCUMENT_READS.where(StoredDocument.document_id == document_id)
            ).one()
            return _document_read(row)

    def get_confirmed(self, document_id: UUID) -> DocumentSummary | None:
        with self._sessions() as session:
            row = session.execute(
                _CONFIRMED_DOCUMENTS.where(StoredDocument.document_id == document_id)
            ).one_or_none()
            return DocumentSummary.model_validate(row) if row is not None else None

    def delete(self, document_id: UUID) -> bool:
        """Remove the document and return whether original cleanup is pending."""
        with self._sessions.begin() as session:
            document = session.get(StoredDocument, document_id, with_for_update=True)
            if document is None:
                return session.get(DocumentCleanup, document_id) is not None
            if document.upload_check_at is not None:
                raise DeletionConflict
            attempt = session.scalar(
                select(StoredUploadAttempt)
                .where(StoredUploadAttempt.document_id == document_id)
                .with_for_update()
            )
            if attempt is not None and attempt.deleted_at is None:
                attempt.deleted_at = session.execute(
                    select(func.clock_timestamp())
                ).scalar_one()
            session.delete(document)
            session.add(DocumentCleanup(document_id=document_id))

        if self._lifecycle is not None:
            self._lifecycle.deletion_accepted(document_id)
        return True

    def existing_document_ids(self, ids: tuple[UUID, ...]) -> set[UUID]:
        """Return IDs whose storage keys are protected by an upload or cleanup."""
        with self._sessions() as session:
            return set(
                session.scalars(
                    union_all(
                        select(StoredDocument.document_id).where(
                            StoredDocument.document_id.in_(ids)
                        ),
                        select(DocumentCleanup.document_id).where(
                            DocumentCleanup.document_id.in_(ids)
                        ),
                    )
                )
            )

    def deletion_pending(self, document_id: UUID) -> bool:
        with self._sessions() as session:
            active, pending = session.execute(
                select(
                    select(StoredDocument.document_id)
                    .where(StoredDocument.document_id == document_id)
                    .exists(),
                    select(DocumentCleanup.document_id)
                    .where(DocumentCleanup.document_id == document_id)
                    .exists(),
                )
            ).one()
        if active:
            raise DeletionConflict
        return pending

    def reserve_cleanup(self) -> CleanupLease | None:
        with self._sessions.begin() as session:
            now = session.scalar(select(func.clock_timestamp()))
            task = session.scalar(
                select(DocumentCleanup)
                .where(
                    DocumentCleanup.next_attempt_at <= now,
                    (DocumentCleanup.lease_expires_at.is_(None))
                    | (DocumentCleanup.lease_expires_at <= now),
                )
                .order_by(DocumentCleanup.next_attempt_at, DocumentCleanup.document_id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if task is None:
                return None
            token = uuid4()
            task.attempts += 1
            task.lease_token = token
            task.lease_expires_at = now + _CLEANUP_LEASE
            return CleanupLease(task.document_id, token)

    def retry_cleanup(self, lease: CleanupLease) -> None:
        with self._sessions.begin() as session:
            task = session.scalar(
                select(DocumentCleanup)
                .where(
                    DocumentCleanup.document_id == lease.document_id,
                    DocumentCleanup.lease_token == lease.token,
                )
                .with_for_update()
            )
            if task is None:
                return
            now = session.scalar(select(func.clock_timestamp()))
            attempt = task.attempts
            delay = min(2 ** min(attempt, 6), 60)
            task.next_attempt_at = now + timedelta(seconds=delay)
            task.lease_expires_at = None
            task.lease_token = None
        if self._lifecycle is not None:
            self._lifecycle.original_cleanup_failed(lease.document_id, attempt)

    def complete_cleanup(self, lease: CleanupLease) -> None:
        with self._sessions.begin() as session:
            attempt = session.scalar(
                delete(DocumentCleanup)
                .where(
                    DocumentCleanup.document_id == lease.document_id,
                    DocumentCleanup.lease_token == lease.token,
                )
                .returning(DocumentCleanup.attempts)
            )
        if attempt is not None and self._lifecycle is not None:
            self._lifecycle.original_cleanup_completed(lease.document_id, attempt)

    def replay(self, document_id: UUID, failure_token: UUID) -> DocumentSummary | None:
        with self._sessions.begin() as session:
            document = session.get(StoredDocument, document_id, with_for_update=True)
            if document is None:
                return None
            if (
                document.status != ProcessingStatus.FAILED
                or document.dispatch_id != failure_token
                or document.dispatch_at is not None
            ):
                raise ReplayConflict
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document.status = ProcessingStatus.PENDING
            document.error_code = None
            document.attempts = 0
            document.dispatch_id = uuid4()
            document.dispatch_at = now
            document.extraction_requested_at = now
            summary = DocumentSummary.model_validate(document)
            transition = DocumentTransition(
                LifecycleEvent.EXTRACTION_REPLAY_ACCEPTED,
                now,
                document_id,
                failure_token,
                next_dispatch_id=document.dispatch_id,
            )
        self._report(transition)
        return summary

    def get_extraction(
        self, document_id: UUID, *, confirmed_only: bool = False
    ) -> tuple[ProcessingStatus, ExtractedDocument | None] | None:
        query = select(StoredDocument.status, StoredDocument.extraction).where(
            StoredDocument.document_id == document_id
        )
        if confirmed_only:
            query = query.where(CONFIRMED_UPLOAD)
        with self._sessions() as session:
            row = session.execute(query).one_or_none()
            if row is None:
                return None
            status, extraction = row
            result = (
                ExtractedDocument.model_validate(extraction) if extraction else None
            )
            return ProcessingStatus(status), result

    def reserve_dispatch(self) -> JobMessage | DeadLetter | None:
        with self._sessions.begin() as session:
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document = session.scalar(
                select(StoredDocument)
                .where(StoredDocument.dispatch_at <= now)
                .order_by(StoredDocument.dispatch_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if document is None:
                return None

            # Reserve before network I/O. A lost or unconfirmed publish becomes due again.
            document.dispatch_at = now + _DELIVERY_TIMEOUT
            if document.status == ProcessingStatus.FAILED:
                return DeadLetter(
                    document_id=document.document_id,
                    dispatch_id=document.dispatch_id,
                    attempts=document.attempts,
                    error_code=document.error_code,
                )
            return JobMessage(
                document_id=document.document_id, dispatch_id=document.dispatch_id
            )

    def confirm_dead_letter(self, message: DeadLetter) -> None:
        with self._sessions.begin() as session:
            document = session.get(
                StoredDocument, message.document_id, with_for_update=True
            )
            if (
                document is None
                or document.status != ProcessingStatus.FAILED
                or document.dispatch_id != message.dispatch_id
                or document.dispatch_at is None
            ):
                return
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document.dispatch_at = None
            transition = DocumentTransition(
                LifecycleEvent.FAILURE_NOTIFICATION_CONFIRMED,
                now,
                document.document_id,
                document.dispatch_id,
                attempt=document.attempts,
            )
        self._report(transition)

    def claim(self, message: JobMessage, lease: timedelta) -> ClaimedDocument | None:
        with self._sessions.begin() as session:
            document = session.scalar(
                select(StoredDocument)
                .where(
                    StoredDocument.document_id == message.document_id,
                    StoredDocument.dispatch_id == message.dispatch_id,
                    StoredDocument.status == ProcessingStatus.PENDING,
                    StoredDocument.upload_check_at.is_(None),
                )
                .with_for_update()
            )
            if document is None:
                return None
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document.status = ProcessingStatus.PROCESSING
            document.attempts += 1
            document.dispatch_at = None
            document.lease_expires_at = now + lease
            claimed = ClaimedDocument(document.filename, document.byte_size)
            transition = DocumentTransition(
                LifecycleEvent.EXTRACTION_CLAIMED,
                now,
                document.document_id,
                document.dispatch_id,
                attempt=document.attempts,
            )
        self._report(transition)
        return claimed

    def finish(
        self,
        message: JobMessage,
        outcome: ExtractedDocument | PdfErrorCode | ProcessingError,
    ) -> None:
        with self._sessions.begin() as session:
            document = session.scalar(
                select(StoredDocument)
                .where(
                    StoredDocument.document_id == message.document_id,
                    StoredDocument.dispatch_id == message.dispatch_id,
                    StoredDocument.status == ProcessingStatus.PROCESSING,
                )
                .with_for_update()
            )
            if document is None:
                return
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            if document.lease_expires_at is None or document.lease_expires_at <= now:
                return
            if isinstance(outcome, ExtractedDocument):
                document.extraction = outcome.model_dump(mode="json")
                document.page_count = outcome.page_count
                document.status = ProcessingStatus.COMPLETED
                document.lease_expires_at = None
                session.add(
                    IndexJob(
                        document_id=document.document_id,
                        status=IndexStatus.PENDING,
                        attempts=0,
                        dispatch_id=uuid4(),
                        dispatch_at=now,
                    )
                )
                transition = DocumentTransition(
                    LifecycleEvent.EXTRACTION_FINISHED,
                    now,
                    document.document_id,
                    document.dispatch_id,
                    attempt=document.attempts,
                    outcome=ProcessingStatus.COMPLETED,
                    extraction_requested_at=document.extraction_requested_at,
                )
            else:
                transition = _schedule_failure(document, outcome, now)
        self._report(transition)

    def recover_expired(self) -> None:
        with self._sessions.begin() as session:
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document = session.scalar(
                select(StoredDocument)
                .where(StoredDocument.lease_expires_at <= now)
                .order_by(StoredDocument.lease_expires_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if document is None:
                return
            transition = _schedule_failure(document, ProcessingError.INTERRUPTED, now)
        self._report(transition)
