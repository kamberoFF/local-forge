"""Store documents and schedule their processing."""

import sqlalchemy as sa
from alembic import op

revision = "0001_documents"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("filename", sa.Text()),
        sa.Column("byte_size", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("dispatch_id", sa.Uuid(), nullable=False),
        sa.Column("dispatch_at", sa.DateTime(timezone=True)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("page_count", sa.Integer()),
        sa.Column("error_code", sa.Text()),
        sa.Column("extraction", sa.JSON()),
        sa.CheckConstraint(
            "status IN ('pending', 'processing', 'completed', 'failed')",
            name="ck_documents_status",
        ),
        sa.CheckConstraint(
            "(status = 'processing') = (lease_expires_at IS NOT NULL) AND "
            "(status = 'failed') = (error_code IS NOT NULL) AND "
            "(status = 'completed') = (page_count IS NOT NULL AND extraction IS NOT NULL)",
            name="ck_documents_processing_state",
        ),
    )
    op.create_index("ix_documents_dispatch_at", "documents", ["dispatch_at"])
    op.create_index("ix_documents_lease_expires_at", "documents", ["lease_expires_at"])


def downgrade() -> None:
    op.drop_table("documents")
