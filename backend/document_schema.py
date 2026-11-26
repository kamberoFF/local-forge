from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class StoredDocument(Base):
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
    extraction_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    page_count: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(Text)
    extraction: Mapped[dict | None] = mapped_column(JSON, deferred=True)


COLLECTION_ORDER = (
    StoredDocument.uploaded_at.desc().nulls_last(),
    StoredDocument.document_id.desc(),
)
CONFIRMED_UPLOAD = StoredDocument.upload_check_at.is_(None)

Index("ix_documents_collection", *COLLECTION_ORDER, postgresql_where=CONFIRMED_UPLOAD)


class UploadAttempt(Base):
    __tablename__ = "upload_attempts"
    __table_args__ = (
        CheckConstraint("byte_size > 0", name="ck_upload_attempts_byte_size"),
        CheckConstraint(
            "content_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_upload_attempts_content_sha256",
        ),
        Index("ix_upload_attempts_document_id", "document_id", unique=True),
    )

    upload_id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID]
    byte_size: Mapped[int] = mapped_column(BigInteger)
    content_sha256: Mapped[str] = mapped_column(Text)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )


class DocumentCleanup(Base):
    __tablename__ = "document_cleanup"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_document_cleanup_attempts"),
        CheckConstraint(
            "(lease_token IS NULL) = (lease_expires_at IS NULL)",
            name="ck_document_cleanup_lease",
        ),
        Index("ix_document_cleanup_due", "next_attempt_at", "document_id"),
    )

    document_id: Mapped[UUID] = mapped_column(primary_key=True)
    attempts: Mapped[int] = mapped_column(server_default="0")
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.clock_timestamp()
    )
    lease_token: Mapped[UUID | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
