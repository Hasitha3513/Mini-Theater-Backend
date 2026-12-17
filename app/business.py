"""Canonical cinema business records and transactional provisional demonstration rules.

No external payment, identity extraction or notification delivery occurs here.
"""

import hashlib
import json
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, String, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.documents import Upload
from app.errors import ServiceError
from app.models import Account, Base, identifier, now
from app.refund_confirmation import RefundConfirmationReader

STATES = [
    "NOT VERIFIED",
    "PROFILE INCOMPLETE",
    "DOCUMENTS REQUIRED",
    "DOCUMENTS SUBMITTED",
    "SYSTEM VALIDATION IN PROGRESS",
    "SYSTEM VALIDATION FAILED",
    "SYSTEM VERIFIED — PENDING ADMIN REVIEW",
    "ADMIN REVIEW IN PROGRESS",
    "ADDITIONAL INFORMATION REQUIRED",
    "RESUBMISSION REQUIRED",
    "ADMIN VERIFIED — FULLY APPROVED",
    "REJECTED",
    "REVOKED",
    "EXPIRED",
]
ACTIVE_REFUNDS = {
    "REQUESTED",
    "UNDER_REVIEW",
    "ADDITIONAL_INFORMATION_REQUIRED",
    "APPROVED",
    "PARTIALLY_APPROVED",
    "PROCESSING",
}


