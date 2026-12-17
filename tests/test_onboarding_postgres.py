"""Concurrency controls require PostgreSQL locks/constraints, not SQLite simulation."""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.errors import ServiceError
from app.identity import Identity
from app.models import Account, AuditEvent, BootstrapState, StaffInvitation, now
from app.onboarding import accept_invitation, bootstrap, cancel_invitation, create_invitation

pytestmark = pytest.mark.skipif(
    not os.environ.get("THEATER_TEST_DATABASE_URL"), reason="Isolated PostgreSQL URL required"
)


def environment() -> tuple[Settings, sessionmaker[Session]]:
    url = os.environ["THEATER_TEST_DATABASE_URL"]
    config = Settings(
        project_id="concurrency-" + uuid4().hex,
        database_url=SecretStr(url),
        csrf_secret=SecretStr("x" * 48),
    )
    factory = sessionmaker(create_engine(url, pool_pre_ping=True), expire_on_commit=False)
    return config, factory


def identity(uid: str, email: str) -> Identity:
    return Identity(uid, email, True, int(now().timestamp()), True)


def setup_invite() -> tuple[Settings, sessionmaker[Session], str, str, Identity, str]:
    config, factory = environment()
    issuer = identity("issuer", "issuer@example.test")
    with factory() as db:
        account = Account(
            project_id=config.project_id,
            tenant_id="",
            provider_uid=issuer.uid,
            email=issuer.email,
            roles=["super_admin"],
        )
        recipient = Account(
            project_id=config.project_id,
            tenant_id="",
            provider_uid="recipient",
            email="staff@example.test",
            roles=["customer"],
        )
        db.add_all([account, recipient])
        db.commit()
        invite, token = create_invitation(
            db, account.id, issuer, config, recipient.email, "payment_reviewer", 24
        )
        return config, factory, account.id, recipient.id, issuer, token


def test_one_bootstrap_wins_across_concurrent_operators() -> None:
    config, factory = environment()
    barrier = Barrier(2)

    def run(index: int) -> int:
        verified = identity("operator-" + str(index), f"operator{index}@example.test")
        with factory() as db:
            barrier.wait(timeout=10)
            try:
                bootstrap(db, verified, verified.uid, config)
                return 200
            except ServiceError as exc:
                return exc.status

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(run, range(2))) == [200, 409]
    with factory() as db:
        accounts = db.scalars(select(Account).where(Account.project_id == config.project_id)).all()
        assert sum("super_admin" in a.roles for a in accounts) == 1
        assert db.scalar(select(BootstrapState).where(BootstrapState.account_id == accounts[0].id))


def test_duplicate_acceptance_grants_role_once() -> None:
    config, factory, _, recipient_id, _, token = setup_invite()
    barrier = Barrier(2)

    def run(_: int) -> int:
        with factory() as db:
            barrier.wait(timeout=10)
            try:
                accept_invitation(
                    db, recipient_id, identity("recipient", "staff@example.test"), config, token
                )
                return 200
            except ServiceError as exc:
                return exc.status

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(run, range(2))) == [200, 409]
    with factory() as db:
        invite = db.scalar(
            select(StaffInvitation).where(StaffInvitation.project_id == config.project_id)
        )
        assert invite.status == "ACCEPTED"
        events = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "staff_invite_accepted:" + invite.id)
        ).all()
        assert len(events) == 1


def test_accept_cancel_race_has_one_terminal_outcome() -> None:
    config, factory, issuer_id, recipient_id, issuer, token = setup_invite()
    with factory() as db:
        invitation_id = db.scalar(
            select(StaffInvitation).where(StaffInvitation.project_id == config.project_id)
        ).id
    barrier = Barrier(2)

    def run(action: str) -> int:
        with factory() as db:
            barrier.wait(timeout=10)
            try:
                if action == "accept":
                    accept_invitation(
                        db, recipient_id, identity("recipient", "staff@example.test"), config, token
                    )
                else:
                    cancel_invitation(db, issuer_id, issuer, config, invitation_id)
                return 200
            except ServiceError as exc:
                return exc.status

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(run, ["accept", "cancel"])) == [200, 409]
    with factory() as db:
        invite = db.get(StaffInvitation, invitation_id)
        recipient = db.get(Account, recipient_id)
        assert invite.status in {"ACCEPTED", "CANCELLED"}
        assert recipient.roles == (
            ["payment_reviewer"] if invite.status == "ACCEPTED" else ["customer"]
        )


def test_multiple_admins_cannot_leave_two_active_invites() -> None:
    config, factory, issuer_id, _, issuer, _ = setup_invite()
    other = identity("other-admin", "other-admin@example.test")
    with factory() as db:
        account = Account(
            project_id=config.project_id,
            tenant_id="",
            provider_uid=other.uid,
            email=other.email,
            roles=["super_admin"],
        )
        db.add(account)
        db.commit()
        other_id = account.id
    barrier = Barrier(2)

    def run(index: int) -> int:
        with factory() as db:
            barrier.wait(timeout=10)
            try:
                create_invitation(
                    db,
                    issuer_id if index == 0 else other_id,
                    issuer if index == 0 else other,
                    config,
                    "staff@example.test",
                    "payment_reviewer",
                    24,
                )
                return 200
            except ServiceError as exc:
                return exc.status

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(run, range(2)))
        assert 200 in outcomes and set(outcomes) <= {200, 409}
    with factory() as db:
        rows = db.scalars(
            select(StaffInvitation).where(
                StaffInvitation.project_id == config.project_id, StaffInvitation.status == "PENDING"
            )
        ).all()
        assert len(rows) == 1
