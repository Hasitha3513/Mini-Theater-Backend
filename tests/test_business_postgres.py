"""Opt-in disposable PostgreSQL tests; SQLite cannot prove reservation serialization."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import business as b
from app.config import Settings
from app.main import create_app
from app.models import Account
from tests.conftest import FakeIdentity, login
from tests.test_auth import headers

pytestmark = pytest.mark.skipif(
    not os.environ.get("THEATER_TEST_DATABASE_URL"),
    reason="Disposable PostgreSQL database not configured",
)


def test_concurrent_reservations_and_idempotent_payment_approval():
    url = os.environ["THEATER_TEST_DATABASE_URL"]
    from sqlalchemy.engine import make_url

    target = make_url(url)
    assert target.database in {"theater", "theater_integration_test"}
    assert target.host in {"127.0.0.1", "localhost"}
    engine = create_engine(url)
    factory = sessionmaker(engine, expire_on_commit=False)
    provider = FakeIdentity()
    provider.identity = replace(provider.identity, uid="concurrent-" + uuid4().hex)
    cfg = Settings(
        project_id="synthetic-project",
        database_url=SecretStr(url),
        csrf_secret=SecretStr("x" * 48),
        allowed_origins=["https://testserver"],
    )
    app = create_app(cfg, provider, factory)
    with TestClient(app, base_url="https://testserver") as client:
        login(client)
        owner = client.get("/api/auth/v1/me").json()["id"]
    with factory() as db:
        room = b.Room(
            project_id=cfg.project_id,
            tenant_id="",
            data=b.RoomInput(
                name="Concurrent fixture",
                description="Synthetic",
                capacity=4,
                hourly_minor=300000,
                opening=[b.Opening(weekday=i, start_minute=0, end_minute=1440) for i in range(7)],
            ).model_dump(mode="json"),
        )
        db.add(room)
        db.add(
            b.Profile(
                account_id=owner,
                data={},
                identity_status=b.STATES[6],
                identity_snapshot={"passed": True},
                identity_expires_at=datetime.now(UTC) + timedelta(days=1),
            )
        )
        db.commit()
        room_id = room.id
    start = (datetime.now(UTC) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    body = {
        "room_id": room_id,
        "start_at": start.isoformat(),
        "duration_minutes": 60,
        "guests": 2,
        "idempotency_key": uuid4().hex,
    }

    def reserve(index):
        with TestClient(app, base_url="https://testserver") as client:
            login(client)
            quoted = client.post(
                "/api/business/v1/availability", headers=headers(client), json=body
            )
            fingerprint = quoted.json()["quote"]["fingerprint"]
            return client.post(
                "/api/business/v1/bookings",
                headers=headers(client),
                json={**body, "idempotency_key": uuid4().hex, "quote_fingerprint": fingerprint},
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(reserve, range(2))) == [201, 409]
    with factory() as db:
        booking = db.scalar(select(b.Booking).where(b.Booking.room_id == room_id))
        booking.status = "PENDING_REVIEW"
        booking.payment = {"upload_id": "synthetic-review-race", "history": []}
        booking_id = booking.id
        actor = db.get(Account, owner)
        actor.roles = ["customer", "super_admin"]
        db.commit()
    provider.identity = replace(provider.identity, second_factor=True)

    def approve(index):
        with TestClient(app, base_url="https://testserver") as client:
            login(client)
            return client.post(
                f"/api/business/v1/admin/bookings/{booking_id}/payment",
                headers=headers(client),
                json={"approve": True, "reason": "Synthetic race"},
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(approve, range(2))) == [200, 200]
    with factory() as db:
        events = db.scalars(select(b.Event).where(b.Event.booking_id == booking_id)).all()
        assert sum(e.kind == "income" for e in events) == 1
        assert sum(e.kind == "points_earned" for e in events) == 1
    engine.dispose()


def test_offer_usage_limit_is_serialized_across_customers_and_rooms():
    from threading import Barrier

    from app.errors import ServiceError
    from app.operations import Catalogue

    url = os.environ["THEATER_TEST_DATABASE_URL"]
    from sqlalchemy.engine import make_url

    target = make_url(url)
    assert target.host in {"127.0.0.1", "localhost"}
    assert target.database in {"theater", "theater_integration_test"}
    engine = create_engine(url)
    factory = sessionmaker(engine, expire_on_commit=False)
    lockstep = Barrier(2, timeout=10)
    project = "offer-fixture-" + uuid4().hex
    start = (datetime.now(UTC) + timedelta(days=3)).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    try:
        pairs = []
        with factory.begin() as db:
            for index in range(2):
                actor = Account(
                    project_id=project, provider_uid=str(index), email=f"offer-{index}@example.test"
                )
                room = b.Room(
                    project_id=project,
                    data=b.RoomInput(
                        name="Offer fixture",
                        description="Synthetic",
                        capacity=4,
                        hourly_minor=300000,
                        opening=[
                            b.Opening(weekday=i, start_minute=0, end_minute=1440) for i in range(7)
                        ],
                    ).model_dump(mode="json"),
                )
                db.add_all([actor, room])
                db.flush()
                db.add(
                    b.Profile(
                        account_id=actor.id,
                        data={},
                        identity_status=b.STATES[6],
                        identity_snapshot={"passed": True},
                        identity_expires_at=start,
                    )
                )
                pairs.append((actor.id, room.id))
            db.add(
                Catalogue(
                    project_id=project,
                    tenant_id="",
                    kind="offers",
                    data={},
                    published={
                        "name": "Last use",
                        "active": True,
                        "pricing": {
                            "percent": 15,
                            "priority": 1,
                            "starts_at": (start - timedelta(hours=1)).isoformat(),
                            "ends_at": (start + timedelta(hours=1)).isoformat(),
                            "max_uses": 1,
                        },
                    },
                )
            )

        def attempt(pair):
            actor_id, room_id = pair
            with factory() as db:
                actor, room = db.get(Account, actor_id), db.get(b.Room, room_id)
                selection = b.BookingInput(
                    room_id=room_id,
                    start_at=start,
                    guests=2,
                    duration_minutes=60,
                    idempotency_key=uuid4().hex,
                )
                quoted = b.quote(db, room, selection, actor)
                assert quoted["applied_offer"]["name"] == "Last use"
                lockstep.wait()
                try:
                    b.reserve(
                        db,
                        actor,
                        selection.model_copy(update={"quote_fingerprint": quoted["fingerprint"]}),
                    )
                except ServiceError as error:
                    return error.code
                return "reserved"

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(attempt, pairs)) == ["quote_changed", "reserved"]
    finally:
        engine.dispose()
