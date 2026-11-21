"""Record upload time for new reservations and index confirmed documents."""

import sqlalchemy as sa
from alembic import op

revision = "0003_document_collection"
down_revision = "0002_upload_reservations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("uploaded_at", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_documents_collection",
        "documents",
        [sa.text("uploaded_at DESC NULLS LAST"), sa.text("document_id DESC")],
        postgresql_where=sa.text("upload_check_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_documents_collection", table_name="documents")
    op.drop_column("documents", "uploaded_at")