class Profile(Base):
    __tablename__ = "customer_profiles"
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    identity_status: Mapped[str] = mapped_column(String(64), default="NOT VERIFIED")
    identity_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    identity_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Room(Base):
    __tablename__ = "cinema_rooms"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    project_id: Mapped[str] = mapped_column(String(128))
    tenant_id: Mapped[str] = mapped_column(String(128), default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class Booking(Base):
    __tablename__ = "cinema_bookings"
    __table_args__ = (UniqueConstraint("owner_id", "idempotency_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    owner_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    room_id: Mapped[str] = mapped_column(ForeignKey("cinema_rooms.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(80))
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    blocked_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    blocked_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(32), default="HELD")
    quote: Mapped[dict[str, Any]] = mapped_column(JSON)
    payment: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    invoice: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Event(Base):
    __tablename__ = "business_events"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    account_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    booking_id: Mapped[str | None] = mapped_column(ForeignKey("cinema_bookings.id"), nullable=True)
    kind: Mapped[str] = mapped_column(String(48))
    amount_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    points: Mapped[int] = mapped_column(BigInteger, default=0)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Refund(Base):
    __tablename__ = "booking_refunds"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    booking_id: Mapped[str] = mapped_column(ForeignKey("cinema_bookings.id"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    status: Mapped[str] = mapped_column(String(40), default="REQUESTED")
    requested_minor: Mapped[int] = mapped_column(BigInteger)
    approved_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    reason: Mapped[str] = mapped_column(String(1000))
    policy: Mapped[dict[str, Any]] = mapped_column(JSON)
    history: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class BusinessConfig(Base):
    __tablename__ = "business_configuration"
    scope: Mapped[str] = mapped_column(String(260), primary_key=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileInput(Strict):
    first_name: str = Field(min_length=1, max_length=80)
    last_name: str = Field(min_length=1, max_length=80)
    birth_date: date
    synthetic_nic: str = Field(pattern=r"^DEMO-[A-Za-z0-9-]{4,32}$")
    synthetic_data: Literal[True]


class Opening(Strict):
    weekday: int = Field(ge=0, le=6)
    start_minute: int = Field(ge=0, lt=1440)
    end_minute: int = Field(gt=0, le=2880)

    @model_validator(mode="after")
    def interval(self) -> "Opening":
        if self.end_minute <= self.start_minute:
            raise ValueError("Opening interval must have positive duration")
        return self


class Extra(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9-]{1,36}$")
    name: str = Field(min_length=1, max_length=80)
    amount_minor: int = Field(ge=0, le=100000000, strict=True)
    per_hour: bool = False
    mandatory: bool = False


class Discount(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9-]{1,36}$")
    priority: int = Field(ge=0, le=10000)
    percent: int = Field(ge=0, le=100)
    code: str = Field(default="", max_length=30)
    starts_at: datetime
    ends_at: datetime

    @model_validator(mode="after")
    def interval(self) -> "Discount":
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("Discount timestamps must include timezone")
        if self.ends_at <= self.starts_at:
            raise ValueError("Discount end must follow start")
        return self


class CommercialWindow(Strict):
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(default_factory=list, max_length=7)
    calendar: Literal["all", "holiday", "regular"] = "all"
    start_minute: int = Field(default=0, ge=0, lt=1440)
    end_minute: int = Field(default=1440, gt=0, le=1440)
    minimum_minutes: int = Field(default=30, ge=30, le=1440)
    maximum_minutes: int = Field(default=1440, ge=30, le=1440)

    @model_validator(mode="after")
    def ordered_window(self) -> "CommercialWindow":
        if (
            self.ends_at <= self.starts_at
            or self.end_minute <= self.start_minute
            or self.minimum_minutes > self.maximum_minutes
            or len(set(self.weekdays)) != len(self.weekdays)
        ):
            raise ValueError("Invalid commercial rule window")
        return self

    def matches(self, local: datetime, duration: int, holiday: bool) -> bool:
        return (
            self.starts_at <= local < self.ends_at
            and (not self.weekdays or local.weekday() in self.weekdays)
            and self.start_minute <= local.hour * 60 + local.minute < self.end_minute
            and self.minimum_minutes <= duration <= self.maximum_minutes
            and (self.calendar == "all" or (self.calendar == "holiday") == holiday)
        )


class CommercialRule(CommercialWindow):
    id: str = Field(pattern=r"^[a-zA-Z0-9-]{1,36}$")
    name: str = Field(min_length=1, max_length=80)
    active: bool = True


class RoomRate(CommercialRule):
    priority: int = Field(ge=0, le=10000)
    mode: Literal["hourly", "fixed"]
    amount_minor: int = Field(gt=0, le=100000000, strict=True)

    def overlaps(self, other: "RoomRate") -> bool:
        return (
            self.active
            and other.active
            and self.priority == other.priority
            and self.starts_at < other.ends_at
            and other.starts_at < self.ends_at
            and (
                self.calendar == "all" or other.calendar == "all" or self.calendar == other.calendar
            )
            and (
                not self.weekdays
                or not other.weekdays
                or bool(set(self.weekdays) & set(other.weekdays))
            )
            and self.start_minute < other.end_minute
            and other.start_minute < self.end_minute
            and self.minimum_minutes <= other.maximum_minutes
            and other.minimum_minutes <= self.maximum_minutes
        )


class ConditionalFee(CommercialRule):
    mode: Literal["flat", "percent"]
    value: int = Field(gt=0, le=100000000, strict=True)
    mandatory: bool = True
    minimum_guests: int = Field(default=1, ge=1, le=500)

    @model_validator(mode="after")
    def check_percent(self) -> "ConditionalFee":
        if self.mode == "percent" and self.value > 100:
            raise ValueError("Fee percentage cannot exceed 100")
        return self


class DurationTemplate(Strict):
    name: str = Field(min_length=1, max_length=80)
    active: bool = True
    min_minutes: int = Field(ge=30, le=1440)
    max_minutes: int = Field(ge=30, le=1440)
    step_minutes: int = Field(ge=5, le=120)

    @model_validator(mode="after")
    def aligned(self) -> "DurationTemplate":
        if (
            self.min_minutes > self.max_minutes
            or self.min_minutes % self.step_minutes
            or self.max_minutes % self.step_minutes
        ):
            raise ValueError("Template limits must be ordered multiples of the booking interval")
        return self


class RoomInput(Strict):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(max_length=1000)
    capacity: int = Field(ge=1, le=500)
    active: bool = True
    hourly_minor: int = Field(ge=1, le=100000000, strict=True)
    min_minutes: int = Field(default=60, ge=30, le=1440)
    max_minutes: int = Field(default=240, ge=30, le=1440)
    step_minutes: int = Field(default=30, ge=5, le=120)
    buffer_minutes: int = Field(default=0, ge=0, le=240)
    timezone: Literal["Asia/Colombo"] = "Asia/Colombo"
    opening: list[Opening] = Field(min_length=1, max_length=28)
    closed_dates: list[date] = Field(default_factory=list, max_length=366)
    extras: list[Extra] = Field(default_factory=list, max_length=30)
    category_id: str | None = Field(default=None, max_length=36)
    discounts: list[Discount] = Field(default_factory=list, max_length=30)
    rate_bands: list[RoomRate] = Field(default_factory=list, max_length=30)
    conditional_fees: list[ConditionalFee] = Field(default_factory=list, max_length=30)
    holiday_dates: list[date] = Field(default_factory=list, max_length=366)
    duration_template_id: str | None = Field(default=None, max_length=36)
    fee_percent: int = Field(default=0, ge=0, le=100)
    fee_minor: int = Field(default=0, ge=0, le=100000000, strict=True)

    @model_validator(mode="after")
    def rules(self) -> "RoomInput":
        if self.max_minutes < self.min_minutes:
            raise ValueError("Invalid duration range")
        for rules in (self.rate_bands, self.conditional_fees):
            if len({rule.id for rule in rules}) != len(rules):
                raise ValueError("Duplicate commercial rule IDs")
        if any(
            rate.overlaps(other)
            for index, rate in enumerate(self.rate_bands)
            for other in self.rate_bands[index + 1 :]
        ):
            raise ValueError("Equal-priority rate bands overlap")
        if len({s.id for s in self.extras}) != len(self.extras):
            raise ValueError("Duplicate extra identifiers")
        if len({s.id for s in self.discounts}) != len(self.discounts):
            raise ValueError("Duplicate discount identifiers")
        for i, rule in enumerate(self.discounts):
            for other in self.discounts[i + 1 :]:
                if (
                    rule.priority == other.priority
                    and rule.starts_at < other.ends_at
                    and other.starts_at < rule.ends_at
                ):
                    raise ValueError("Equal-priority overlapping discount rules")
        return self


class Policy(Strict):
    hold_minutes: int = Field(default=30, ge=5, le=60)
    warning_minutes: int = Field(default=5, ge=1, le=5)
    minimum_age: int = Field(default=18, ge=1, le=120)
    identity_valid_days: int = Field(default=365, ge=1, le=3650)
    refund_days: int = Field(default=30, ge=1, le=365)
    refunds_enabled: bool = True
    full_refunds: bool = True
    partial_refunds: bool = True
    max_refund_percent: int = Field(default=100, ge=0, le=100)
    non_refundable_room_ids: list[Annotated[str, Field(min_length=1, max_length=36)]] = Field(
        default_factory=list, max_length=256
    )
    refund_eligible_statuses: list[Literal["CONFIRMED", "CANCELLED", "COMPLETED"]] = Field(
        default=["CONFIRMED", "CANCELLED", "COMPLETED"], max_length=3
    )
    minor_per_point: int = Field(default=10000, ge=1, le=100000000)
    referral_minimum_minor: int = Field(default=100000, ge=1, le=100000000)
    direct_referral_points: int = Field(default=0, ge=0, le=100000)
    # Multi-level rewards, cancellation refunds and automatic clawbacks are not enabled.


class BookingInput(Strict):
    room_id: str = Field(min_length=1, max_length=36)
    start_at: datetime
    duration_minutes: int = Field(ge=30, le=1440)
    guests: int = Field(ge=1, le=500)
    services: list[str] = Field(default_factory=list, max_length=30)
    fee_ids: list[str] = Field(default_factory=list, max_length=30)
    discount_code: str = Field(default="", max_length=30)
    quote_fingerprint: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    idempotency_key: str = Field(min_length=8, max_length=80, pattern=r"^[A-Za-z0-9-]+$")

    @model_validator(mode="after")
    def aware_start(self) -> "BookingInput":
        if self.start_at.tzinfo is None:
            raise ValueError("An explicit timezone is required")
        if len(set(self.services)) != len(self.services):
            raise ValueError("Duplicate services")
        return self


def fail(code: str, message: str, status: int = 409) -> None:
    raise ServiceError(status, code, message)


def aware(value: datetime) -> datetime:
    from datetime import UTC

    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def policy(db: Session, actor: Account) -> Policy:
    row = db.get(BusinessConfig, actor.project_id + ":" + actor.tenant_id)
    return Policy.model_validate(row.data) if row else Policy()


def profile(db: Session, actor: Account) -> Profile:
    row = db.get(Profile, actor.id)
    if row is None:
        row = Profile(
            account_id=actor.id, data={}, identity_status="NOT VERIFIED", identity_snapshot={}
        )
        db.add(row)
        db.flush()
    return row


def eligible(row: Profile) -> bool:
    return bool(
        row.identity_status in {STATES[6], STATES[7], STATES[10]}
        and row.identity_expires_at
        and aware(row.identity_expires_at) > now()
        and row.identity_snapshot.get("passed") is True
    )


def require_identity(db: Session, actor: Account) -> None:
    if not eligible(profile(db, actor)):
        fail("identity_required", "Complete current simulated identity verification first", 403)


def event(
    db: Session,
    key: str,
    actor: str,
    kind: str,
    booking: str | None = None,
    amount: int = 0,
    points: int = 0,
    data: dict[str, Any] | None = None,
) -> None:
    if not db.get(Event, key):
        db.add(
            Event(
                id=key,
                account_id=actor,
                booking_id=booking,
                kind=kind,
                amount_minor=amount,
                points=points,
                data=data or {},
            )
        )


def room_for(db: Session, room_id: str, actor: Account, lock: bool = True) -> Room:
    query = select(Room).where(
        Room.id == room_id, Room.project_id == actor.project_id, Room.tenant_id == actor.tenant_id
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    room = db.scalar(query)
    if room is None:
        fail("room_missing", "Room not found", 404)
    assert room is not None
    return room


def money(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def quote(db: Session, room: Room, body: BookingInput, actor: Account) -> dict[str, Any]:
    data = RoomInput.model_validate(room.data)
    start, end = body.start_at, body.start_at + timedelta(minutes=body.duration_minutes)
    if not data.active or start <= now():
        fail("room_unavailable", "Choose a future session in an active room")
    if (
        body.guests > data.capacity
        or body.duration_minutes < data.min_minutes
        or body.duration_minutes > data.max_minutes
        or body.duration_minutes % data.step_minutes
    ):
        fail("booking_limits", "Guest count or duration is outside configured room limits", 422)
    local = start.astimezone(ZoneInfo(data.timezone))
    local_end = end.astimezone(ZoneInfo(data.timezone))
    if local.second or local.microsecond or (local.hour * 60 + local.minute) % data.step_minutes:
        fail("slot_alignment", "Choose a configured time slot", 422)
    if any(
        local.date() <= d <= (local_end - timedelta(microseconds=1)).date()
        for d in data.closed_dates
    ):
        fail("room_closed", "Room is closed on this date")
    opened = False
    for offset in [0, -1]:
        day = local.date() + timedelta(days=offset)
        midnight = datetime.combine(day, datetime.min.time(), ZoneInfo(data.timezone))
        for interval in data.opening:
            if (
                interval.weekday == day.weekday()
                and midnight + timedelta(minutes=interval.start_minute) <= start
                and end <= midnight + timedelta(minutes=interval.end_minute)
            ):
                opened = True
    if not opened:
        fail("outside_hours", "Choose a session within opening hours")
    if any(s not in {x.id for x in data.extras} for s in body.services):
        fail("service_missing", "Selected service is unavailable", 422)
    holiday = local.date() in data.holiday_dates
    rate = max(
        (
            item
            for item in data.rate_bands
            if item.active and item.matches(local, body.duration_minutes, holiday)
        ),
        key=lambda item: item.priority,
        default=None,
    )
    base = (
        rate.amount_minor
        if rate and rate.mode == "fixed"
        else money(
            Decimal(rate.amount_minor if rate else data.hourly_minor) * body.duration_minutes / 60
        )
    )
    from app.operations import eligible_offers

    discounts = [
        r
        for r in data.discounts
        if r.starts_at <= start < r.ends_at and (not r.code or r.code == body.discount_code)
    ]
    catalogue_rules = eligible_offers(db, room, start, actor, body.discount_code)
    if (
        body.discount_code
        and not any(r.code == body.discount_code for r in discounts)
        and not any(row.kind == "promo-codes" for row, _ in catalogue_rules)
    ):
        fail("discount_invalid", "Discount code is not eligible", 422)
    candidates: list[tuple[int, int, str, int, str | None]] = [
        (-r.priority, 0, r.id, money(Decimal(base) * r.percent / 100), None) for r in discounts
    ]
    candidates.extend(
        (
            -rule.priority,
            int(rule.room_id is None),
            offer.id,
            money(Decimal(base) * rule.percent / 100)
            if rule.percent
            else min(base, rule.fixed_minor or 0),
            offer.published["name"],
        )
        for offer, rule in catalogue_rules
    )
    chosen = min(candidates, key=lambda item: item[:3]) if candidates else None
    discount = chosen[3] if chosen else 0
    lines: list[dict[str, Any]] = [
        {"name": "Room", "amount_minor": base},
        {"name": "Discount", "amount_minor": -discount},
    ]
    for extra in data.extras:
        if extra.mandatory or extra.id in body.services:
            amount = (
                money(Decimal(extra.amount_minor) * body.duration_minutes / 60)
                if extra.per_hour
                else extra.amount_minor
            )
            lines.append({"name": extra.name, "amount_minor": amount})
    lines.append(
        {
            "name": "Fees",
            "amount_minor": data.fee_minor
            + money(Decimal(base - discount) * data.fee_percent / 100),
        }
    )
    fees = [
        fee
        for fee in data.conditional_fees
        if fee.active
        and body.guests >= fee.minimum_guests
        and fee.matches(local, body.duration_minutes, holiday)
    ]
    if len(set(body.fee_ids)) != len(body.fee_ids) or not set(body.fee_ids).issubset(
        {fee.id for fee in fees if not fee.mandatory}
    ):
        fail("fee_ineligible", "Select only currently available optional fees", 422)
    for fee in fees:
        if fee.mandatory or fee.id in body.fee_ids:
            value = (
                fee.value
                if fee.mode == "flat"
                else money(Decimal(base - discount) * fee.value / 100)
            )
            lines.append({"name": fee.name, "amount_minor": value})
    cfg = policy(db, actor)
    accepted = {
        "currency": "LKR",
        "lines": lines,
        "total_minor": sum(int(line["amount_minor"]) for line in lines),
        "room_snapshot": room.data,
        "policy": cfg.model_dump(),
        "simulated_financial_processing": True,
    }
    if chosen and chosen[4] is not None:
        applied_offer = {"id": chosen[2], "name": chosen[4]}
        if any(row.id == chosen[2] and row.kind == "promo-codes" for row, _ in catalogue_rules):
            applied_offer["kind"] = "promo_code"
        accepted["applied_offer"] = applied_offer
    accepted["fingerprint"] = hashlib.sha256(
        json.dumps(accepted, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return accepted


def reserve(db: Session, actor: Account, body: BookingInput) -> Booking:
    # Owner then room lock order is shared with mutations.
    db.refresh(actor, with_for_update=True)
    from app.operations import lock_offer_usage

    # A tenant-wide offer budget can be shared by different rooms.
    lock_offer_usage(db, actor.project_id, actor.tenant_id)
    room = room_for(db, body.room_id, actor)
    existing = db.scalar(
        select(Booking).where(
            Booking.owner_id == actor.id, Booking.idempotency_key == body.idempotency_key
        )
    )
    request = body.model_dump(mode="json")
    if not body.fee_ids:
        request.pop("fee_ids")
    if existing:
        if existing.request != request:
            fail("idempotency_conflict", "Idempotency key belongs to another request")
        return existing
    require_identity(db, actor)
    accepted = quote(db, room, body, actor)
    if body.quote_fingerprint != accepted["fingerprint"]:
        fail("quote_changed", "Check and accept the current price before reserving")
    end = body.start_at + timedelta(minutes=body.duration_minutes)
    buffer = timedelta(minutes=room.data["buffer_minutes"])
    left, right = body.start_at - buffer, end + buffer
    overlap = db.scalar(
        select(Booking).where(
            Booking.room_id == room.id,
            Booking.blocked_start < right,
            Booking.blocked_end > left,
            (
                (Booking.status.in_(["PENDING_REVIEW", "PAYMENT_REJECTED", "CONFIRMED"]))
                | ((Booking.status == "HELD") & (Booking.expires_at > now()))
            ),
        )
    )
    if overlap:
        fail("reservation_conflict", "This room/time is already reserved")
    row = Booking(
        id=identifier(),
        owner_id=actor.id,
        room_id=room.id,
        idempotency_key=body.idempotency_key,
        request=request,
        start_at=body.start_at,
        end_at=end,
        blocked_start=left,
        blocked_end=right,
        expires_at=now() + timedelta(minutes=accepted["policy"]["hold_minutes"]),
        quote=accepted,
        status="HELD",
        payment={},
        invoice={},
    )
    db.add(row)
    db.flush()
    event(db, "hold:" + row.id, actor.id, "reservation_created", row.id)
    db.commit()
    return row


def booking_for(db: Session, booking_id: str, actor: Account, staff: bool = False) -> Booking:
    db.refresh(actor, with_for_update=True)
    row = db.get(Booking, booking_id)
    if row is None:
        fail("booking_missing", "Booking not found", 404)
    assert row is not None
    room_for(db, row.room_id, actor)
    db.refresh(row, with_for_update=True)
    if row.owner_id != actor.id and not staff:
        fail("booking_missing", "Booking not found", 404)
    return row


def payment_submit(db: Session, row: Booking, actor: Account, upload_id: str) -> Booking:
    require_identity(db, actor)
    if row.status == "HELD" and aware(row.expires_at) <= now():
        fail("hold_expired", "Reservation expired; create a new reservation")
    if row.status not in {"HELD", "PAYMENT_REJECTED", "PENDING_REVIEW"}:
        fail("booking_state", "Payment cannot be submitted for this booking")
    db.refresh(actor, with_for_update=True)
    document = db.scalar(select(Upload).where(Upload.id == upload_id).with_for_update())
    if (
        not document
        or document.owner_id != actor.id
        or document.purpose != "payment_slip"
        or document.status != "READY"
    ):
        fail("slip_not_ready", "Select an owned, cleared payment slip", 422)
    if row.status == "PENDING_REVIEW":
        if row.payment.get("upload_id") != upload_id:
            fail("payment_pending", "Payment is already awaiting review")
        return row
    # Documents are single-use across booking submissions, including historical ones.
    for prior in db.scalars(select(Booking).where(Booking.owner_id == actor.id)):
        if prior.id != row.id and prior.payment.get("upload_id") == upload_id:
            fail("slip_used", "This slip is already linked to another booking")
    if row.status == "PAYMENT_REJECTED" and row.payment.get("upload_id") == upload_id:
        fail("slip_unchanged", "Select a new slip for resubmission")
    previous = row.payment.get("history", [])
    row.payment = {
        "upload_id": upload_id,
        "submitted_at": now().isoformat(),
        "history": previous + [{"status": "submitted", "at": now().isoformat()}],
    }
    row.status = "PENDING_REVIEW"
    event(db, "submitted:" + row.id + ":" + upload_id, actor.id, "payment_submitted", row.id)
    db.commit()
    return row


def payment_review(
    db: Session, row: Booking, actor: Account, approve: bool, reason: str
) -> Booking:
    if row.status == "CONFIRMED" and approve:
        return row
    if row.status != "PENDING_REVIEW":
        fail("payment_state", "Payment is not awaiting review")
    if not reason.strip():
        fail("reason_required", "A review reason is required", 422)
    row.payment = {
        **row.payment,
        "reviewer_id": actor.id,
        "reason": reason,
        "history": row.payment.get("history", [])
        + [
            {
                "status": "approved" if approve else "rejected",
                "at": now().isoformat(),
                "reason": reason,
            }
        ],
    }
    if not approve:
        row.status = "PAYMENT_REJECTED"
        event(
            db,
            "rejected:" + row.id + ":" + row.payment["upload_id"],
            row.owner_id,
            "payment_rejected",
            row.id,
            data={"message": reason},
        )
    else:
        from app.benefits import qualify

        row.status = "CONFIRMED"
        customer = db.get(Account, row.owner_id)
        assert customer is not None
        row.invoice = {
            "number": "TN-" + row.id,
            "booking_id": row.id,
            "paid_at": now().isoformat(),
            "quote": row.quote,
            "paid_minor": row.quote["total_minor"],
            "customer": profile(db, customer).data,
            "sample": True,
        }
        event(
            db, "income:" + row.id, row.owner_id, "income", row.id, amount=row.quote["total_minor"]
        )
        points = row.quote["total_minor"] // row.quote["policy"]["minor_per_point"]
        event(db, "points:" + row.id, row.owner_id, "points_earned", row.id, points=points)
        qualify(db, row)
        event(
            db,
            "confirmed:" + row.id,
            row.owner_id,
            "booking_confirmed",
            row.id,
            data={"message": "Simulated payment approved; sample invoice available"},
        )
    db.commit()
    return row


def refund_request(db: Session, row: Booking, amount: int, reason: str) -> Refund:
    owner = db.get(Account, row.owner_id)
    assert owner is not None
    cfg = policy(db, owner)
    if (
        not row.invoice
        or not cfg.refunds_enabled
        or row.room_id in cfg.non_refundable_room_ids
        or row.status not in cfg.refund_eligible_statuses
    ):
        fail("refund_ineligible", "An eligible paid invoice is required")
    if now() > datetime.fromisoformat(row.invoice["paid_at"]) + timedelta(days=cfg.refund_days):
        fail("refund_window", "The snapshotted request window has ended")
    previous = db.scalars(select(Refund).where(Refund.booking_id == row.id)).all()
    if any(r.status in ACTIVE_REFUNDS for r in previous):
        fail("refund_active", "This booking already has an active refund request")
    remaining = row.invoice["paid_minor"] * cfg.max_refund_percent // 100 - sum(
        r.approved_minor for r in previous if r.status == "COMPLETED"
    )
    if amount <= 0 or amount > remaining or not reason.strip():
        fail("refund_amount", "Enter a reason and an amount within the refundable remainder", 422)
    if (amount == remaining and not cfg.full_refunds) or (
        amount < remaining and not cfg.partial_refunds
    ):
        fail("refund_policy", "This refund type is not eligible")
    refund = Refund(
        id=identifier(),
        booking_id=row.id,
        owner_id=row.owner_id,
        status="REQUESTED",
        requested_minor=amount,
        approved_minor=0,
        reason=reason,
        policy=cfg.model_dump(),
        history=[{"status": "REQUESTED", "at": now().isoformat(), "reason": reason}],
    )
    db.add(refund)
    db.commit()
    return refund


def refund_action(
    db: Session,
    refund: Refund,
    row: Booking,
    actor: Account,
    action: str,
    amount: int,
    reason: str,
    *,
    confirmation_reader: RefundConfirmationReader | None = None,
) -> Refund:
    if action == "complete" and refund.status == "COMPLETED":
        return refund
    if refund.status not in ACTIVE_REFUNDS or not reason.strip():
        fail("refund_state", "Choose an active request and provide a reason")
    transitions = {
        "review": ("UNDER_REVIEW", {"REQUESTED"}),
        "information": ("ADDITIONAL_INFORMATION_REQUIRED", {"UNDER_REVIEW", "REQUESTED"}),
        "reject": ("REJECTED", {"REQUESTED", "UNDER_REVIEW", "ADDITIONAL_INFORMATION_REQUIRED"}),
        "process": ("PROCESSING", {"APPROVED", "PARTIALLY_APPROVED"}),
        "cancel": ("CANCELLED", ACTIVE_REFUNDS),
        "complete": ("COMPLETED", {"APPROVED", "PARTIALLY_APPROVED", "PROCESSING"}),
    }
    if action == "approve":
        if refund.status not in {"REQUESTED", "UNDER_REVIEW", "ADDITIONAL_INFORMATION_REQUIRED"}:
            fail("refund_state", "Request is already decided")
        committed = sum(
            r.approved_minor
            for r in db.scalars(
                select(Refund).where(
                    Refund.booking_id == row.id,
                    Refund.status.in_(
                        ["COMPLETED", "APPROVED", "PARTIALLY_APPROVED", "PROCESSING"]
                    ),
                    Refund.id != refund.id,
                )
            )
        )
        cfg = Policy.model_validate(refund.policy)
        cap = row.invoice["paid_minor"] * cfg.max_refund_percent // 100
        if amount < refund.requested_minor and not cfg.partial_refunds:
            fail("refund_policy", "Partial approval is not allowed by the request policy")
        if amount <= 0 or amount > min(refund.requested_minor, cap - committed):
            fail("refund_amount", "Approved amount exceeds eligible remaining payment", 422)
        refund.approved_minor = amount
        refund.status = "APPROVED" if amount == refund.requested_minor else "PARTIALLY_APPROVED"
    else:
        if action not in transitions or refund.status not in transitions[action][1]:
            fail("refund_state", "This action is not available")
        if action == "complete":
            if confirmation_reader is None:
                fail("refund_unconfigured", "Refund settlement verification is not configured", 503)
            if row.invoice.get("sample") is not False:
                fail("refund_ineligible", "Verified completion requires a non-sample paid invoice")
            assert confirmation_reader is not None
            try:
                receipt = confirmation_reader.confirmed(refund.id)
            except Exception:
                fail("refund_unavailable", "Refund settlement verification is unavailable", 503)
            if (
                receipt is None
                or not receipt.settlement_id.strip()
                or receipt.refund_id != refund.id
                or receipt.invoice_number != row.invoice.get("number")
                or receipt.amount_minor != refund.approved_minor
                or receipt.currency != "LKR"
                or refund.approved_minor <= 0
            ):
                fail("refund_unverified", "No matching confirmed settlement")
            assert receipt is not None
            receipt_key = (
                "refund-settlement:" + hashlib.sha256(receipt.settlement_id.encode()).hexdigest()
            )
            db.add(
                Event(
                    id=receipt_key,
                    account_id=row.owner_id,
                    booking_id=row.id,
                    kind="refund_settlement_confirmed",
                    data={"refund_id": refund.id},
                )
            )
            try:
                db.flush()
            except IntegrityError:
                db.rollback()
                fail("refund_settlement_used", "This settlement has already been recorded")
        refund.status = transitions[action][0]
    refund.history = refund.history + [
        {"status": refund.status, "at": now().isoformat(), "actor": actor.id, "reason": reason}
    ]
    if refund.status == "COMPLETED":
        event(
            db,
            "refund:" + refund.id,
            row.owner_id,
            "refund_completed",
            row.id,
            amount=-refund.approved_minor,
            data={"invoice_number": row.invoice["number"]},
        )
        db.flush()
        total = sum(
            r.approved_minor
            for r in db.scalars(
                select(Refund).where(Refund.booking_id == row.id, Refund.status == "COMPLETED")
            )
        )
        original = db.get(Event, "points:" + row.id)
        awarded = original.points if original else 0
        reversed_points = -sum(
            e.points
            for e in db.scalars(
                select(Event).where(Event.booking_id == row.id, Event.kind == "points_reversed")
            )
        )
        target = awarded * total // row.invoice["paid_minor"]
        event(
            db,
            "reverse:" + refund.id,
            row.owner_id,
            "points_reversed",
            row.id,
            points=-(target - reversed_points),
        )
        referral = db.get(Event, "referral:" + row.owner_id)
        if referral and referral.booking_id == row.id:
            event(
                db,
                "referral-review:" + refund.id,
                referral.account_id,
                "referral_review_required",
                row.id,
                data={"refund_id": refund.id, "automatic_clawback": False},
            )
        event(
            db,
            "refund-notification:" + refund.id,
            row.owner_id,
            "notification",
            row.id,
            data={"message": "Verified refund recorded"},
        )
    db.commit()
    return refund
