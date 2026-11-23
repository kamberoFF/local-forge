"""Keep the start of the current extraction request."""

import sqlalchemy as sa
from alembic import op

revision = "0005_extraction_request"
down_revision = "0004_document_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "documents", sa.Column("extraction_requested_at", sa.DateTime(timezone=True))
    )


def downgrade() -> None:
    op.drop_column("documents", "extraction_requested_at")
