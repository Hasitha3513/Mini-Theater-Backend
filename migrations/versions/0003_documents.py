"""Add private document upload intents without changing existing accounts/sessions."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "document_uploads",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("purpose", sa.String(24), nullable=False),
        sa.Column("bucket", sa.String(222), nullable=False),
        sa.Column("object_key", sa.String(200), unique=True, nullable=False),
        sa.Column("content_type", sa.String(80), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=True),
        sa.Column("crc32c", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("validation", sa.JSON(), nullable=False),
    )
    op.create_index("ix_document_uploads_owner_id", "document_uploads", ["owner_id"])


def downgrade() -> None:
    op.drop_table("document_uploads")
