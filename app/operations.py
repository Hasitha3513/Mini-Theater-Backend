"""Representative persistent business catalogues and append-only manual journal entries.

These are deliberately not represented as complete marketing/CMS/accounting engines.
"""

import hashlib
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Query
from pydantic import AwareDatetime, Field, model_validator
from sqlalchemy import JSON, Select, String, func, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app import business as b
from app.config import Settings
from app.identity import Identity
from app.models import Account, Base, LoginSession, identifier
from app.onboarding import administrator

KINDS = {
    "room-categories",
    "promo-codes",
    "services",
    "advertisements",
    "offers",
    "promotions",
    "discounts",
    "membership-benefits",
    "membership-tiers",
    "inventory",
    "room-layouts",
    "content",
    "notification-templates",
}


PUBLIC_KINDS = {"content", "offers"}
CONNECTED_KINDS = PUBLIC_KINDS | {"room-categories", "promo-codes"}


class Catalogue(Base):
    __tablename__ = "business_catalogues"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    project_id: Mapped[str] = mapped_column(String(128))
    tenant_id: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(40), index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    published: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


OfferTier = Literal["bronze", "silver", "gold", "platinum"]
VENUE = ZoneInfo("Asia/Colombo")
TIER_THRESHOLDS: tuple[tuple[int, OfferTier], ...] = (
    (1000, "platinum"),
    (500, "gold"),
    (200, "silver"),
    (0, "bronze"),
)


class OfferRecurrence(b.Strict):
    weekdays: list[Annotated[int, Field(ge=0, le=6, strict=True)]] = Field(
        min_length=1, max_length=7
    )
    start_minute: int = Field(ge=0, lt=1440, strict=True)
    end_minute: int = Field(gt=0, le=1440, strict=True)

    @model_validator(mode="after")
    def window(self) -> "OfferRecurrence":
        if self.end_minute <= self.start_minute or len(set(self.weekdays)) != len(self.weekdays):
            raise ValueError("Choose distinct weekdays and an ordered time window")
        return self


class OfferPricing(b.Strict):
    percent: int | None = Field(default=None, gt=0, le=100, strict=True)
    fixed_minor: int | None = Field(default=None, gt=0, le=100000000, strict=True)
    priority: int = Field(ge=0, le=10000, strict=True)
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    room_id: str | None = Field(default=None, min_length=1, max_length=36)
    tier: OfferTier | None = None
    recurring: OfferRecurrence | None = None
    max_uses: int | None = Field(default=None, gt=0, le=1000000, strict=True)

    @model_validator(mode="after")
    def window(self) -> "OfferPricing":
        if self.ends_at <= self.starts_at:
            raise ValueError("Offer end must follow its start")
        if (self.percent is None) == (self.fixed_minor is None):
            raise ValueError("Select one percentage or fixed discount")
        return self


def lock_offer_usage(db: Session, project_id: str, tenant_id: str) -> None:
    if db.get_bind().dialect.name == "postgresql":
        scope = hashlib.sha256(repr(("offer-publication", project_id, tenant_id)).encode()).digest()
        db.execute(select(func.pg_advisory_xact_lock(int.from_bytes(scope[:8], signed=True))))


def offer_tier(db: Session, actor: Account) -> OfferTier:
    points = db.scalar(
        select(func.coalesce(func.sum(b.Event.points), 0)).where(
            b.Event.account_id == actor.id,
            b.Event.kind.in_(["points_earned", "points_reversed", "referral_qualified"]),
        )
    )
    total = max(0, points or 0)
    return next(tier for minimum, tier in TIER_THRESHOLDS if total >= minimum)


def offer_uses(db: Session, offer: Catalogue) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(b.Booking)
            .join(b.Room)
            .where(
                b.Room.project_id == offer.project_id,
                b.Room.tenant_id == offer.tenant_id,
                b.Booking.quote["applied_offer"]["id"].as_string() == offer.id,
            )
        )
        or 0
    )


