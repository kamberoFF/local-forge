from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Index,
    Text,
    create_engine,
    func,
    select,
    tuple_,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from document_cursor import DocumentCursor
from document_models import (
    DeadLetter,
    DocumentPage,
    DocumentSummary,
    ExtractedDocument,
    FailedDocumentStatus,
    JobMessage,
    PdfErrorCode,
    ProcessingError,
    ProcessingStatus,
)
from document_settings import DatabaseSettings

_MAX_ATTEMPTS = 3
_DELIVERY_TIMEOUT = timedelta(seconds=30)
_UPLOAD_GRACE_PERIOD = timedelta(seconds=30)
_UPLOAD_RECHECK_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True)
class ClaimedDocument:
    filename: str | None
    byte_size: int


class ReplayConflict(Exception):
    pass


class Base(DeclarativeBase):
    pass


class _Document(Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_documents_status",
        ),
        CheckConstraint(
            "(status = 'processing') = (lease_expires_at IS NOT NULL) AND "
            "(status = 'failed') = (error_code IS NOT NULL) AND "
            "(status = 'completed') = (page_count IS NOT NULL AND extraction IS NOT NULL)",
            name="ck_documents_processing_state",
        ),
        Index("ix_documents_dispatch_at", "dispatch_at"),
        Index("ix_documents_lease_expires_at", "lease_expires_at"),
        CheckConstraint(
            "upload_check_at IS NULL OR (status = 'pending' AND dispatch_at IS NULL)",
            name="ck_documents_upload_state",
        ),
        Index("ix_documents_upload_check_at", "upload_check_at"),
    )

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    filename: Mapped[str | None] = mapped_column(Text)
    byte_size: Mapped[int]
    status: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int]
    dispatch_id: Mapped[UUID]
    dispatch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    upload_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    uploaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    page_count: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(Text)
    extraction: Mapped[dict | None] = mapped_column(JSON, deferred=True)


_COLLECTION_ORDER = (
    _Document.uploaded_at.desc().nulls_last(),
    _Document.document_id.desc(),
)
_CONFIRMED_UPLOAD = _Document.upload_check_at.is_(None)
_COLLECTION_QUERY = (
    select(
        _Document.document_id,
        _Document.filename,
        _Document.byte_size,
        _Document.status,
        _Document.attempts,
        _Document.page_count,
        _Document.error_code,
        _Document.uploaded_at,
    )
    .where(_CONFIRMED_UPLOAD)
    .order_by(*_COLLECTION_ORDER)
)
Index("ix_documents_collection", *_COLLECTION_ORDER, postgresql_where=_CONFIRMED_UPLOAD)


def _schedule_failure(
    document: _Document, error: PdfErrorCode | ProcessingError, now: datetime
) -> None:
    document.lease_expires_at = None
    document.dispatch_id = uuid4()
    if isinstance(error, ProcessingError) and document.attempts < _MAX_ATTEMPTS:
        document.status = ProcessingStatus.PENDING
        document.dispatch_at = now + timedelta(seconds=2**document.attempts)
        return
    document.status = ProcessingStatus.FAILED
    document.error_code = error
    document.dispatch_at = now


