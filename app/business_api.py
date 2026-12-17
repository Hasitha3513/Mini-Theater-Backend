"""HTTP contracts for isolated live cinema modules; all money operations are simulations."""

from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Query, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import business as b
from app.config import Settings
from app.documents import Upload
from app.errors import ServiceError
from app.identity import Identity
from app.models import Account, LoginSession, identifier, now
from app.onboarding import administrator
from app.refund_confirmation import RefundConfirmationReader


class IdentityInput(b.Strict):
    front_id: str
    back_id: str
    extracted_first_name: str = Field(min_length=1, max_length=80)
    extracted_last_name: str = Field(min_length=1, max_length=80)
    extracted_birth_date: date
    extracted_synthetic_nic: str = Field(pattern=r"^DEMO-[A-Za-z0-9-]{4,32}$")
    simulated: Literal[True]


class Reason(b.Strict):
    reason: str = Field(min_length=1, max_length=1000)


class IdentityReview(Reason):
    status: Literal[
        "ADMIN REVIEW IN PROGRESS",
        "ADMIN VERIFIED — FULLY APPROVED",
        "REJECTED",
        "REVOKED",
        "ADDITIONAL INFORMATION REQUIRED",
        "RESUBMISSION REQUIRED",
    ]


class Slip(b.Strict):
    upload_id: str


class Review(Reason):
    approve: bool


class RefundInput(Reason):
    amount_minor: int = Field(gt=0, le=1000000000, strict=True)


class RefundAction(Reason):
    action: Literal["review", "information", "approve", "reject", "process", "complete", "cancel"]
    amount_minor: int = Field(default=0, ge=0, le=1000000000, strict=True)


class StaffQuote(b.Strict):
    selection: b.BookingInput
    customer_id: str | None = Field(default=None, min_length=1, max_length=36)


class BookingAction(Reason):
    action: Literal["cancel", "complete"]