def recurring_window(rule: OfferPricing, day: datetime) -> tuple[datetime, datetime]:
    if not rule.recurring:
        return day, day + timedelta(days=1)
    if day.weekday() not in rule.recurring.weekdays:
        return day, day
    return (
        day + timedelta(minutes=rule.recurring.start_minute),
        day + timedelta(minutes=rule.recurring.end_minute),
    )


def offer_windows_overlap(left: OfferPricing, right: OfferPricing) -> bool:
    start = max(left.starts_at, right.starts_at).astimezone(VENUE)
    end = min(left.ends_at, right.ends_at).astimezone(VENUE)
    if start >= end:
        return False
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    # The first day may be clipped. Check the following full weekly cycle.
    for _ in range(8):
        if day >= end:
            break
        left_start, left_end = recurring_window(left, day)
        right_start, right_end = recurring_window(right, day)
        if max(start, left_start, right_start) < min(end, left_end, right_end):
            return True
        day += timedelta(days=1)
    return False


def active_offer_records(
    db: Session, project_id: str, tenant_id: str, kind: str = "offers"
) -> list[Catalogue]:
    return list(
        db.scalars(
            select(Catalogue).where(
                Catalogue.project_id == project_id,
                Catalogue.tenant_id == tenant_id,
                Catalogue.kind == kind,
                Catalogue.published["active"].as_boolean().is_(True),
                Catalogue.published["pricing"].as_string().is_not(None),
            )
        )
    )


def eligible_offers(
    db: Session, room: b.Room, start: datetime, actor: Account, code: str = ""
) -> list[tuple[Catalogue, OfferPricing]]:
    result = []
    tier: OfferTier | None = None
    local = start.astimezone(VENUE)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    records = active_offer_records(db, room.project_id, room.tenant_id)
    if code.strip():
        records.extend(
            row
            for row in active_offer_records(db, room.project_id, room.tenant_id, "promo-codes")
            if row.published.get("code") == code.strip().upper()
        )
    for row in records:
        rule = OfferPricing.model_validate(row.published["pricing"])
        if rule.room_id not in (None, room.id) or not rule.starts_at <= start < rule.ends_at:
            continue
        left, right = recurring_window(rule, day)
        if not left <= local < right:
            continue
        if rule.tier is not None:
            if tier is None:
                tier = offer_tier(db, actor)
            if rule.tier != tier:
                continue
        if rule.max_uses is not None and offer_uses(db, row) >= rule.max_uses:
            continue
        result.append((row, rule))
    return result


class CatalogueInput(b.Strict):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)
    active: bool = False
    pricing: OfferPricing | None = None
    code: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,29}$")
    image_asset: str | None = Field(default=None, pattern=r"^/images/room-[1-6]\.webp$")
    # Structured plain text only. No arbitrary executable HTML/JS or external CTA.


class CategoryAssignment(b.Strict):
    category_id: str | None = Field(min_length=1, max_length=36)
    expected_category_id: str | None = Field(min_length=1, max_length=36)


class Journal(b.Strict):
    kind: Literal["income", "expense"]
    amount_minor: int = Field(gt=0, le=1000000000, strict=True)
    description: str = Field(min_length=1, max_length=1000)
    category: str = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9-]{8,80}$")
    simulated: Literal[True]


