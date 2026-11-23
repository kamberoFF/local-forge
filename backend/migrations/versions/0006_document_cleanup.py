"""Track outstanding removal of stored originals."""

import sqlalchemy as sa
from alembic import op

revision = "0006_document_cleanup"
down_revision = "0005_extraction_request"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_cleanup",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.clock_timestamp(),
        ),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("attempts >= 0", name="ck_document_cleanup_attempts"),
        sa.CheckConstraint(
            "(lease_token IS NULL) = (lease_expires_at IS NULL)",
            name="ck_document_cleanup_lease",
        ),
    )
    op.create_index(
        "ix_document_cleanup_due",
        "document_cleanup",
        ["next_attempt_at", "document_id"],
    )


def downgrade() -> None:
    op.execute("LOCK TABLE document_cleanup IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM document_cleanup) THEN
                RAISE EXCEPTION 'Cannot downgrade while original cleanup is pending.';
            END IF;
        END;
        $$
        """
    )
    op.drop_table("document_cleanup")