def install_business(
    app: FastAPI,
    config: Settings,
    database: Callable[..., Iterator[Session]],
    current: Callable[..., object],
    csrf: Callable[..., None],
    refund_confirmation: RefundConfirmationReader | None = None,
) -> None:
    Db = Annotated[Session, Depends(database)]
    Current = Annotated[tuple[Account, LoginSession, Identity], Depends(current)]

    @app.middleware("http")
    async def no_store(request: Any, call_next: Any) -> Any:
        response = await call_next(request)
        if request.url.path.startswith("/api/business/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def admin(db: Session, principal: tuple[Account, LoginSession, Identity]) -> Account:
        return administrator(db, principal[0].id, principal[2], config)

    def reviewer(principal: tuple[Account, LoginSession, Identity]) -> Account:
        if not set(principal[0].roles) & {"super_admin", "payment_reviewer"}:
            b.fail("permission_denied", "Administrative review access required", 403)
        return principal[0]

    def profile_view(row: b.Profile) -> dict[str, Any]:
        state = row.identity_status
        if row.identity_expires_at and b.aware(row.identity_expires_at) <= now():
            state = "EXPIRED"
        return {
            "account_id": row.account_id,
            "profile": row.data,
            "identity_status": state,
            "identity_snapshot": row.identity_snapshot,
            "identity_expires_at": b.aware(row.identity_expires_at)
            if row.identity_expires_at
            else None,
            "booking_eligible": b.eligible(row),
            "identity_validation": "simulated",
        }

    def public_quote(quote: dict[str, Any]) -> dict[str, Any]:
        snapshot = quote.get("room_snapshot", {})
        return {**quote, "room_snapshot": {k: v for k, v in snapshot.items() if k != "discounts"}}

    def booking_view(row: b.Booking) -> dict[str, Any]:
        state = row.status
        if state == "HELD" and b.aware(row.expires_at) <= now():
            state = "EXPIRED"
        return {
            "id": row.id,
            "reference": "TN-" + row.id,
            "room_id": row.room_id,
            "owner_id": row.owner_id,
            "status": state,
            "start_at": b.aware(row.start_at),
            "end_at": b.aware(row.end_at),
            "expires_at": b.aware(row.expires_at),
            "server_now": now(),
            "quote": public_quote(row.quote),
            "payment": row.payment,
            "invoice": (
                {**row.invoice, "quote": public_quote(row.invoice["quote"])} if row.invoice else {}
            ),
        }

    def refund_view(row: b.Refund) -> dict[str, Any]:
        return {
            "id": row.id,
            "booking_id": row.booking_id,
            "status": row.status,
            "requested_minor": row.requested_minor,
            "approved_minor": row.approved_minor,
            "completion_available": refund_confirmation is not None,
            "reason": row.reason,
            "history": row.history,
            "policy": row.policy,
        }

    @app.get("/api/business/v1/profile")
    def get_profile(db: Db, principal: Current) -> dict[str, Any]:
        row = b.profile(db, principal[0])
        db.commit()
        return profile_view(row)

    @app.post("/api/business/v1/profile", dependencies=[Depends(csrf)])
    def save_profile(body: b.ProfileInput, db: Db, principal: Current) -> dict[str, Any]:
        actor = principal[0]
        db.refresh(actor, with_for_update=True)
        row = b.profile(db, actor)
        data = body.model_dump(mode="json")
        if body.birth_date > now().date():
            b.fail("birth_date", "Birth date cannot be in the future", 422)
        if row.data != data:
            row.data = data
            row.identity_status = "NOT VERIFIED"
            row.identity_snapshot = {"passed": False, "reason": "Identity profile changed"}
            row.identity_expires_at = None
            b.event(db, identifier(), actor.id, "identity_profile_changed")
        db.commit()
        return profile_view(row)

    @app.post("/api/business/v1/identity/submit", dependencies=[Depends(csrf)])
    def submit_identity(body: IdentityInput, db: Db, principal: Current) -> dict[str, Any]:
        actor = principal[0]
        db.refresh(actor, with_for_update=True)
        row = b.profile(db, actor)
        cfg = b.policy(db, actor)
        if not row.data:
            b.fail("profile_incomplete", "Complete the synthetic personal profile", 422)
        if body.front_id == body.back_id:
            b.fail("documents_required", "Select distinct front and back documents", 422)
        for key, purpose in [(body.front_id, "identity_front"), (body.back_id, "identity_back")]:
            document = db.get(Upload, key)
            if (
                not document
                or document.owner_id != actor.id
                or document.status != "READY"
                or document.purpose != purpose
            ):
                b.fail(
                    "documents_required", "Owned, cleared front and back documents required", 422
                )
        dob = date.fromisoformat(row.data["birth_date"])
        today = now().date()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        checks = {
            "minimum_age": age >= cfg.minimum_age,
            "name_match": body.extracted_first_name.strip().casefold()
            == row.data["first_name"].strip().casefold()
            and body.extracted_last_name.strip().casefold()
            == row.data["last_name"].strip().casefold(),
            "birth_date_match": body.extracted_birth_date == dob,
            "nic_match": body.extracted_synthetic_nic == row.data["synthetic_nic"],
        }
        passed = all(checks.values())
        submission = {
            "at": now().isoformat(),
            "documents": [body.front_id, body.back_id],
            "checks": checks,
            "passed": passed,
            "policy": cfg.model_dump(),
            "simulated_extraction": body.model_dump(mode="json"),
        }
        row.identity_snapshot = {
            "passed": passed,
            "checks": checks,
            "submissions": row.identity_snapshot.get("submissions", []) + [submission],
        }
        row.identity_status = b.STATES[6] if passed else b.STATES[5]
        row.identity_expires_at = (
            now() + timedelta(days=cfg.identity_valid_days) if passed else None
        )
        b.event(db, identifier(), actor.id, "identity_submitted", data={"passed": passed})
        db.commit()
        return profile_view(row)

    @app.get("/api/business/v1/admin/identity")
    def identity_queue(
        db: Db,
        principal: Current,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        admin(db, principal)
        rows = db.scalars(
            select(b.Profile)
            .join(Account)
            .where(Account.project_id == config.project_id, Account.tenant_id == config.tenant_id)
            .order_by(b.Profile.account_id)
            .limit(limit)
            .offset(offset)
        )
        return [profile_view(row) for row in rows]

    @app.post("/api/business/v1/admin/identity/{account_id}", dependencies=[Depends(csrf)])
    def review_identity(
        account_id: str, body: IdentityReview, db: Db, principal: Current
    ) -> dict[str, Any]:
        admin(db, principal)
        target = db.scalar(
            select(Account)
            .where(
                Account.id == account_id,
                Account.project_id == config.project_id,
                Account.tenant_id == config.tenant_id,
            )
            .with_for_update()
        )
        if target is None:
            b.fail("account_missing", "Account not found", 404)
        assert target is not None
        row = b.profile(db, target)
        if not body.reason.strip():
            b.fail("reason_required", "Review reason required", 422)
        if body.status in {b.STATES[7], b.STATES[10]} and not b.eligible(row):
            b.fail("system_validation_required", "Current successful system validation required")
        row.identity_status = body.status
        row.identity_snapshot = {
            **row.identity_snapshot,
            "review_reason": body.reason,
            "reviewer_id": principal[0].id,
        }
        b.event(
            db,
            identifier(),
            target.id,
            "identity_review",
            data={"status": body.status, "reason": body.reason, "reviewer_id": principal[0].id},
        )
        db.commit()
        return profile_view(row)

    @app.get("/api/business/v1/rooms")
    def rooms(db: Db) -> list[dict[str, Any]]:
        return [
            {
                "id": r.id,
                **{
                    k: v
                    for k, v in r.data.items()
                    if k not in {"discounts", "rate_bands", "conditional_fees"}
                },
                "optional_fees": [
                    {"id": fee["id"], "name": fee["name"]}
                    for fee in r.data.get("conditional_fees", [])
                    if fee["active"] and not fee["mandatory"]
                ],
            }
            for r in db.scalars(
                select(b.Room).where(
                    b.Room.project_id == config.project_id, b.Room.tenant_id == config.tenant_id
                )
            )
            if r.data["active"]
        ]

    @app.post("/api/business/v1/admin/rooms", dependencies=[Depends(csrf)], status_code=201)
    def create_room(body: b.RoomInput, db: Db, principal: Current) -> dict[str, Any]:
        admin(db, principal)
        if body.category_id is not None:
            b.fail(
                "category_assignment_required", "Assign the category after creating the room", 422
            )
        row = b.Room(
            project_id=config.project_id,
            tenant_id=config.tenant_id,
            data=body.model_dump(mode="json"),
        )
        db.add(row)
        db.flush()
        b.event(db, identifier(), principal[0].id, "room_created", data={"room_id": row.id})
        db.commit()
        return {"id": row.id, **row.data}

    @app.post("/api/business/v1/admin/rooms/{room_id}", dependencies=[Depends(csrf)])
    def update_room(room_id: str, body: b.RoomInput, db: Db, principal: Current) -> dict[str, Any]:
        admin(db, principal)
        row = b.room_for(db, room_id, principal[0])
        # Existing reservations retain buffered intervals/quotes. New config is prospective.
        current_category = row.data.get("category_id")
        if "category_id" in body.model_fields_set and body.category_id != current_category:
            b.fail("category_assignment_required", "Use the category assignment workflow", 422)
        updated = body.model_dump(mode="json")
        for key in ("rate_bands", "conditional_fees", "holiday_dates", "duration_template_id"):
            if key not in body.model_fields_set and key in row.data:
                updated[key] = row.data[key]
        row.data = {**updated, "category_id": current_category}
        b.event(db, identifier(), principal[0].id, "room_updated", data={"room_id": row.id})
        db.commit()
        return {"id": row.id, **row.data}

    @app.get("/api/business/v1/payment-instructions")
    def payment_instructions(principal: Current) -> dict[str, Any]:
        return {
            "bank_label": "DEMO Fictional Bank",
            "instructions": "Fictional instructions only. Never transfer actual funds.",
            "account_reference": "DEMO-NOT-A-BANK-ACCOUNT",
            "currency": "LKR",
            "simulated_only": True,
        }

    @app.get("/api/business/v1/configuration")
    def configuration(db: Db, principal: Current) -> dict[str, Any]:
        return {
            "policy": b.policy(db, principal[0]).model_dump(),
            "provisional_demo_rules": True,
            "identity_statuses": b.STATES,
        }

    @app.post("/api/business/v1/admin/configuration", dependencies=[Depends(csrf)])
    def configure(body: b.Policy, db: Db, principal: Current) -> dict[str, Any]:
        admin(db, principal)
        key = config.project_id + ":" + config.tenant_id
        row = db.get(b.BusinessConfig, key)
        if row:
            row.data = body.model_dump()
        else:
            db.add(b.BusinessConfig(scope=key, data=body.model_dump()))
        b.event(db, identifier(), principal[0].id, "policy_changed")
        db.commit()
        return body.model_dump()

    def slot_available(db: Session, room: b.Room, body: b.BookingInput) -> bool:
        buffer = timedelta(minutes=room.data["buffer_minutes"])
        end = body.start_at + timedelta(minutes=body.duration_minutes)
        return (
            db.scalar(
                select(b.Booking).where(
                    b.Booking.room_id == room.id,
                    b.Booking.blocked_start < end + buffer,
                    b.Booking.blocked_end > body.start_at - buffer,
                    (
                        (b.Booking.status.in_(["PENDING_REVIEW", "PAYMENT_REJECTED", "CONFIRMED"]))
                        | ((b.Booking.status == "HELD") & (b.Booking.expires_at > now()))
                    ),
                )
            )
            is None
        )

    @app.post("/api/business/v1/availability", dependencies=[Depends(csrf)])
    def availability(body: b.BookingInput, db: Db, principal: Current) -> dict[str, Any]:
        room = b.room_for(db, body.room_id, principal[0], lock=False)
        accepted = b.quote(db, room, body, principal[0])
        return {
            "available": slot_available(db, room, body),
            "quote": public_quote(accepted),
            "server_now": now(),
        }

    @app.post("/api/business/v1/admin/quote-preview", dependencies=[Depends(csrf)])
    def staff_quote_preview(body: StaffQuote, db: Db, principal: Current) -> dict[str, Any]:
        admin(db, principal)
        actor = principal[0]
        room = b.room_for(db, body.selection.room_id, actor, lock=False)
        if body.customer_id:
            customer = db.scalar(
                select(Account).where(
                    Account.id == body.customer_id,
                    Account.project_id == actor.project_id,
                    Account.tenant_id == actor.tenant_id,
                    Account.active.is_(True),
                )
            )
            if customer is None or "customer" not in customer.roles:
                b.fail("customer_missing", "Eligible customer account not found", 404)
            assert customer is not None
            actor = customer
        result = public_quote(b.quote(db, room, body.selection, actor))
        result.pop("fingerprint", None)
        return {
            "available": slot_available(db, room, body.selection),
            "quote": result,
            "server_now": now(),
        }

    @app.post("/api/business/v1/availability/offer-slots", dependencies=[Depends(csrf)])
    def offer_slots(body: b.BookingInput, db: Db, principal: Current) -> list[dict[str, Any]]:
        actor = principal[0]
        room = b.room_for(db, body.room_id, actor, lock=False)
        zone = ZoneInfo("Asia/Colombo")
        start = body.start_at.astimezone(zone)
        step = int(room.data.get("step_minutes", 30))
        slots = []
        for index in range(8):
            candidate = start + timedelta(minutes=index * step)
            if candidate.date() != start.date():
                break
            selection = body.model_copy(update={"start_at": candidate})
            try:
                result = b.quote(db, room, selection, actor)
            except ServiceError as error:
                if error.code not in {
                    "outside_hours",
                    "room_closed",
                    "room_unavailable",
                    "discount_invalid",
                }:
                    raise
                continue
            offer = result.get("applied_offer")
            if offer and slot_available(db, room, selection):
                slots.append({"start_at": candidate, "offer": offer})
        return slots

    @app.post("/api/business/v1/bookings", dependencies=[Depends(csrf)], status_code=201)
    def create_booking(body: b.BookingInput, db: Db, principal: Current) -> dict[str, Any]:
        return booking_view(b.reserve(db, principal[0], body))

    @app.get("/api/business/v1/bookings")
    def my_bookings(
        db: Db,
        principal: Current,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        return [
            booking_view(r)
            for r in db.scalars(
                select(b.Booking)
                .where(b.Booking.owner_id == principal[0].id)
                .order_by(b.Booking.created_at.desc(), b.Booking.id)
                .offset(offset)
                .limit(limit)
            )
        ]

    @app.get("/api/business/v1/admin/bookings")
    def all_bookings(
        db: Db,
        principal: Current,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        reviewer(principal)
        return [
            booking_view(r)
            for r in db.scalars(
                select(b.Booking)
                .join(b.Room)
                .where(b.Room.project_id == config.project_id, b.Room.tenant_id == config.tenant_id)
                .order_by(b.Booking.created_at.desc(), b.Booking.id)
                .offset(offset)
                .limit(limit)
            )
        ]

    @app.post("/api/business/v1/bookings/{booking_id}/payment", dependencies=[Depends(csrf)])
    def submit_payment(booking_id: str, body: Slip, db: Db, principal: Current) -> dict[str, Any]:
        row = b.booking_for(db, booking_id, principal[0])
        return booking_view(b.payment_submit(db, row, principal[0], body.upload_id))

    @app.post("/api/business/v1/admin/bookings/{booking_id}/payment", dependencies=[Depends(csrf)])
    def review_payment(booking_id: str, body: Review, db: Db, principal: Current) -> dict[str, Any]:
        actor = reviewer(principal)
        row = b.booking_for(db, booking_id, actor, staff=True)
        return booking_view(b.payment_review(db, row, actor, body.approve, body.reason))

    @app.post("/api/business/v1/bookings/{booking_id}/actions", dependencies=[Depends(csrf)])
    def booking_action(
        booking_id: str, body: BookingAction, db: Db, principal: Current
    ) -> dict[str, Any]:
        actor = principal[0]
        is_staff = bool(set(actor.roles) & {"super_admin", "payment_reviewer"})
        row = b.booking_for(db, booking_id, actor, staff=is_staff)
        if body.action == "complete":
            reviewer(principal)
            if row.status != "CONFIRMED" or b.aware(row.end_at) > now():
                b.fail("booking_state", "Only confirmed ended sessions can be completed")
            row.status = "COMPLETED"
        else:
            if row.status in {"PENDING_REVIEW", "PAYMENT_REJECTED"} and not is_staff:
                b.fail("review_lock", "Staff must close a submitted payment review")
            if row.status not in {"HELD", "PENDING_REVIEW", "PAYMENT_REJECTED", "CONFIRMED"}:
                b.fail("booking_state", "This booking cannot be cancelled")
            row.status = "CANCELLED"
        b.event(
            db,
            identifier(),
            row.owner_id,
            "booking_" + body.action,
            row.id,
            data={"actor": actor.id, "reason": body.reason},
        )
        db.commit()
        return booking_view(row)

    @app.get("/api/business/v1/bookings/{booking_id}/invoice")
    def invoice(booking_id: str, db: Db, principal: Current) -> Response:
        row = b.booking_for(
            db,
            booking_id,
            principal[0],
            staff=bool(set(principal[0].roles) & {"super_admin", "payment_reviewer"}),
        )
        if not row.invoice:
            b.fail("invoice_unavailable", "Invoice is available after approval", 404)
        # Minimal valid PDF generated from immutable invoice snapshots; no template execution.
        text = f"SAMPLE INVOICE {row.invoice['number']} LKR {row.invoice['paid_minor'] / 100:.2f}"
        stream = f"BT /F1 12 Tf 40 760 Td ({text}) Tj ET".encode("ascii")
        objects = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            (
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
            ),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        ]
        pdf = b"%PDF-1.4\n"
        offsets = [0]
        for index, obj in enumerate(objects, 1):
            offsets.append(len(pdf))
            pdf += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
        xref = len(pdf)
        pdf += b"xref\n0 6\n0000000000 65535 f \n"
        for offset in offsets[1:]:
            pdf += f"{offset:010d} 00000 n \n".encode()
        pdf += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
        return Response(
            pdf,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{row.invoice["number"]}.pdf"'},
        )

    @app.post("/api/business/v1/bookings/{booking_id}/refunds", dependencies=[Depends(csrf)])
    def request_refund(
        booking_id: str, body: RefundInput, db: Db, principal: Current
    ) -> dict[str, Any]:
        row = b.booking_for(db, booking_id, principal[0])
        return refund_view(b.refund_request(db, row, body.amount_minor, body.reason))

    @app.get("/api/business/v1/refunds")
    def refunds(
        db: Db,
        principal: Current,
        admin_view: bool = False,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
        status: str = Query("", max_length=40),
        booking_reference: str = Query("", max_length=39),
    ) -> list[dict[str, Any]]:
        query = (
            select(b.Refund)
            .join(b.Booking)
            .join(b.Room)
            .where(b.Room.project_id == config.project_id, b.Room.tenant_id == config.tenant_id)
        )
        if admin_view:
            reviewer(principal)
        else:
            query = query.where(b.Refund.owner_id == principal[0].id)
        if status:
            if status not in b.ACTIVE_REFUNDS | {"REJECTED", "COMPLETED", "CANCELLED"}:
                b.fail("invalid_request", "Choose a known refund status", 422)
            query = query.where(b.Refund.status == status)
        if booking_reference.strip():
            reference = booking_reference.strip()
            booking_id = reference[3:] if reference.upper().startswith("TN-") else reference
            query = query.where(b.Refund.booking_id == booking_id)
        return [
            refund_view(r)
            for r in db.scalars(
                query.order_by(b.Refund.created_at.desc(), b.Refund.id).offset(offset).limit(limit)
            )
        ]

    @app.post("/api/business/v1/refunds/{refund_id}/actions", dependencies=[Depends(csrf)])
    def change_refund(
        refund_id: str, body: RefundAction, db: Db, principal: Current
    ) -> dict[str, Any]:
        record = db.get(b.Refund, refund_id)
        if record is None:
            b.fail("refund_missing", "Refund request not found", 404)
        assert record is not None
        staff = bool(set(principal[0].roles) & {"super_admin", "payment_reviewer"})
        row = b.booking_for(db, record.booking_id, principal[0], staff=staff)
        db.refresh(record, with_for_update=True)
        if not staff and (body.action != "cancel" or record.status == "PROCESSING"):
            b.fail("permission_denied", "Administrative refund action required", 403)
        return refund_view(
            b.refund_action(
                db,
                record,
                row,
                principal[0],
                body.action,
                body.amount_minor,
                body.reason,
                confirmation_reader=refund_confirmation,
            )
        )

    @app.get("/api/business/v1/events")
    def events(
        db: Db,
        principal: Current,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        rows = db.scalars(
            select(b.Event)
            .where(b.Event.account_id == principal[0].id)
            .order_by(b.Event.created_at.desc(), b.Event.id)
        ).all()
        return {
            "points_balance": sum(e.points for e in rows),
            "points_obligation": max(0, -sum(e.points for e in rows)),
            "events": [
                {
                    "id": e.id,
                    "kind": e.kind,
                    "booking_id": e.booking_id,
                    "amount_minor": e.amount_minor,
                    "points": e.points,
                    "data": e.data,
                    "created_at": b.aware(e.created_at),
                }
                for e in rows[offset : offset + limit]
            ],
        }

    @app.get("/api/business/v1/admin/dashboard")
    def dashboard(db: Db, principal: Current) -> dict[str, Any]:
        reviewer(principal)
        bookings = db.scalars(
            select(b.Booking)
            .join(b.Room)
            .where(b.Room.project_id == config.project_id, b.Room.tenant_id == config.tenant_id)
        ).all()
        rows = db.scalars(
            select(b.Event)
            .join(Account)
            .where(Account.project_id == config.project_id, Account.tenant_id == config.tenant_id)
        ).all()
        return {
            "bookings": len(bookings),
            "pending_review": sum(r.status == "PENDING_REVIEW" for r in bookings),
            "income_minor": sum(e.amount_minor for e in rows if e.kind == "income"),
            "refund_minor": -sum(e.amount_minor for e in rows if e.kind == "refund_completed"),
            "net_minor": sum(e.amount_minor for e in rows),
            "currency": "LKR",
            "simulated_financial_processing": True,
        }
