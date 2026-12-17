from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select

from app import business as b
from app.documents import Upload
from app.models import Account, now
from app.refund_confirmation import RefundConfirmation
from tests.conftest import login
from tests.test_auth import headers

pytest_plugins = ["tests.test_documents"]


def post(c, path, body):
    if path == "/bookings" and "quote_fingerprint" not in body:
        quoted = c.post("/api/business/v1/availability", json=body, headers=headers(c))
        if quoted.status_code == 200:
            body = {**body, "quote_fingerprint": quoted.json()["quote"]["fingerprint"]}
    return c.post("/api/business/v1" + path, json=body, headers=headers(c))


def staff(c, provider, factory):
    provider.identity = replace(
        provider.identity, second_factor=True, auth_time=int(now().timestamp())
    )
    with factory() as db:
        actor = db.scalar(select(Account).where(Account.provider_uid == provider.identity.uid))
        actor.roles = ["customer", "super_admin"]
        db.commit()


def setup(documents):
    c, factory, provider, storage, scan = documents
    login(c)
    staff(c, provider, factory)
    room = post(
        c,
        "/admin/rooms",
        {
            "name": "Synthetic cinema",
            "description": "Test only",
            "capacity": 8,
            "hourly_minor": 300000,
            "opening": [{"weekday": i, "start_minute": 0, "end_minute": 1440} for i in range(7)],
            "extras": [{"id": "snack", "name": "Synthetic snack", "amount_minor": 50000}],
            "buffer_minutes": 15,
        },
    ).json()
    profile = {
        "first_name": "Sample",
        "last_name": "Person",
        "birth_date": "1990-01-01",
        "synthetic_nic": "DEMO-TEST123",
        "synthetic_data": True,
    }
    assert post(c, "/profile", profile).status_code == 200
    with factory() as db:
        actor = db.scalar(select(Account))
        for side in ["front", "back"]:
            db.add(
                Upload(
                    id=side,
                    owner_id=actor.id,
                    purpose="identity_" + side,
                    bucket="synthetic-private",
                    object_key="quarantine/" + side,
                    content_type="application/pdf",
                    size=100,
                    status="READY",
                    generation=7,
                    crc32c="test",
                    expires_at=now() + timedelta(minutes=10),
                )
            )
        db.commit()
    return c, factory, provider, room, profile


def verify(c, **change):
    return post(
        c,
        "/identity/submit",
        {
            "front_id": "front",
            "back_id": "back",
            "extracted_first_name": "Sample",
            "extracted_last_name": "Person",
            "extracted_birth_date": "1990-01-01",
            "extracted_synthetic_nic": "DEMO-TEST123",
            "simulated": True,
            **change,
        },
    )