class DocumentStore:
    def __init__(self, settings: DatabaseSettings) -> None:
        engine = create_engine(
            settings.database_url,
            pool_pre_ping=True,
            connect_args={
                "connect_timeout": 3,
                "options": "-c statement_timeout=5000 -c lock_timeout=3000",
            },
        )
        self._sessions = sessionmaker(engine)

    def reserve_upload(
        self, document_id: UUID, filename: str | None, byte_size: int
    ) -> None:
        with self._sessions.begin() as session:
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            session.add(
                _Document(
                    document_id=document_id,
                    filename=filename,
                    byte_size=byte_size,
                    status=ProcessingStatus.PENDING,
                    attempts=0,
                    dispatch_id=uuid4(),
                    uploaded_at=now,
                    upload_check_at=now + _UPLOAD_GRACE_PERIOD,
                )
            )

    def confirm_upload(self, document_id: UUID) -> DocumentSummary:
        with self._sessions.begin() as session:
            document = session.execute(
                select(_Document)
                .where(_Document.document_id == document_id)
                .with_for_update()
            ).scalar_one()
            if document.upload_check_at is not None:
                document.upload_check_at = None
                document.dispatch_at = session.scalar(select(func.clock_timestamp()))
            return DocumentSummary.model_validate(document)

    def reserve_upload_check(self) -> tuple[UUID, int] | None:
        with self._sessions.begin() as session:
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document = session.scalar(
                select(_Document)
                .where(_Document.upload_check_at <= now)
                .order_by(_Document.upload_check_at)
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
                            _Document.uploaded_at.is_(None),
                            _Document.document_id < after.document_id,
                        ).limit(batch_size)
                    )
                )
            else:
                rows = list(
                    session.execute(
                        _COLLECTION_QUERY.where(
                            tuple_(_Document.uploaded_at, _Document.document_id)
                            < (after.uploaded_at, after.document_id)
                        ).limit(batch_size)
                    )
                )
                if len(rows) < batch_size:
                    rows.extend(
                        session.execute(
                            _COLLECTION_QUERY.where(
                                _Document.uploaded_at.is_(None)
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
                items=[DocumentSummary.model_validate(row) for row in page],
                next_cursor=next_cursor,
            )

    def get(self, document_id: UUID) -> DocumentSummary | FailedDocumentStatus | None:
        with self._sessions() as session:
            document = session.get(_Document, document_id)
            if document is None:
                return None
            summary = DocumentSummary.model_validate(document)
            if summary.status == ProcessingStatus.FAILED:
                return FailedDocumentStatus(
                    **summary.model_dump(),
                    failure_token=document.dispatch_id,
                    failure_notification_confirmed=document.dispatch_at is None,
                )
            return summary

    def existing_document_ids(self, ids: tuple[UUID, ...]) -> set[UUID]:
        with self._sessions() as session:
            return set(
                session.scalars(
                    select(_Document.document_id).where(_Document.document_id.in_(ids))
                )
            )

    def replay(self, document_id: UUID, failure_token: UUID) -> DocumentSummary | None:
        with self._sessions.begin() as session:
            document = session.get(_Document, document_id, with_for_update=True)
            if document is None:
                return None
            if (
                document.status != ProcessingStatus.FAILED
                or document.dispatch_id != failure_token
                or document.dispatch_at is not None
            ):
                raise ReplayConflict
            document.status = ProcessingStatus.PENDING
            document.error_code = None
            document.attempts = 0
            document.dispatch_id = uuid4()
            document.dispatch_at = session.scalar(select(func.clock_timestamp()))
            return DocumentSummary.model_validate(document)

    def get_extraction(
        self, document_id: UUID
    ) -> tuple[ProcessingStatus, ExtractedDocument | None] | None:
        with self._sessions() as session:
            row = session.execute(
                select(_Document.status, _Document.extraction).where(
                    _Document.document_id == document_id
                )
            ).one_or_none()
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
                select(_Document)
                .where(_Document.dispatch_at <= now)
                .order_by(_Document.dispatch_at)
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
            document = session.get(_Document, message.document_id, with_for_update=True)
            if document and document.dispatch_id == message.dispatch_id:
                document.dispatch_at = None

    def claim(self, message: JobMessage, lease: timedelta) -> ClaimedDocument | None:
        with self._sessions.begin() as session:
            document = session.scalar(
                select(_Document)
                .where(
                    _Document.document_id == message.document_id,
                    _Document.dispatch_id == message.dispatch_id,
                    _Document.status == ProcessingStatus.PENDING,
                    _Document.upload_check_at.is_(None),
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
            return ClaimedDocument(document.filename, document.byte_size)

    def finish(
        self,
        message: JobMessage,
        outcome: ExtractedDocument | PdfErrorCode | ProcessingError,
    ) -> None:
        with self._sessions.begin() as session:
            document = session.scalar(
                select(_Document)
                .where(
                    _Document.document_id == message.document_id,
                    _Document.dispatch_id == message.dispatch_id,
                    _Document.status == ProcessingStatus.PROCESSING,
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
            else:
                _schedule_failure(document, outcome, now)

    def recover_expired(self) -> None:
        with self._sessions.begin() as session:
            now = session.execute(select(func.clock_timestamp())).scalar_one()
            document = session.scalar(
                select(_Document)
                .where(_Document.lease_expires_at <= now)
                .order_by(_Document.lease_expires_at)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if document is None:
                return
            _schedule_failure(document, ProcessingError.INTERRUPTED, now)
