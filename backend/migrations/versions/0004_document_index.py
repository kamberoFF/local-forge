"""Store page chunks and schedule indexing for completed extractions."""

import sqlalchemy as sa
from alembic import op

revision = "0004_document_index"
down_revision = "0003_document_collection"
branch_labels = None
depends_on = None


class _Vector768(sa.types.UserDefinedType):
    def get_col_spec(self, **kw) -> str:
        return "vector(768)"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "document_index_contract",
        sa.Column("singleton", sa.Boolean(), primary_key=True),
        sa.Column("embedding_model", sa.Text(), nullable=False),
        sa.Column("embedding_digest", sa.Text(), nullable=False),
        sa.CheckConstraint("singleton", name="ck_document_index_contract_singleton"),
        sa.CheckConstraint(
            "embedding_model <> '' AND embedding_digest ~ '^[0-9a-f]{64}$'",
            name="ck_document_index_contract_model",
        ),
        sa.UniqueConstraint(
            "embedding_model",
            "embedding_digest",
            name="uq_document_index_contract_model",
        ),
    )
    op.create_table(
        "document_index_jobs",
        sa.Column(
            "document_id",
            sa.Uuid(),
            sa.ForeignKey("documents.document_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("dispatch_id", sa.Uuid(), nullable=False),
        sa.Column("dispatch_at", sa.DateTime(timezone=True)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("chunk_count", sa.Integer()),
        sa.Column("error_code", sa.Text()),
        sa.Column("embedding_model", sa.Text()),
        sa.Column("embedding_digest", sa.Text()),
        sa.Column("chunking_revision", sa.Integer()),
        sa.ForeignKeyConstraint(
            ["embedding_model", "embedding_digest"],
            [
                "document_index_contract.embedding_model",
                "document_index_contract.embedding_digest",
            ],
            name="fk_document_index_jobs_model",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'indexed', 'failed')",
            name="ck_document_index_jobs_status",
        ),
        sa.CheckConstraint(
            "attempts BETWEEN 0 AND 3 AND (status = 'pending' OR attempts > 0) AND "
            "(status <> 'pending' OR attempts < 3)",
            name="ck_document_index_jobs_attempts",
        ),
        sa.CheckConstraint(
            "(status = 'pending') = (dispatch_at IS NOT NULL) AND "
            "(status = 'processing') = (lease_expires_at IS NOT NULL) AND "
            "(status = 'failed') = (error_code IS NOT NULL) AND "
            "(status = 'indexed') = (chunk_count IS NOT NULL) AND "
            "num_nonnulls(embedding_model, embedding_digest, chunking_revision) = "
            "CASE WHEN status = 'indexed' THEN 3 ELSE 0 END",
            name="ck_document_index_jobs_state",
        ),
        sa.CheckConstraint(
            "chunk_count >= 0 AND chunking_revision > 0",
            name="ck_document_index_jobs_result",
        ),
    )
    op.create_index(
        "ix_document_index_jobs_dispatch_at",
        "document_index_jobs",
        ["dispatch_at"],
        postgresql_where=sa.text("dispatch_at IS NOT NULL"),
    )
    op.create_index(
        "ix_document_index_jobs_lease_expires_at",
        "document_index_jobs",
        ["lease_expires_at"],
        postgresql_where=sa.text("lease_expires_at IS NOT NULL"),
    )
    op.create_table(
        "document_chunks",
        sa.Column("chunk_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "document_id",
            sa.Uuid(),
            sa.ForeignKey("documents.document_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("chunk_text", sa.Text(), nullable=False),
        sa.Column("embedding", _Vector768(), nullable=False),
        sa.CheckConstraint(
            "page_number > 0 AND start_offset >= 0 AND end_offset > start_offset",
            name="ck_document_chunks_coordinates",
        ),
        sa.UniqueConstraint(
            "document_id",
            "page_number",
            "start_offset",
            "end_offset",
            name="uq_document_chunks_source_coordinates",
        ),
    )
    op.create_index(
        "ix_document_chunks_embedding_cosine",
        "document_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index(
        "ix_document_chunks_full_text",
        "document_chunks",
        [sa.text("to_tsvector('simple'::regconfig, chunk_text)")],
        postgresql_using="gin",
    )
    op.execute(
        "INSERT INTO document_index_jobs "
        "(document_id, status, attempts, dispatch_id, dispatch_at) "
        "SELECT document_id, 'pending', 0, gen_random_uuid(), statement_timestamp() "
        "FROM documents WHERE status = 'completed'"
    )


def downgrade() -> None:
    op.drop_table("document_chunks")
    op.drop_table("document_index_jobs")
    op.drop_table("document_index_contract")
