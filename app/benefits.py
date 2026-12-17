"""One points ledger; direct booking-linked referral rewards and explicit reward redemption."""

from collections.abc import Callable, Iterator
from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query
from pydantic import Field, model_validator
from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app import business as b
from app.config import Settings
from app.identity import Identity
from app.models import Account, Base, LoginSession, identifier, now
from app.onboarding import administrator


class Referral(Base):
    __tablename__ = "customer_referrals"
    customer_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    referrer_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Reward(Base):
    __tablename__ = "reward_catalogue"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    project_id: Mapped[str] = mapped_column(String(128))
    tenant_id: Mapped[str] = mapped_column(String(128))
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    used: Mapped[int] = mapped_column(Integer, default=0)


class RewardInput(b.Strict):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=1000)
    points: int = Field(gt=0, le=1000000, strict=True)
    active: bool = True
    quantity: int = Field(ge=1, le=1000000, strict=True)
    per_customer: int = Field(default=1, ge=1, le=100)
    valid_from: datetime
    valid_until: datetime

    @model_validator(mode="after")
    def dates(self) -> "RewardInput":
        if (
            self.valid_from.tzinfo is None
            or self.valid_until.tzinfo is None
            or self.valid_until <= self.valid_from
        ):
            raise ValueError("Valid timezone-aware reward dates required")
        return self


class Redeem(b.Strict):
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9-]{8,80}$")


class Refer(b.Strict):
    referrer_account_id: str = Field(min_length=1, max_length=36)


def qualify(db: Session, row: b.Booking) -> None:
    relation = db.get(Referral, row.owner_id)
    cfg = row.quote["policy"]
    if not relation or row.quote["total_minor"] < cfg["referral_minimum_minor"]:
        return
    key = "referral:" + row.owner_id
    b.event(
        db,
        key,
        relation.referrer_id,
        "referral_qualified",
        row.id,
        points=cfg["direct_referral_points"],
        data={"referred_account_id": row.owner_id, "policy": cfg, "no_indirect_rewards": True},
    )


