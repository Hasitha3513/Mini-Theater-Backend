"""Add canonical cinema records; preserve existing accounts and uploads."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "customer_profiles",
        sa.Column(
            "account_id",
            sa.String(length=36),
            sa.ForeignKey("accounts.id"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("data", sa.JSON(), primary_key=False, nullable=False),
        sa.Column("identity_status", sa.String(length=64), primary_key=False, nullable=False),
        sa.Column("identity_snapshot", sa.JSON(), primary_key=False, nullable=False),
        sa.Column(
            "identity_expires_at", sa.DateTime(timezone=True), primary_key=False, nullable=True
        ),
    )
    op.create_table(
        "cinema_rooms",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column("project_id", sa.String(length=128), primary_key=False, nullable=False),
        sa.Column("tenant_id", sa.String(length=128), primary_key=False, nullable=False),
        sa.Column("data", sa.JSON(), primary_key=False, nullable=False),
    )
    op.create_table(
        "cinema_bookings",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "owner_id",
            sa.String(length=36),
            sa.ForeignKey("accounts.id"),
            primary_key=False,
            nullable=False,
        ),
        sa.Column(
            "room_id",
            sa.String(length=36),
            sa.ForeignKey("cinema_rooms.id"),
            primary_key=False,
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=80), primary_key=False, nullable=False),
        sa.Column("request", sa.JSON(), primary_key=False, nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column("blocked_start", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column("blocked_end", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.Column("status", sa.String(length=32), primary_key=False, nullable=False),
        sa.Column("quote", sa.JSON(), primary_key=False, nullable=False),
        sa.Column("payment", sa.JSON(), primary_key=False, nullable=False),
        sa.Column("invoice", sa.JSON(), primary_key=False, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
        sa.UniqueConstraint("owner_id", "idempotency_key"),
    )
    op.create_index("ix_cinema_bookings_room_id", "cinema_bookings", ["room_id"])
    op.create_index("ix_cinema_bookings_owner_id", "cinema_bookings", ["owner_id"])
    op.create_table(
        "business_events",
        sa.Column("id", sa.String(length=120), primary_key=True, nullable=False),
        sa.Column(
            "account_id",
            sa.String(length=36),
            sa.ForeignKey("accounts.id"),
            primary_key=False,
            nullable=False,
        ),
        sa.Column(
            "booking_id",
            sa.String(length=36),
            sa.ForeignKey("cinema_bookings.id"),
            primary_key=False,
            nullable=True,
        ),
        sa.Column("kind", sa.String(length=48), primary_key=False, nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("points", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("data", sa.JSON(), primary_key=False, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
    )
    op.create_index("ix_business_events_account_id", "business_events", ["account_id"])
    op.create_table(
        "booking_refunds",
        sa.Column("id", sa.String(length=36), primary_key=True, nullable=False),
        sa.Column(
            "booking_id",
            sa.String(length=36),
            sa.ForeignKey("cinema_bookings.id"),
            primary_key=False,
            nullable=False,
        ),
        sa.Column(
            "owner_id",
            sa.String(length=36),
            sa.ForeignKey("accounts.id"),
            primary_key=False,
            nullable=False,
        ),
        sa.Column("status", sa.String(length=40), primary_key=False, nullable=False),
        sa.Column("requested_minor", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("approved_minor", sa.BigInteger(), primary_key=False, nullable=False),
        sa.Column("reason", sa.String(length=1000), primary_key=False, nullable=False),
        sa.Column("policy", sa.JSON(), primary_key=False, nullable=False),
        sa.Column("history", sa.JSON(), primary_key=False, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), primary_key=False, nullable=False),
    )
    op.create_index("ix_booking_refunds_owner_id", "booking_refunds", ["owner_id"])
    op.create_index("ix_booking_refunds_booking_id", "booking_refunds", ["booking_id"])
    op.create_table(
        "business_configuration",
        sa.Column("scope", sa.String(length=260), primary_key=True, nullable=False),
        sa.Column("data", sa.JSON(), primary_key=False, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("business_configuration")
    op.drop_table("booking_refunds")
    op.drop_table("business_events")
    op.drop_table("cinema_bookings")
    op.drop_table("cinema_rooms")
    op.drop_table("customer_profiles")
