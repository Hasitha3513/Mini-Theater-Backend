"""Representative structured catalogues with distinct draft/published snapshots."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "business_catalogues",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(128), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("published", sa.JSON(), nullable=False),
    )
    op.create_index("ix_business_catalogues_kind", "business_catalogues", ["kind"])


def downgrade() -> None:
    op.drop_table("business_catalogues")