def request(room, **change):
    start = (datetime.now(UTC) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    # 10UTC aligns with the venue's30minute slots.
    return {
        "room_id": room["id"],
        "start_at": start.isoformat(),
        "duration_minutes": 60,
        "guests": 2,
        "services": ["snack"],
        "idempotency_key": uuid4().hex,
        **change,
    }


def approve_fixture(c, factory, room):
    verify(c)
    booking = post(c, "/bookings", request(room)).json()
    with factory() as db:
        actor = db.scalar(select(Account))
        db.add(
            Upload(
                id="slip",
                owner_id=actor.id,
                purpose="payment_slip",
                bucket="synthetic-private",
                object_key="quarantine/slip",
                content_type="application/pdf",
                size=100,
                status="READY",
                generation=7,
                crc32c="test",
                expires_at=now() + timedelta(minutes=10),
            )
        )
        db.commit()
    assert post(c, f"/bookings/{booking['id']}/payment", {"upload_id": "slip"}).status_code == 200
    return booking


def test_identity_gates_profiles_and_reviews(documents):
    c, factory, provider, room, profile = setup(documents)
    assert post(c, "/bookings", request(room)).status_code == 403
    assert verify(c, extracted_first_name="Mismatch").json()["identity_status"] == b.STATES[5]
    assert post(c, "/bookings", request(room)).status_code == 403
    assert verify(c).json()["booking_eligible"] is True
    principal = c.get("/api/auth/v1/me").json()
    assert post(
        c, "/admin/identity/" + principal["id"], {"status": b.STATES[7], "reason": "Review started"}
    ).json()["booking_eligible"]
    assert post(
        c,
        "/admin/identity/" + principal["id"],
        {"status": b.STATES[10], "reason": "Sample approved"},
    ).json()["booking_eligible"]
    booking = post(c, "/bookings", request(room))
    assert booking.status_code == 201
    assert (
        post(
            c,
            "/admin/identity/" + principal["id"],
            {"status": "REVOKED", "reason": "Sample revoke"},
        ).status_code
        == 200
    )
    assert post(c, "/bookings", request(room)).status_code == 403
    assert c.get("/api/business/v1/bookings").json()[0]["id"] == booking.json()["id"]
    assert (
        post(c, "/profile", {**profile, "last_name": "Changed"}).json()["identity_status"]
        == "NOT VERIFIED"
    )


def test_reservation_pricing_idempotency_conflict_expiry_and_buffer(documents):
    c, factory, _, room, _ = setup(documents)
    verify(c)
    body = request(room)
    result = post(c, "/bookings", body)
    assert result.status_code == 201, result.text
    row = result.json()
    assert row["quote"]["total_minor"] == 350000
    assert post(c, "/bookings", body).json()["id"] == row["id"]
    assert post(c, "/bookings", {**body, "guests": 3}).status_code == 409
    assert post(c, "/bookings", request(room)).json()["code"] == "reservation_conflict"
    start = datetime.fromisoformat(body["start_at"]) + timedelta(minutes=60)
    assert post(c, "/bookings", request(room, start_at=start.isoformat())).status_code == 409
    with factory() as db:
        db.get(b.Booking, row["id"]).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert c.get("/api/business/v1/bookings").json()[0]["status"] == "EXPIRED"
    assert post(c, "/bookings", request(room)).status_code == 201


def test_payment_reject_resubmit_approve_invoice_and_synchronization(documents):
    c, factory, _, room, _ = setup(documents)
    booking = approve_fixture(c, factory, room)
    key = booking["id"]
    review_url = f"/admin/bookings/{key}/payment"
    assert (
        post(c, review_url, {"approve": False, "reason": "Not readable"}).json()["status"]
        == "PAYMENT_REJECTED"
    )
    assert post(c, f"/bookings/{key}/payment", {"upload_id": "slip"}).status_code == 409
    with factory() as db:
        old = db.get(Upload, "slip")
        db.add(
            Upload(
                id="slip2",
                owner_id=old.owner_id,
                purpose=old.purpose,
                bucket=old.bucket,
                object_key="quarantine/slip2",
                content_type=old.content_type,
                size=100,
                status="READY",
                generation=7,
                crc32c="test",
                expires_at=old.expires_at,
            )
        )
        db.commit()
    assert (
        post(c, f"/bookings/{key}/payment", {"upload_id": "slip2"}).json()["status"]
        == "PENDING_REVIEW"
    )
    approved = post(c, review_url, {"approve": True, "reason": "Synthetic approved"}).json()
    assert approved["status"] == "CONFIRMED"
    assert (
        post(c, review_url, {"approve": True, "reason": "Retry"}).json()["invoice"]
        == approved["invoice"]
    )
    pdf = c.get(f"/api/business/v1/bookings/{key}/invoice")
    assert pdf.content.startswith(b"%PDF-1.4") and b"startxref" in pdf.content
    events = c.get("/api/business/v1/events").json()
    assert events["points_balance"] == 35
    totals = c.get("/api/business/v1/admin/dashboard").json()
    assert totals["income_minor"] == 350000
    assert totals["pending_review"] == 0
    assert sum(e["kind"] == "income" for e in events["events"]) == 1


def confirmed_refund(c, factory, refund_id, settlement_id):
    with factory.begin() as db:
        refund = db.get(b.Refund, refund_id)
        booking = db.get(b.Booking, refund.booking_id)
        booking.invoice = {**booking.invoice, "sample": False}
        c.app.state.confirmations.receipts[refund_id] = RefundConfirmation(
            settlement_id, refund_id, booking.invoice["number"], refund.approved_minor, "LKR"
        )
        return dict(booking.invoice)


def test_refund_reservation_completion_partial_cumulative_reversal(documents):
    c, factory, _, room, _ = setup(documents)
    booking = approve_fixture(c, factory, room)
    key = booking["id"]
    original = post(
        c, f"/admin/bookings/{key}/payment", {"approve": True, "reason": "Approved"}
    ).json()["invoice"]

    def refund(amount):
        result = post(
            c, f"/bookings/{key}/refunds", {"amount_minor": amount, "reason": "Synthetic request"}
        )
        assert result.status_code == 200, result.text
        return result.json()["id"]

    def action(key, action, amount=0):
        return post(
            c,
            f"/refunds/{key}/actions",
            {"action": action, "amount_minor": amount, "reason": "Test review"},
        )

    cancelled = refund(100000)
    assert action(cancelled, "approve", 100000).json()["status"] == "APPROVED"
    assert action(cancelled, "cancel").json()["status"] == "CANCELLED"
    assert c.get("/api/business/v1/admin/dashboard").json()["refund_minor"] == 0
    first = refund(100000)
    assert (
        post(c, f"/bookings/{key}/refunds", {"amount_minor": 1, "reason": "Duplicate"}).status_code
        == 409
    )
    refunds_path = "/api/business/v1/refunds"
    params = {"admin_view": True, "status": "REQUESTED", "booking_reference": "TN-" + key}
    assert [item["id"] for item in c.get(refunds_path, params=params).json()] == [first]
    assert c.get(refunds_path, params={**params, "offset": 1}).json() == []
    assert c.get(refunds_path, params={**params, "status": "COMPLETED"}).json() == []
    assert c.get(refunds_path, params={**params, "booking_reference": "missing"}).json() == []
    assert c.get(refunds_path, params={**params, "status": "UNKNOWN"}).status_code == 422
    assert action(first, "approve", 100000).json()["status"] == "APPROVED"
    assert c.get("/api/business/v1/admin/dashboard").json()["refund_minor"] == 0
    assert action(first, "complete").json()["code"] == "refund_ineligible"
    settled = confirmed_refund(c, factory, first, "provider-confirmation-a")
    receipt = c.app.state.confirmations.receipts.pop(first)
    assert action(first, "complete").json()["code"] == "refund_unverified"
    c.app.state.confirmations.receipts[first] = replace(receipt, amount_minor=1)
    assert action(first, "complete").json()["code"] == "refund_unverified"
    c.app.state.confirmations.receipts[first] = receipt
    assert c.get("/api/business/v1/admin/dashboard").json()["refund_minor"] == 0
    assert action(first, "complete").json()["status"] == "COMPLETED"
    assert action(first, "complete").status_code == 200
    assert c.get("/api/business/v1/events").json()["points_balance"] == 25
    second = refund(250000)
    assert action(second, "approve", 250000).status_code == 200
    confirmed_refund(c, factory, second, "provider-confirmation-a")
    assert action(second, "complete").json()["code"] == "refund_settlement_used"
    confirmed_refund(c, factory, second, "provider-confirmation-b")
    assert action(second, "complete").status_code == 200
    assert c.get("/api/business/v1/events").json()["points_balance"] == 0
    assert c.get("/api/business/v1/admin/dashboard").json()["net_minor"] == 0
    assert (
        post(
            c, f"/bookings/{key}/refunds", {"amount_minor": 1, "reason": "Over refund"}
        ).status_code
        == 422
    )
    assert c.get("/api/business/v1/bookings").json()[0]["invoice"] == {
        **original,
        "sample": settled["sample"],
    }


def test_pending_review_lock_and_cancellation_preserve_financial_records(documents):
    c, factory, _, room, _ = setup(documents)
    booking = approve_fixture(c, factory, room)
    key = booking["id"]
    with factory() as db:
        db.get(b.Booking, key).expires_at = now() - timedelta(hours=1)
        db.commit()
    assert post(c, "/bookings", request(room)).status_code == 409
    assert (
        post(
            c, f"/admin/bookings/{key}/payment", {"approve": True, "reason": "Approved"}
        ).status_code
        == 200
    )
    assert (
        post(
            c, f"/bookings/{key}/actions", {"action": "complete", "reason": "Too early"}
        ).status_code
        == 409
    )
    assert (
        post(
            c, f"/bookings/{key}/actions", {"action": "cancel", "reason": "Test cancel"}
        ).status_code
        == 200
    )
    assert c.get("/api/business/v1/admin/dashboard").json()["income_minor"] == 350000
    assert c.get("/api/business/v1/admin/dashboard").json()["refund_minor"] == 0


def test_rewards_balance_duplicate_redemption_and_refund_obligation(documents):
    c, factory, _, room, _ = setup(documents)
    booking = approve_fixture(c, factory, room)
    post(c, f"/admin/bookings/{booking['id']}/payment", {"approve": True, "reason": "Approved"})
    reward_body = {
        "name": "Synthetic reward",
        "description": "Simulated fulfilment",
        "points": 20,
        "quantity": 10,
        "valid_from": (now() - timedelta(days=1)).isoformat(),
        "valid_until": (now() + timedelta(days=10)).isoformat(),
    }
    reward = post(c, "/admin/rewards", reward_body)
    assert reward.status_code == 201, reward.text
    key = reward.json()["id"]
    body = {"idempotency_key": uuid4().hex}
    assert post(c, f"/rewards/{key}/redeem", body).status_code == 200
    assert post(c, f"/rewards/{key}/redeem", body).status_code == 200
    assert c.get("/api/business/v1/events").json()["points_balance"] == 15
    assert post(c, f"/rewards/{key}/redeem", {"idempotency_key": uuid4().hex}).status_code == 409
    refund = post(
        c, f"/bookings/{booking['id']}/refunds", {"amount_minor": 350000, "reason": "Full test"}
    ).json()
    post(
        c,
        f"/refunds/{refund['id']}/actions",
        {"action": "approve", "amount_minor": 350000, "reason": "Approve"},
    )
    assert c.get("/api/business/v1/events").json()["points_balance"] == 15
    confirmed_refund(c, factory, refund["id"], "fixture-reward-refund")
    assert (
        post(
            c, f"/refunds/{refund['id']}/actions", {"action": "complete", "reason": "Complete"}
        ).status_code
        == 200
    )
    points = c.get("/api/business/v1/events").json()
    assert points["points_balance"] == -20 and points["points_obligation"] == 20
    assert post(c, f"/rewards/{key}/redeem", {"idempotency_key": uuid4().hex}).status_code == 409


def test_referral_cycle_and_qualifying_award_once(documents):
    c, factory, provider, room, _ = setup(documents)
    me = c.get("/api/auth/v1/me").json()["id"]
    assert post(c, "/admin/configuration", {"direct_referral_points": 10}).status_code == 200
    with factory() as db:
        referrer = Account(
            id="referrer",
            project_id="synthetic-project",
            tenant_id="",
            provider_uid="synthetic-referrer",
            email="referrer@example.test",
            active=True,
            roles=["customer"],
        )
        db.add(referrer)
        db.commit()
    assert post(c, "/referrals", {"referrer_account_id": me}).status_code == 409
    assert post(c, "/referrals", {"referrer_account_id": "referrer"}).status_code == 200
    assert post(c, "/referrals", {"referrer_account_id": "referrer"}).status_code == 409
    booking = approve_fixture(c, factory, room)
    post(c, f"/admin/bookings/{booking['id']}/payment", {"approve": True, "reason": "Approved"})
    post(c, f"/admin/bookings/{booking['id']}/payment", {"approve": True, "reason": "Retry"})
    with factory() as db:
        referral = db.get(b.Event, "referral:" + me)
        assert referral.points == 10 and referral.account_id == "referrer"
    provider.identity = replace(
        provider.identity, uid="synthetic-referrer", email="referrer@example.test"
    )
    login(c)
    assert post(c, "/referrals", {"referrer_account_id": me}).status_code == 409


def test_catalogue_publication_and_append_only_journal(documents):
    c, factory, provider, room, _ = setup(documents)
    row = post(
        c,
        "/admin/catalogues/offers",
        {"name": "Synthetic offer", "description": "Representative", "active": True},
    ).json()
    assert row["published"] == {}
    public_path = "/api/business/v1/catalogues/offers/published"
    assert c.get(public_path).json() == []
    key = row["id"]
    result = post(c, f"/admin/catalogues/offers/{key}/publish", {}).json()
    assert result["published"]["name"] == "Synthetic offer"
    assert result["operational_engine_connected"] is True
    assert c.get(public_path).json() == [
        {"id": key, "name": "Synthetic offer", "description": "Representative"}
    ]
    post(c, f"/admin/catalogues/offers/{key}", {"name": "Edited draft", "description": "Draft"})
    assert (
        c.get("/api/business/v1/admin/catalogues/offers").json()["records"][0]["published"]["name"]
        == "Synthetic offer"
    )
    catalogue_path = "/api/business/v1/admin/catalogues/offers"
    assert [
        item["id"] for item in c.get(catalogue_path, params={"q": "edited"}).json()["records"]
    ] == [key]
    assert c.get(catalogue_path, params={"q": "edited", "offset": 1}).json()["records"] == []
    assert c.get(catalogue_path, params={"q": "Synthetic offer"}).json()["records"] == []
    assert c.get(catalogue_path, params={"q": "%"}).json()["records"] == []
    assert c.get(public_path).json()[0]["name"] == "Synthetic offer"
    assert post(c, f"/admin/catalogues/offers/{key}/publish", {}).status_code == 200
    assert c.get(public_path).json() == []
    content = post(
        c,
        "/admin/catalogues/content",
        {"name": "Venue update", "description": "Public hours", "active": True},
    ).json()
    assert post(c, f"/admin/catalogues/content/{content['id']}/publish", {}).status_code == 200
    assert [
        item["name"] for item in c.get("/api/business/v1/catalogues/content/published").json()
    ] == ["Venue update"]
    assert c.get("/api/business/v1/catalogues/discounts/published").status_code == 422
    body = {
        "kind": "expense",
        "amount_minor": 10000,
        "description": "Synthetic expense",
        "category": "Demo",
        "idempotency_key": uuid4().hex,
        "simulated": True,
    }
    assert post(c, "/admin/journal", body).status_code == 200
    assert post(c, "/admin/journal", body).status_code == 200
    assert c.get("/api/business/v1/admin/dashboard").json()["net_minor"] == -10000
    assert post(c, "/admin/journal", {**body, "amount_minor": 20000}).status_code == 409
    assert c.get("/api/business/v1/payment-instructions").json()["simulated_only"] is True
    with factory() as db:
        actor = db.scalar(select(Account))
        actor.roles = ["customer"]
        db.commit()
    assert c.get("/api/business/v1/admin/dashboard").status_code == 403
    assert post(c, "/admin/journal", {**body, "idempotency_key": uuid4().hex}).status_code == 403


def test_quote_configuration_changes_require_explicit_recheck(documents):
    c, factory, _, room, _ = setup(documents)
    verify(c)
    body = request(room)
    result = post(c, "/availability", body).json()
    accepted = {**body, "quote_fingerprint": result["quote"]["fingerprint"]}
    with factory() as db:
        record = db.get(b.Room, room["id"])
        record.data = {**record.data, "hourly_minor": 400000}
        db.commit()
    response = c.post("/api/business/v1/bookings", json=accepted, headers=headers(c))
    assert response.status_code == 409 and response.json()["code"] == "quote_changed"
    current = post(c, "/availability", body).json()["quote"]
    row = c.post(
        "/api/business/v1/bookings",
        headers=headers(c),
        json={**body, "quote_fingerprint": current["fingerprint"]},
    ).json()
    assert row["quote"]["total_minor"] == 450000
    assert row["expires_at"].endswith("Z") or row["expires_at"].endswith("+00:00")


def test_refund_eligibility_caps_and_active_policy_snapshots(documents):
    c, factory, _, room, _ = setup(documents)
    booking = approve_fixture(c, factory, room)
    key = booking["id"]
    post(c, f"/admin/bookings/{key}/payment", {"approve": True, "reason": "Approved"})
    assert (
        post(c, "/admin/configuration", {"non_refundable_room_ids": [room["id"]]}).status_code
        == 200
    )
    assert (
        post(c, f"/bookings/{key}/refunds", {"amount_minor": 100000, "reason": "Test"}).status_code
        == 409
    )
    post(c, "/admin/configuration", {"max_refund_percent": 50})
    assert (
        post(c, f"/bookings/{key}/refunds", {"amount_minor": 200000, "reason": "Test"}).status_code
        == 422
    )
    refund = post(c, f"/bookings/{key}/refunds", {"amount_minor": 100000, "reason": "Test"}).json()
    post(c, "/admin/configuration", {"refunds_enabled": False})
    # Prospective config change cannot silently replace an active request policy.
    result = post(
        c,
        f"/refunds/{refund['id']}/actions",
        {"action": "approve", "amount_minor": 100000, "reason": "Approved snapshot"},
    )
    assert result.status_code == 200
    assert result.json()["policy"]["max_refund_percent"] == 50


def test_published_offer_commercial_quote_lifecycle(documents):
    c, factory, _, room, _ = setup(documents)
    verify(c)
    booking_request = request(room)
    start = datetime.fromisoformat(booking_request["start_at"])
    base_quote = post(c, "/availability", booking_request).json()["quote"]
    scoped = {
        "name": "Room offer",
        "description": "Synthetic timed offer",
        "active": True,
        "pricing": {
            "percent": 20,
            "priority": 10,
            "room_id": room["id"],
            "starts_at": start.isoformat(),
            "ends_at": (start + timedelta(hours=1)).isoformat(),
        },
    }

    def draft(data):
        result = post(c, "/admin/catalogues/offers", data)
        assert result.status_code == 200, result.text
        return result.json()["id"]

    def publish(record):
        return post(c, f"/admin/catalogues/offers/{record}/publish", {})

    room_offer = draft(scoped)
    assert post(c, "/availability", booking_request).json()["quote"] == base_quote
    assert publish(room_offer).status_code == 200
    with factory.begin() as db:
        first_room = db.get(b.Room, room["id"])
        other_room = b.Room(
            project_id=first_room.project_id,
            tenant_id=first_room.tenant_id,
            data={**first_room.data, "name": "Unaffected room"},
        )
        db.add(other_room)
        db.flush()
        other_room_id = other_room.id
    other_quote = post(c, "/availability", {**booking_request, "room_id": other_room_id}).json()[
        "quote"
    ]
    assert "applied_offer" not in other_quote
    assert publish(draft({**scoped, "name": "Overlap"})).json()["code"] == "offer_overlap"
    all_rooms = draft(
        {
            **scoped,
            "name": "All rooms offer",
            "pricing": {**scoped["pricing"], "room_id": None, "percent": 40},
        }
    )
    assert publish(all_rooms).status_code == 200
    quote = post(c, "/availability", booking_request).json()["quote"]
    assert quote["applied_offer"] == {"id": room_offer, "name": "Room offer"}
    assert (
        next(line["amount_minor"] for line in quote["lines"] if line["name"] == "Discount")
        == -60000
    )
    assert quote["fingerprint"] != base_quote["fingerprint"]
    assert (
        post(
            c, "/bookings", {**booking_request, "quote_fingerprint": base_quote["fingerprint"]}
        ).json()["code"]
        == "quote_changed"
    )
    outside = {**booking_request, "start_at": (start + timedelta(hours=1)).isoformat()}
    assert "applied_offer" not in post(c, "/availability", outside).json()["quote"]
    assert (
        post(c, f"/admin/catalogues/offers/{room_offer}", {**scoped, "active": False}).status_code
        == 200
    )
    hold = post(
        c, "/bookings", {**booking_request, "quote_fingerprint": quote["fingerprint"]}
    ).json()
    assert hold["quote"]["applied_offer"]["id"] == room_offer
    assert publish(room_offer).status_code == 200
    assert (
        post(c, "/availability", booking_request).json()["quote"]["applied_offer"]["id"]
        == all_rooms
    )
    retry = post(
        c, "/bookings", {**booking_request, "quote_fingerprint": quote["fingerprint"]}
    ).json()
    assert retry["quote"] == hold["quote"]


def test_offer_tier_recurring_fixed_slot_and_consumption(documents):
    from zoneinfo import ZoneInfo

    c, factory, _, room, _ = setup(documents)
    verify(c)
    selection = request(room)
    start = datetime.fromisoformat(selection["start_at"]).astimezone(ZoneInfo("Asia/Colombo"))
    minute = start.hour * 60 + start.minute
    offer = post(
        c,
        "/admin/catalogues/offers",
        {
            "name": "Gold session",
            "description": "Synthetic test",
            "active": True,
            "pricing": {
                "fixed_minor": 1000000,
                "priority": 50,
                "starts_at": (start - timedelta(days=1)).isoformat(),
                "ends_at": (start + timedelta(days=9)).isoformat(),
                "tier": "gold",
                "max_uses": 1,
                "recurring": {
                    "weekdays": [start.weekday()],
                    "start_minute": minute,
                    "end_minute": minute + 30,
                },
            },
        },
    ).json()
    assert post(c, f"/admin/catalogues/offers/{offer['id']}/publish", {}).status_code == 200
    assert "applied_offer" not in post(c, "/availability", selection).json()["quote"]
    assert post(c, "/availability/offer-slots", selection).json() == []
    with factory.begin() as db:
        actor = db.scalar(select(Account))
        b.event(db, "test-gold-earned", actor.id, "points_earned", points=500)
        b.event(db, "test-gold-spent", actor.id, "points_redeemed", points=-500)
    quote = post(c, "/availability", selection).json()["quote"]
    assert quote["applied_offer"]["id"] == offer["id"]
    assert (
        next(line["amount_minor"] for line in quote["lines"] if line["name"] == "Discount")
        == -300000
    )
    assert (
        post(c, "/availability/offer-slots", selection).json()[0]["offer"] == quote["applied_offer"]
    )
    next_day = {**selection, "start_at": (start + timedelta(days=1)).isoformat()}
    assert post(c, "/availability/offer-slots", next_day).json() == []
    next_week = {**selection, "start_at": (start + timedelta(days=7)).isoformat()}
    assert (
        post(c, "/availability/offer-slots", next_week).json()[0]["offer"] == quote["applied_offer"]
    )
    accepted = {**selection, "quote_fingerprint": quote["fingerprint"]}
    first = post(c, "/bookings", accepted)
    assert first.status_code == 201
    assert post(c, "/bookings", accepted).json()["id"] == first.json()["id"]
    assert post(c, "/availability/offer-slots", next_week).json() == []
    assert "applied_offer" not in post(c, "/availability", next_week).json()["quote"]


def test_room_category_assignment_guards_and_counts(documents):
    c, factory, _, room, _ = setup(documents)
    catalogue_path = "/admin/catalogues/room-categories"
    draft = {"name": "Premium cinema", "description": "Synthetic category", "active": True}
    category_id = post(c, catalogue_path, draft).json()["id"]
    assignment = f"/admin/room-category-assignments/{room['id']}"
    link = {"category_id": category_id, "expected_category_id": None}
    assert post(c, assignment, link).status_code == 404
    with factory.begin() as db:
        from app.operations import Catalogue

        other = Catalogue(
            project_id="outside-project",
            tenant_id="",
            kind="room-categories",
            data=draft,
            published=draft,
        )
        db.add(other)
        db.flush()
        other_id = other.id
    assert post(c, assignment, {**link, "category_id": other_id}).status_code == 404
    publish = f"{catalogue_path}/{category_id}/publish"
    assert post(c, publish, {}).status_code == 200
    assert post(c, assignment, link).json()["category_id"] == category_id
    assert post(c, assignment, link).status_code == 200
    assert post(c, assignment, {**link, "category_id": None}).json()["code"] == "category_changed"
    result = c.get("/api/business/v1" + catalogue_path, params={"q": "premium"}).json()["records"]
    assert result[0]["room_count"] == 1
    assigned = c.get(
        "/api/business/v1/admin/room-category-assignments",
        params={"category_id": category_id, "q": "cinema"},
    )
    assert [item["id"] for item in assigned.json()] == [room["id"]]
    assert post(c, f"{catalogue_path}/{category_id}", {**draft, "active": False}).status_code == 200
    assert post(c, publish, {}).json()["code"] == "category_in_use"
    assert (
        post(c, assignment, {"expected_category_id": category_id, "category_id": None}).status_code
        == 200
    )
    assert post(c, publish, {}).status_code == 200


def test_staff_quote_and_promo_code_lifecycle(documents):
    c, factory, _, room, _ = setup(documents)
    verify(c)
    selection = request(room, discount_code="preview-10")
    start = datetime.fromisoformat(selection["start_at"])
    with factory.begin() as db:
        owner = db.scalar(select(Account))
        owner_id = owner.id
    pricing = {
        "percent": 10,
        "priority": 25,
        "max_uses": 1,
        "room_id": room["id"],
        "starts_at": start.isoformat(),
        "ends_at": (start + timedelta(days=1)).isoformat(),
    }
    body = {
        "name": "Preview coupon",
        "description": "Synthetic coupon",
        "active": True,
        "code": "Preview-10",
        "pricing": pricing,
    }
    catalogue = "/admin/catalogues/promo-codes"
    coupon = post(c, catalogue, body).json()
    assert coupon["draft"]["code"] == "PREVIEW-10"
    found = c.get("/api/business/v1" + catalogue, params={"q": "preview-10"}).json()["records"]
    assert [record["id"] for record in found] == [coupon["id"]]

    assert post(c, "/availability", selection).json()["code"] == "discount_invalid"
    publish = f"{catalogue}/{coupon['id']}/publish"
    assert post(c, publish, {}).status_code == 200
    duplicate = post(c, catalogue, {**body, "code": "PREVIEW-10"}).json()
    assert (
        post(c, f"{catalogue}/{duplicate['id']}/publish", {}).json()["code"]
        == "promo_code_conflict"
    )
    preview_path = "/admin/quote-preview"
    preview = post(c, preview_path, {"selection": selection, "customer_id": owner_id}).json()
    assert preview["available"] is True
    assert preview["quote"]["applied_offer"]["kind"] == "promo_code"
    assert "fingerprint" not in preview["quote"]
    assert (
        post(c, preview_path, {"selection": selection, "customer_id": "not-in-tenant"}).status_code
        == 404
    )
    canonical = post(c, "/availability", selection).json()["quote"]
    assert preview["quote"]["lines"] == canonical["lines"]
    with factory() as db:
        assert db.scalar(select(b.Booking)) is None
    assert (
        post(
            c, "/bookings", {**selection, "quote_fingerprint": canonical["fingerprint"]}
        ).status_code
        == 201
    )
    assert post(c, preview_path, {"selection": selection}).json()["code"] == "discount_invalid"
    records = c.get("/api/business/v1" + catalogue).json()["records"]
    assert next(item for item in records if item["id"] == coupon["id"])["usage_count"] == 1
    assert post(c, f"{catalogue}/{coupon['id']}", {**body, "active": False}).status_code == 200
    assert post(c, publish, {}).status_code == 200
    assert post(c, f"{catalogue}/{duplicate['id']}/publish", {}).status_code == 200
    with factory.begin() as db:
        owner = db.get(Account, owner_id)
        owner.roles = ["customer"]
    assert post(c, preview_path, {"selection": selection}).status_code == 403


def test_bulk_pricing_duration_templates_and_conditional_fees(documents):
    c, factory, _, room, _ = setup(documents)
    verify(c)
    selection = request(room)
    initial = post(c, "/availability", selection).json()["quote"]
    start = datetime.fromisoformat(selection["start_at"])
    with factory.begin() as db:
        original = db.get(b.Room, room["id"])
        other = b.Room(
            project_id=original.project_id,
            tenant_id=original.tenant_id,
            data={**original.data, "name": "Second cinema"},
        )
        db.add(other)
        db.flush()
        second = other.id
    rooms_path = "/api/business/v1/admin/commercial-rooms"

    def targets():
        return [
            {"id": item["id"], "revision": item["revision"]} for item in c.get(rooms_path).json()
        ]

    bulk = "/admin/commercial-rooms/bulk"
    template = post(
        c,
        "/admin/duration-templates",
        {
            "name": "Ninety minute schedule",
            "min_minutes": 90,
            "max_minutes": 180,
            "step_minutes": 90,
        },
    )
    assert template.status_code == 201
    template_id = template.json()["id"]
    assert (
        post(c, bulk, {"rooms": targets(), "duration_template_id": template_id}).status_code == 200
    )
    assert post(c, "/availability", selection).json()["code"] == "booking_limits"
    selection = {
        **selection,
        "start_at": start.replace(hour=9, minute=30).isoformat(),
        "duration_minutes": 90,
    }
    start = datetime.fromisoformat(selection["start_at"])
    # 09:30 UTC is 15:00 venue time, an aligned 90-minute start.
    assert (
        post(
            c, "/availability", {**selection, "start_at": (start + timedelta(hours=1)).isoformat()}
        ).json()["code"]
        == "slot_alignment"
    )

    rules = {
        "name": "Holiday fixed rate",
        "id": "holiday-band",
        "amount_minor": 400000,
        "mode": "fixed",
        "starts_at": (start - timedelta(days=1)).isoformat(),
        "ends_at": (start + timedelta(days=1)).isoformat(),
        "calendar": "holiday",
        "minimum_minutes": 90,
        "maximum_minutes": 90,
        "priority": 5,
    }
    stale = targets()
    assert (
        post(
            c, bulk, {"rooms": stale, "holiday_dates": [start.date().isoformat()], "rate": rules}
        ).status_code
        == 200
    )
    assert post(c, bulk, {"rooms": stale, "rate": rules}).json()["code"] == "commercial_changed"
    assert (
        post(c, bulk, {"rooms": targets(), "rate": {**rules, "id": "overlap"}}).json()["code"]
        == "commercial_invalid"
    )
    assert all(len(item["rate_bands"]) == 1 for item in c.get(rooms_path).json())
    fee = {
        "id": "conditional-fee",
        "name": "Holiday service fee",
        "mode": "percent",
        "value": 10,
        "minimum_guests": 2,
        "mandatory": False,
        "starts_at": rules["starts_at"],
        "ends_at": rules["ends_at"],
        "calendar": "holiday",
    }
    assert post(c, bulk, {"rooms": targets(), "fee": fee}).status_code == 200
    with factory.begin() as db:
        record = db.get(b.Room, room["id"])
        record.data = {
            **record.data,
            "discounts": [
                {
                    "id": "demo-ten",
                    "priority": 1,
                    "percent": 10,
                    "starts_at": rules["starts_at"],
                    "ends_at": rules["ends_at"],
                }
            ],
        }
    quote = post(c, "/availability", {**selection, "fee_ids": ["conditional-fee"]}).json()["quote"]
    lines = {line["name"]: line["amount_minor"] for line in quote["lines"]}
    assert lines["Room"] == 400000 and lines["Discount"] == -40000
    assert lines["Holiday service fee"] == 36000
    assert quote["fingerprint"] != initial["fingerprint"]
    assert (
        post(c, "/availability", {**selection, "guests": 1, "fee_ids": ["conditional-fee"]}).json()[
            "code"
        ]
        == "fee_ineligible"
    )
    assert (
        c.get(rooms_path + f"/{second}/history").json()[0]["after"]["conditional_fees"][0]["id"]
        == "conditional-fee"
    )
    held = post(
        c,
        "/bookings",
        {**selection, "fee_ids": ["conditional-fee"], "quote_fingerprint": quote["fingerprint"]},
    )
    assert held.status_code == 201
    assert post(c, bulk, {"rooms": targets(), "fee": {**fee, "active": False}}).status_code == 200
    assert c.get("/api/business/v1/bookings").json()[0]["quote"] == held.json()["quote"]