def install_benefits(
    app: FastAPI,
    config: Settings,
    database: Callable[..., Iterator[Session]],
    current: Callable[..., object],
    csrf: Callable[..., None],
) -> None:
    Db = Annotated[Session, Depends(database)]
    Current = Annotated[tuple[Account, LoginSession, Identity], Depends(current)]

    @app.get("/api/business/v1/rewards")
    def rewards(
        db: Db, actor: Current, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        return [
            {"id": r.id, **r.data, "used": r.used}
            for r in db.scalars(
                select(Reward)
                .where(Reward.project_id == config.project_id, Reward.tenant_id == config.tenant_id)
                .order_by(Reward.id)
                .limit(limit)
                .offset(offset)
            )
        ]

    @app.post("/api/business/v1/admin/rewards", dependencies=[Depends(csrf)], status_code=201)
    def create_reward(body: RewardInput, db: Db, actor: Current) -> dict[str, Any]:
        administrator(db, actor[0].id, actor[2], config)
        row = Reward(
            project_id=config.project_id,
            tenant_id=config.tenant_id,
            data=body.model_dump(mode="json"),
        )
        db.add(row)
        db.flush()
        b.event(db, identifier(), actor[0].id, "reward_created", data={"reward_id": row.id})
        db.commit()
        return {"id": row.id, **row.data, "used": row.used}

    @app.post("/api/business/v1/admin/rewards/{reward_id}", dependencies=[Depends(csrf)])
    def update_reward(reward_id: str, body: RewardInput, db: Db, actor: Current) -> dict[str, Any]:
        administrator(db, actor[0].id, actor[2], config)
        row = db.scalar(
            select(Reward)
            .where(
                Reward.id == reward_id,
                Reward.project_id == config.project_id,
                Reward.tenant_id == config.tenant_id,
            )
            .with_for_update()
        )
        if not row:
            b.fail("reward_missing", "Reward not found", 404)
        assert row is not None
        if body.quantity < row.used:
            b.fail("reward_quantity", "Quantity cannot be below completed redemptions")
        row.data = body.model_dump(mode="json")
        db.commit()
        return {"id": row.id, **row.data, "used": row.used}

    @app.post("/api/business/v1/rewards/{reward_id}/redeem", dependencies=[Depends(csrf)])
    def redeem(reward_id: str, body: Redeem, db: Db, actor: Current) -> dict[str, Any]:
        account = actor[0]
        db.refresh(account, with_for_update=True)
        key = "redemption:" + account.id + ":" + body.idempotency_key
        existing = db.get(b.Event, key)
        if existing:
            if existing.data["reward_id"] != reward_id:
                b.fail("idempotency_conflict", "Redemption key belongs to another reward")
            return {"id": existing.id, **existing.data}
        row = db.scalar(
            select(Reward)
            .where(
                Reward.id == reward_id,
                Reward.project_id == config.project_id,
                Reward.tenant_id == config.tenant_id,
            )
            .with_for_update()
        )
        if not row:
            b.fail("reward_missing", "Reward not found", 404)
        assert row is not None
        reward = RewardInput.model_validate(row.data)
        if not reward.active or not reward.valid_from <= now() < reward.valid_until:
            b.fail("reward_ineligible", "Reward is not currently available")
        events = db.scalars(select(b.Event).where(b.Event.account_id == account.id)).all()
        balance = sum(e.points for e in events)
        if balance < reward.points:
            b.fail("insufficient_points", "Insufficient available loyalty points")
        redemptions = sum(
            e.kind == "points_redeemed" and e.data.get("reward_id") == row.id for e in events
        )
        if row.used >= reward.quantity or redemptions >= reward.per_customer:
            b.fail("reward_limit", "Reward stock or customer limit reached")
        row.used += 1
        data = {
            "reward_id": row.id,
            "reward_snapshot": row.data,
            "status": "REDEEMED",
            "simulated_fulfilment": True,
        }
        b.event(db, key, account.id, "points_redeemed", points=-reward.points, data=data)
        db.commit()
        return {"id": key, **data}

    @app.get("/api/business/v1/referrals")
    def referrals(db: Db, actor: Current) -> dict[str, Any]:
        own = db.get(Referral, actor[0].id)
        children = db.scalars(select(Referral).where(Referral.referrer_id == actor[0].id)).all()
        return {
            "my_referral_account_id": actor[0].id,
            "referrer_account_id": own.referrer_id if own else None,
            "direct_referrals": [
                {
                    "account_id": r.customer_id,
                    "qualified": db.get(b.Event, "referral:" + r.customer_id) is not None,
                }
                for r in children
            ],
            "indirect_rewards_enabled": False,
        }

    @app.post("/api/business/v1/referrals", dependencies=[Depends(csrf)])
    def link_referral(body: Refer, db: Db, actor: Current) -> dict[str, Any]:
        # Serialize the relationship graph on a scoped config row. This avoids cycles
        # from concurrent A->B and B->A inserts without relying on prechecks alone.
        key = config.project_id + ":" + config.tenant_id
        cfg = db.get(b.BusinessConfig, key)
        if not cfg:
            b.fail(
                "configuration_required", "Administrator must save policy before linking referrals"
            )
        db.refresh(cfg, with_for_update=True)
        account = actor[0]
        if db.get(Referral, account.id):
            b.fail("referral_exists", "Referral relationship is already recorded")
        if db.scalar(select(b.Booking).where(b.Booking.owner_id == account.id)):
            b.fail("referral_too_late", "Referral must be recorded before the first booking")
        seen = {account.id}
        candidate: str | None = body.referrer_account_id
        while candidate:
            if candidate in seen:
                b.fail(
                    "referral_cycle", "Self-referral or circular relationships are not permitted"
                )
            seen.add(candidate)
            target = db.get(Account, candidate)
            if (
                not target
                or not target.active
                or target.project_id != config.project_id
                or target.tenant_id != config.tenant_id
            ):
                b.fail("referrer_missing", "Eligible referrer not found", 404)
            relation = db.get(Referral, candidate)
            candidate = relation.referrer_id if relation else None
        db.add(Referral(customer_id=account.id, referrer_id=body.referrer_account_id))
        db.commit()
        return {"status": "linked", "indirect_rewards_enabled": False}
