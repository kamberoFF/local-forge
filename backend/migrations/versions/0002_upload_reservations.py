"""Reserve document IDs before writing originals."""

import sqlalchemy as sa
from alembic import op

revision = "0002_upload_reservations"
down_revision = "0001_documents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("upload_check_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_documents_upload_state",
        "documents",
        "upload_check_at IS NULL OR (status = 'pending' AND dispatch_at IS NULL)",
    )
    op.create_index("ix_documents_upload_check_at", "documents", ["upload_check_at"])


def downgrade() -> None:
    op.drop_index("ix_documents_upload_check_at", table_name="documents")
    op.drop_constraint("ck_documents_upload_state", "documents", type_="check")
    op.drop_column("documents", "upload_check_at")
