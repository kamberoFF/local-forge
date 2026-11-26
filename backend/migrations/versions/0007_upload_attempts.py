"""Keep client upload IDs idempotent and closed after deletion."""

import sqlalchemy as sa
from alembic import op

revision = "0007_upload_attempts"
down_revision = "0006_document_cleanup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "upload_attempts",
        sa.Column("upload_id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.clock_timestamp(),
        ),
        sa.CheckConstraint("byte_size > 0", name="ck_upload_attempts_byte_size"),
        sa.CheckConstraint(
            "content_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_upload_attempts_content_sha256",
        ),
    )
    op.create_index(
        "ix_upload_attempts_document_id",
        "upload_attempts",
        ["document_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_table("upload_attempts")
