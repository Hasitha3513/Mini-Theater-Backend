"""Direct referral graph and reward catalogue; existing points stay in one event ledger."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_referrals",
        sa.Column("customer_id", sa.String(36), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("referrer_id", sa.String(36), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_customer_referrals_referrer_id", "customer_referrals", ["referrer_id"])
    op.create_table(
        "reward_catalogue",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(128), nullable=False),
        sa.Column("tenant_id", sa.String(128), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("reward_catalogue")
    op.drop_table("customer_referrals")
