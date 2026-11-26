from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    cast,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from document_schema import Base

PUBLISHED_CHUNKS = """
    FROM document_chunks AS chunk
    JOIN document_index_jobs AS job USING (document_id)
    JOIN documents AS document USING (document_id)
    WHERE document.upload_check_at IS NULL
      AND document.status = 'completed'
      AND job.status = 'indexed'
"""


class IndexStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    INDEXED = "indexed"
    FAILED = "failed"


class IndexContract(Base):
    __tablename__ = "document_index_contract"
    __table_args__ = (
        CheckConstraint("singleton", name="ck_document_index_contract_singleton"),
        CheckConstraint(
            "embedding_model <> '' AND embedding_digest ~ '^[0-9a-f]{64}$'",
            name="ck_document_index_contract_model",
        ),
        UniqueConstraint(
            "embedding_model",
            "embedding_digest",
            name="uq_document_index_contract_model",
        ),
    )

    singleton: Mapped[bool] = mapped_column(Boolean, primary_key=True)
    embedding_model: Mapped[str] = mapped_column(Text)
    embedding_digest: Mapped[str] = mapped_column(Text)


class IndexJob(Base):
    __tablename__ = "document_index_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["embedding_model", "embedding_digest"],
            [
                "document_index_contract.embedding_model",
                "document_index_contract.embedding_digest",
            ],
            name="fk_document_index_jobs_model",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'indexed', 'failed')",
            name="ck_document_index_jobs_status",
        ),
        CheckConstraint(
            "attempts BETWEEN 0 AND 3 AND (status = 'pending' OR attempts > 0) AND "
            "(status <> 'pending' OR attempts < 3)",
            name="ck_document_index_jobs_attempts",
        ),
        CheckConstraint(
            "(status = 'pending') = (dispatch_at IS NOT NULL) AND "
            "(status = 'processing') = (lease_expires_at IS NOT NULL) AND "
            "(status = 'failed') = (error_code IS NOT NULL) AND "
            "(status = 'indexed') = (chunk_count IS NOT NULL) AND "
            "num_nonnulls(embedding_model, embedding_digest, chunking_revision) = "
            "CASE WHEN status = 'indexed' THEN 3 ELSE 0 END",
            name="ck_document_index_jobs_state",
        ),
        CheckConstraint(
            "chunk_count >= 0 AND chunking_revision > 0",
            name="ck_document_index_jobs_result",
        ),
        Index(
            "ix_document_index_jobs_dispatch_at",
            "dispatch_at",
            postgresql_where=text("dispatch_at IS NOT NULL"),
        ),
        Index(
            "ix_document_index_jobs_lease_expires_at",
            "lease_expires_at",
            postgresql_where=text("lease_expires_at IS NOT NULL"),
        ),
    )

    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.document_id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int]
    dispatch_id: Mapped[UUID]
    dispatch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    chunk_count: Mapped[int | None]
    error_code: Mapped[str | None] = mapped_column(Text)
    embedding_model: Mapped[str | None] = mapped_column(Text)
    embedding_digest: Mapped[str | None] = mapped_column(Text)
    chunking_revision: Mapped[int | None]


class Vector(UserDefinedType[tuple[float, ...]]):
    cache_ok = True

    def __init__(self, dimensions: int | str | None = None) -> None:
        self.dimensions = None if dimensions is None else int(dimensions)

    def get_col_spec(self, **kw) -> str:
        if self.dimensions is None:
            return "vector"
        return f"vector({self.dimensions})"

    def bind_expression(self, bindvalue):
        return cast(bindvalue, self)

    def bind_processor(self, dialect):
        def encode(values: tuple[float, ...] | None) -> str | None:
            if values is None:
                return None
            return "[" + ",".join(map(str, values)) + "]"

        return encode

    def result_processor(self, dialect, coltype):
        def decode(value: str | None) -> tuple[float, ...] | None:
            if value is None:
                return None
            return tuple(map(float, value[1:-1].split(",")))

        return decode


class StoredChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        CheckConstraint(
            "page_number > 0 AND start_offset >= 0 AND end_offset > start_offset",
            name="ck_document_chunks_coordinates",
        ),
        UniqueConstraint(
            "document_id",
            "page_number",
            "start_offset",
            "end_offset",
            name="uq_document_chunks_source_coordinates",
        ),
        Index(
            "ix_document_chunks_embedding_cosine",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index(
            "ix_document_chunks_full_text",
            text("to_tsvector('simple'::regconfig, chunk_text)"),
            postgresql_using="gin",
        ),
    )

    chunk_id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID] = mapped_column(
        ForeignKey("documents.document_id", ondelete="CASCADE")
    )
    page_number: Mapped[int]
    start_offset: Mapped[int]
    end_offset: Mapped[int]
    chunk_text: Mapped[str] = mapped_column(Text)
    embedding: Mapped[tuple[float, ...]] = mapped_column(Vector(768))