def install_operations(
    app: FastAPI,
    config: Settings,
    database: Callable[..., Iterator[Session]],
    current: Callable[..., object],
    csrf: Callable[..., None],
) -> None:
    Db = Annotated[Session, Depends(database)]
    Current = Annotated[tuple[Account, LoginSession, Identity], Depends(current)]

    def admin(db: Session, actor: tuple[Account, LoginSession, Identity]) -> None:
        administrator(db, actor[0].id, actor[2], config)

    def catalogue_draft(
        kind: str, body: CatalogueInput, db: Session, owner: Account
    ) -> dict[str, Any]:
        if body.image_asset is not None and kind != "offers":
            b.fail("offer_image_scope", "Only offers can use the catalogue image field", 422)
        if kind == "promo-codes":
            if body.code is None or body.pricing is None:
                b.fail("promo_required", "A code and pricing rule are required", 422)
        elif body.code is not None:
            b.fail("promo_scope", "Codes belong in the promo-code catalogue", 422)
        if body.pricing is not None:
            if kind not in {"offers", "promo-codes"}:
                b.fail("offer_pricing_scope", "Only offers and promo codes can have pricing", 422)
            if body.pricing.room_id:
                b.room_for(db, body.pricing.room_id, owner, lock=False)
        result = body.model_dump(mode="json", exclude_none=True)
        if body.code:
            result["code"] = body.code.upper()
        return result

    def lock_offer_publication(db: Session) -> None:
        lock_offer_usage(db, config.project_id, config.tenant_id)
        # Hold creation locks its room before repricing. Changes to globally scoped
        # offers must serialize against any room covered by the old or new snapshot.
        db.scalars(
            select(b.Room.id)
            .where(b.Room.project_id == config.project_id, b.Room.tenant_id == config.tenant_id)
            .order_by(b.Room.id)
            .with_for_update()
        ).all()

    def validate_offer_publication(db: Session, row: Catalogue) -> None:
        if not row.data.get("active") or not row.data.get("pricing"):
            return
        rule = OfferPricing.model_validate(row.data["pricing"])
        for other in active_offer_records(db, row.project_id, row.tenant_id):
            if other.id == row.id:
                continue
            previous = OfferPricing.model_validate(other.published["pricing"])
            if (
                rule.priority == previous.priority
                and rule.room_id == previous.room_id
                and rule.tier == previous.tier
                and offer_windows_overlap(rule, previous)
            ):
                b.fail("offer_overlap", "An offer with this scope and priority already overlaps")

    def category_rooms_query() -> Select[b.Room]:
        return select(b.Room).where(
            b.Room.project_id == config.project_id, b.Room.tenant_id == config.tenant_id
        )

    def assigned_category_rooms(category_id: str) -> Select[b.Room]:
        return category_rooms_query().where(b.Room.data["category_id"].as_string() == category_id)

    @app.get("/api/business/v1/admin/room-category-assignments")
    def category_assignments(
        db: Db,
        actor: Current,
        category_id: str | None = Query(None, max_length=36),
        q: str = Query("", max_length=120),
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        admin(db, actor)
        query = assigned_category_rooms(category_id) if category_id else category_rooms_query()
        if q.strip():
            query = query.where(
                b.Room.data["name"].as_string().icontains(q.strip(), autoescape=True)
            )
        return [
            {"id": room.id, "name": room.data["name"], "category_id": room.data.get("category_id")}
            for room in db.scalars(
                query.order_by(b.Room.data["name"].as_string(), b.Room.id)
                .limit(limit)
                .offset(offset)
            )
        ]

    @app.post(
        "/api/business/v1/admin/room-category-assignments/{room_id}", dependencies=[Depends(csrf)]
    )
    def assign_category(
        room_id: str, body: CategoryAssignment, db: Db, actor: Current
    ) -> dict[str, Any]:
        admin(db, actor)
        lock_offer_usage(db, config.project_id, config.tenant_id)
        room = b.room_for(db, room_id, actor[0])
        previous = room.data.get("category_id")
        if previous == body.category_id:
            return {"id": room.id, "category_id": previous}
        if previous != body.expected_category_id:
            b.fail("category_changed", "The room category changed. Refresh and try again")
        if body.category_id:
            category = db.scalar(
                select(Catalogue).where(
                    Catalogue.id == body.category_id,
                    Catalogue.kind == "room-categories",
                    Catalogue.project_id == config.project_id,
                    Catalogue.tenant_id == config.tenant_id,
                    Catalogue.published["active"].as_boolean().is_(True),
                )
            )
            if category is None:
                b.fail("category_missing", "Choose an active published room category", 404)
        room.data = {**room.data, "category_id": body.category_id}
        b.event(
            db,
            identifier(),
            actor[0].id,
            "room_category_assigned",
            data={"room_id": room.id, "from": previous, "to": body.category_id},
        )
        db.commit()
        return {"id": room.id, "category_id": body.category_id}

    @app.get("/api/business/v1/catalogues/{kind}/published")
    def public_catalogue(
        kind: Literal["content", "offers"],
        db: Db,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        rows = db.scalars(
            select(Catalogue)
            .where(
                Catalogue.project_id == config.project_id,
                Catalogue.tenant_id == config.tenant_id,
                Catalogue.kind == kind,
                Catalogue.published["active"].as_boolean().is_(True),
            )
            .order_by(Catalogue.id)
            .limit(limit)
            .offset(offset)
        )
        return [
            {
                "id": row.id,
                "name": row.published["name"],
                "description": row.published["description"],
                **(
                    {"image_asset": row.published["image_asset"]}
                    if row.published.get("image_asset")
                    else {}
                ),
            }
            for row in rows
        ]

    @app.get("/api/business/v1/admin/catalogues/{kind}")
    def catalogue(
        kind: str,
        db: Db,
        actor: Current,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
        q: str = Query("", max_length=120),
    ) -> dict[str, Any]:
        admin(db, actor)
        if kind not in KINDS:
            b.fail("catalogue_missing", "Unknown representative catalogue", 404)
        query = select(Catalogue).where(
            Catalogue.project_id == config.project_id,
            Catalogue.tenant_id == config.tenant_id,
            Catalogue.kind == kind,
        )
        if q.strip():
            term = q.strip()
            name_match = Catalogue.data["name"].as_string().icontains(term, autoescape=True)
            if kind == "promo-codes":
                query = query.where(
                    or_(
                        name_match,
                        Catalogue.data["code"].as_string().icontains(term, autoescape=True),
                        Catalogue.published["code"].as_string().icontains(term, autoescape=True),
                    )
                )
            else:
                query = query.where(name_match)
        rows = list(db.scalars(query.order_by(Catalogue.id).limit(limit).offset(offset)))
        return {
            "coverage": "CONNECTED" if kind in CONNECTED_KINDS else "REPRESENTATIVE",
            "operational_engine_connected": kind in CONNECTED_KINDS,
            "records": [
                {
                    "id": row.id,
                    "draft": row.data,
                    "published": row.published,
                    **({"usage_count": offer_uses(db, row)} if kind == "promo-codes" else {}),
                    **(
                        {
                            "room_count": db.scalar(
                                select(func.count()).select_from(
                                    assigned_category_rooms(row.id).subquery()
                                )
                            )
                        }
                        if kind == "room-categories"
                        else {}
                    ),
                }
                for row in rows
            ],
        }

    @app.post("/api/business/v1/admin/catalogues/{kind}", dependencies=[Depends(csrf)])
    def create(kind: str, body: CatalogueInput, db: Db, actor: Current) -> dict[str, Any]:
        admin(db, actor)
        if kind not in KINDS:
            b.fail("catalogue_missing", "Unknown representative catalogue", 404)
        row = Catalogue(
            project_id=config.project_id,
            tenant_id=config.tenant_id,
            kind=kind,
            data=catalogue_draft(kind, body, db, actor[0]),
        )
        db.add(row)
        db.flush()
        b.event(
            db, identifier(), actor[0].id, "catalogue_created", data={"id": row.id, "kind": kind}
        )
        db.commit()
        return {"id": row.id, "draft": row.data, "published": row.published}

    @app.post("/api/business/v1/admin/catalogues/{kind}/{record_id}", dependencies=[Depends(csrf)])
    def update(
        kind: str, record_id: str, body: CatalogueInput, db: Db, actor: Current
    ) -> dict[str, Any]:
        admin(db, actor)
        row = db.scalar(
            select(Catalogue)
            .where(
                Catalogue.id == record_id,
                Catalogue.kind == kind,
                Catalogue.project_id == config.project_id,
                Catalogue.tenant_id == config.tenant_id,
            )
            .with_for_update()
        )
        if row is None:
            b.fail("catalogue_missing", "Record not found", 404)
        assert row is not None
        row.data = catalogue_draft(kind, body, db, actor[0])
        db.commit()
        return {"id": row.id, "draft": row.data, "published": row.published}

    @app.post(
        "/api/business/v1/admin/catalogues/{kind}/{record_id}/publish", dependencies=[Depends(csrf)]
    )
    def publish(kind: str, record_id: str, db: Db, actor: Current) -> dict[str, Any]:
        admin(db, actor)
        if kind in {"offers", "promo-codes"}:
            lock_offer_publication(db)
        elif kind == "room-categories":
            lock_offer_usage(db, config.project_id, config.tenant_id)
        row = db.scalar(
            select(Catalogue)
            .where(
                Catalogue.id == record_id,
                Catalogue.kind == kind,
                Catalogue.project_id == config.project_id,
                Catalogue.tenant_id == config.tenant_id,
            )
            .with_for_update()
        )
        if row is None:
            b.fail("catalogue_missing", "Record not found", 404)
        assert row is not None
        if kind == "offers":
            validate_offer_publication(db, row)
        if kind == "room-categories" and not row.data.get("active"):
            if db.scalar(assigned_category_rooms(row.id).limit(1)) is not None:
                b.fail("category_in_use", "Unassign rooms before deactivating their category")
        if kind == "promo-codes" and row.data.get("active"):
            code = row.data["code"]
            duplicate = db.scalar(
                select(Catalogue.id)
                .where(
                    Catalogue.project_id == row.project_id,
                    Catalogue.tenant_id == row.tenant_id,
                    Catalogue.kind == kind,
                    Catalogue.id != row.id,
                    Catalogue.published["active"].as_boolean().is_(True),
                    Catalogue.published["code"].as_string() == code,
                )
                .limit(1)
            )
            if duplicate:
                b.fail("promo_code_conflict", "This promo code is already active")
        row.published = dict(row.data)
        b.event(db, identifier(), actor[0].id, "catalogue_published", data={"id": row.id})
        db.commit()
        return {
            "id": row.id,
            "published": row.published,
            "operational_engine_connected": kind in CONNECTED_KINDS,
        }

    @app.post("/api/business/v1/admin/journal", dependencies=[Depends(csrf)])
    def journal(body: Journal, db: Db, actor: Current) -> dict[str, Any]:
        admin(db, actor)
        key = "manual:" + actor[0].id + ":" + body.idempotency_key
        existing = db.get(b.Event, key)
        data = body.model_dump()
        if existing:
            if existing.data != data:
                b.fail("idempotency_conflict", "Journal key belongs to another entry")
        else:
            b.event(
                db,
                key,
                actor[0].id,
                body.kind,
                amount=body.amount_minor if body.kind == "income" else -body.amount_minor,
                data=data,
            )
        db.commit()
        return {"id": key, "simulated": True, "posted": True}

    @app.get("/api/business/v1/admin/journal")
    def entries(
        db: Db, actor: Current, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        admin(db, actor)
        return [
            {
                "id": e.id,
                "kind": e.kind,
                "booking_id": e.booking_id,
                "amount_minor": e.amount_minor,
                "created_at": b.aware(e.created_at),
                "data": e.data,
            }
            for e in db.scalars(
                select(b.Event)
                .join(Account)
                .where(
                    Account.project_id == config.project_id,
                    Account.tenant_id == config.tenant_id,
                    b.Event.kind.in_(["income", "expense", "refund_completed"]),
                )
                .order_by(b.Event.created_at.desc(), b.Event.id)
                .limit(limit)
                .offset(offset)
            )
        ]
