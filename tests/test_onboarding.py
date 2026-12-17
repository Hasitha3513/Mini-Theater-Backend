from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.errors import ServiceError
from app.identity import Identity
from app.models import Account, AuditEvent, BootstrapState, LoginSession, StaffInvitation, now
from app.onboarding import bootstrap
from app.security import SESSION_COOKIE, digest
from tests.conftest import FakeIdentity, login

Backend = tuple[TestClient, FakeIdentity, sessionmaker[Session]]


def csrf(client: TestClient) -> dict[str, str]:
    value = client.get("/api/auth/v1/csrf").json()["csrf_token"]
    return {"Origin": "https://testserver", "X-CSRF-Token": value}


def config() -> Settings:
    return Settings(
        project_id="synthetic-project",
        database_url=SecretStr("postgresql+psycopg://unused:unused@localhost/unused"),
        csrf_secret=SecretStr("x" * 48),
    )


def admin(backend: Backend) -> tuple[TestClient, FakeIdentity, sessionmaker[Session]]:
    client, provider, factory = backend
    provider.identity = replace(
        provider.identity, uid="admin-uid", email="admin@example.test", second_factor=True
    )
    assert login(client).status_code == 200
    with factory() as db:
        db.scalar(select(Account)).roles = ["super_admin"]
        db.commit()
    return backend


def create(
    client: TestClient, email: str = "staff@example.test", role: str = "payment_reviewer"
) -> object:
    return client.post(
        "/api/auth/v1/staff/invitations", json={"email": email, "role": role}, headers=csrf(client)
    )


def recipient(
    client: TestClient, provider: FakeIdentity, email: str = "staff@example.test", mfa: bool = True
) -> None:
    client.cookies.clear()
    provider.identity = Identity("staff-uid", email, True, int(now().timestamp()), mfa)
    assert login(client).status_code == 200


def accept(client: TestClient, token: str) -> object:
    return client.post(
        "/api/auth/v1/staff/invitations/accept",
        json={"id_token": "synthetic-id-token", "invitation_token": token},
        headers=csrf(client),
    )


def test_bootstrap_once_revokes_existing_sessions(backend: Backend) -> None:
    client, provider, factory = backend
    provider.identity = replace(provider.identity, second_factor=True)
    login(client)
    with factory() as db:
        account = bootstrap(db, provider.identity, provider.identity.uid, config())
        assert account.roles == ["super_admin"]
        assert db.scalar(select(BootstrapState)).account_id == account.id
        assert db.scalar(select(LoginSession)).revoked
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "admin_bootstrapped"))
    assert client.get("/api/auth/v1/me").status_code == 401
    with factory() as db, pytest.raises(ServiceError) as error:
        bootstrap(db, provider.identity, provider.identity.uid, config())
    assert error.value.code == "bootstrap_closed"


@pytest.mark.parametrize("kind", ["wrong_uid", "no_mfa", "unverified", "old_login"])
def test_bootstrap_rejects_invalid_identity(backend: Backend, kind: str) -> None:
    _, provider, factory = backend
    identity = replace(
        provider.identity,
        second_factor=kind != "no_mfa",
        email_verified=kind != "unverified",
        auth_time=int(now().timestamp()) - (700 if kind == "old_login" else 0),
    )
    with factory() as db, pytest.raises(ServiceError):
        bootstrap(db, identity, "wrong" if kind == "wrong_uid" else identity.uid, config())
    with factory() as db:
        assert db.scalar(select(BootstrapState)) is None
        assert db.scalar(select(Account)) is None


def test_bootstrap_rejects_existing_admin(backend: Backend) -> None:
    _, provider, factory = admin(backend)
    with factory() as db, pytest.raises(ServiceError) as error:
        bootstrap(db, provider.identity, provider.identity.uid, config())
    assert error.value.code == "bootstrap_closed"


def test_no_bootstrap_http_route(backend: Backend) -> None:
    client, _, _ = backend
    assert client.post("/api/auth/v1/bootstrap").status_code == 404


def test_customer_cannot_invite_or_list(backend: Backend) -> None:
    client, _, _ = backend
    login(client)
    assert create(client).status_code == 403
    assert client.get("/api/auth/v1/staff/invitations").status_code == 403


def test_invitation_hash_only_and_list_redaction(backend: Backend) -> None:
    client, _, factory = admin(backend)
    result = create(client)
    assert result.status_code == 201
    data = result.json()
    assert "#token=" + data["invitation_token"] in data["acceptance_url"]
    assert result.headers["cache-control"] == "no-store"
    with factory() as db:
        invitation = db.get(StaffInvitation, data["id"])
        assert invitation.token_digest == digest(data["invitation_token"])
        assert data["invitation_token"] not in str(invitation.__dict__)
    listing = client.get("/api/auth/v1/staff/invitations")
    assert listing.status_code == 200
    assert data["invitation_token"] not in listing.text
    assert "token_digest" not in listing.text


def test_accept_grants_only_invited_role_and_revokes_sessions(backend: Backend) -> None:
    client, provider, factory = admin(backend)
    invite = create(client).json()
    recipient(client, provider)
    previous_cookie = client.cookies[SESSION_COOKIE]
    result = accept(client, invite["invitation_token"])
    assert result.status_code == 200
    assert result.json() == {
        "status": "accepted",
        "role": "payment_reviewer",
        "next": "reauthenticate",
    }
    assert SESSION_COOKIE not in client.cookies
    with factory() as db:
        staff = db.scalar(select(Account).where(Account.provider_uid == "staff-uid"))
        assert staff.roles == ["payment_reviewer"]
        assert db.get(LoginSession, digest(previous_cookie)).revoked
        invitation = db.get(StaffInvitation, invite["id"])
        assert invitation.status == "ACCEPTED" and invitation.accepted_by == staff.id
        assert db.scalar(
            select(AuditEvent).where(AuditEvent.action == "staff_invite_accepted:" + invite["id"])
        )
    client.cookies.set(SESSION_COOKIE, previous_cookie)
    assert client.get("/api/auth/v1/staff/access").status_code == 401


@pytest.mark.parametrize(
    "mode",
    [
        "wrong_email",
        "no_mfa",
        "expired",
        "cancelled",
        "invalid_token",
        "issuer_suspended",
        "issuer_demoted",
    ],
)
def test_accept_rejects_invalid_conditions(backend: Backend, mode: str) -> None:
    client, provider, factory = admin(backend)
    invite = create(client).json()
    with factory() as db:
        invitation = db.get(StaffInvitation, invite["id"])
        if mode == "expired":
            invitation.expires_at = now() - timedelta(seconds=1)
        if mode == "cancelled":
            invitation.status = "CANCELLED"
        if mode == "issuer_suspended":
            db.get(Account, invitation.issuer_id).active = False
        if mode == "issuer_demoted":
            db.get(Account, invitation.issuer_id).roles = ["customer"]
        db.commit()
    recipient(
        client,
        provider,
        email="other@example.test" if mode == "wrong_email" else "staff@example.test",
        mfa=mode != "no_mfa",
    )
    result = accept(client, "x" * 43 if mode == "invalid_token" else invite["invitation_token"])
    assert result.status_code in {403, 404, 409}
    with factory() as db:
        assert db.scalar(select(Account).where(Account.provider_uid == "staff-uid")).roles == [
            "customer"
        ]


def test_cancellation_and_expired_listing(backend: Backend) -> None:
    client, _, factory = admin(backend)
    invite = create(client).json()
    url = "/api/auth/v1/staff/invitations/" + invite["id"] + "/cancel"
    assert client.post(url, headers=csrf(client)).json()["status"] == "CANCELLED"
    assert client.post(url, headers=csrf(client)).status_code == 409
    invite2 = create(client, "other@example.test").json()
    with factory() as db:
        db.get(StaffInvitation, invite2["id"]).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert client.get("/api/auth/v1/staff/invitations").json()[0]["status"] == "EXPIRED"


def test_reissue_invalidates_old_invite(backend: Backend) -> None:
    client, _, factory = admin(backend)
    first = create(client).json()
    second = create(client, role="super_admin")
    assert second.status_code == 201
    with factory() as db:
        assert db.get(StaffInvitation, first["id"]).status == "CANCELLED"
        assert db.get(StaffInvitation, second.json()["id"]).role == "super_admin"


@pytest.mark.parametrize("role", ["customer", "owner", "arbitrary"])
def test_invalid_roles_rejected(backend: Backend, role: str) -> None:
    client, _, _ = admin(backend)
    assert create(client, role=role).status_code == 422


def test_self_invite_and_missing_csrf_rejected(backend: Backend) -> None:
    client, _, _ = admin(backend)
    assert create(client, email="ADMIN@example.test").status_code == 409
    assert (
        client.post(
            "/api/auth/v1/staff/invitations",
            json={"email": "staff@example.test", "role": "super_admin"},
        ).status_code
        == 403
    )


def test_staff_onboarding_requires_recent_authentication(backend: Backend) -> None:
    client, provider, _ = admin(backend)
    provider.identity = replace(provider.identity, auth_time=int(now().timestamp()) - 601)
    assert create(client).status_code == 401


def test_accept_token_body_not_echoed_on_validation(backend: Backend) -> None:
    client, _, _ = admin(backend)
    result = client.post(
        "/api/auth/v1/staff/invitations/accept",
        json={"id_token": "private", "invitation_token": "sensitive" * 1000},
        headers=csrf(client),
    )
    assert result.status_code == 422
    assert "sensitive" not in result.text and "private" not in result.text


def test_accepted_staff_must_reauthenticate_before_access(backend: Backend) -> None:
    client, provider, _ = admin(backend)
    invite = create(client).json()
    recipient(client, provider)
    assert accept(client, invite["invitation_token"]).status_code == 200
    assert login(client).status_code == 401
    provider.identity = replace(provider.identity, auth_time=int(now().timestamp()) + 2)
    assert login(client).status_code == 200
    assert client.get("/api/auth/v1/staff/access").status_code == 200
    assert accept(client, invite["invitation_token"]).status_code == 409


def test_wrong_uid_proof_cannot_consume_invite(backend: Backend) -> None:
    from unittest.mock import patch

    client, provider, _ = admin(backend)
    invite = create(client).json()
    recipient(client, provider)
    wrong = replace(provider.identity, uid="other-uid")
    with patch.object(provider, "verify_id_token", return_value=wrong):
        assert accept(client, invite["invitation_token"]).status_code == 403


def test_bootstrap_does_not_reopen_when_admin_role_removed(backend: Backend) -> None:
    _, provider, factory = backend
    provider.identity = replace(provider.identity, second_factor=True)
    with factory() as db:
        account = bootstrap(db, provider.identity, provider.identity.uid, config())
        account.roles = ["customer"]
        db.commit()
    with factory() as db, pytest.raises(ServiceError) as result:
        bootstrap(db, provider.identity, provider.identity.uid, config())
    assert result.value.code == "bootstrap_closed"


def test_bootstrap_cli_refuses_noninteractive_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app import bootstrap as cli

    monkeypatch.setenv("THEATER_PROJECT_ID", "synthetic-project")
    monkeypatch.setenv(
        "THEATER_DATABASE_URL", "postgresql+psycopg://unused:unused@localhost/unused"
    )
    monkeypatch.setenv("THEATER_CSRF_SECRET", "x" * 48)
    monkeypatch.setattr(
        "sys.argv",
        ["bootstrap", "--uid", "synthetic-uid", "--confirm-project", "synthetic-project"],
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cli.main() == 2
    assert "interactive terminal" in capsys.readouterr().err


def test_bootstrap_cli_does_not_echo_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app import bootstrap as cli

    monkeypatch.setenv("THEATER_DATABASE_URL", "sqlite:///sensitive-password")
    monkeypatch.setattr(
        "sys.argv",
        ["bootstrap", "--uid", "synthetic-uid", "--confirm-project", "synthetic-project"],
    )
    assert cli.main() == 2
    assert "sensitive-password" not in capsys.readouterr().err


def test_reviewer_with_mfa_cannot_manage_invitations(backend: Backend) -> None:
    client, _, factory = admin(backend)
    with factory() as db:
        db.scalar(select(Account)).roles = ["payment_reviewer"]
        db.commit()
    assert client.get("/api/auth/v1/staff/access").status_code == 200
    assert create(client).status_code == 403
    assert client.get("/api/auth/v1/staff/invitations").status_code == 403


def test_super_admin_invitation_and_tenant_isolation(backend: Backend) -> None:
    client, provider, factory = admin(backend)
    invite = create(client, role="super_admin").json()
    with factory() as db:
        record = db.get(StaffInvitation, invite["id"])
        record.tenant_id = "other-tenant"
        db.commit()
    recipient(client, provider)
    assert accept(client, invite["invitation_token"]).status_code == 404
    with factory() as db:
        db.get(StaffInvitation, invite["id"]).tenant_id = ""
        db.commit()
    assert accept(client, invite["invitation_token"]).json()["role"] == "super_admin"


def test_invitation_expiry_bounds(backend: Backend) -> None:
    client, _, _ = admin(backend)
    for hours in [0, 169]:
        result = client.post(
            "/api/auth/v1/staff/invitations",
            json={
                "email": "staff@example.test",
                "role": "payment_reviewer",
                "expires_in_hours": hours,
            },
            headers=csrf(client),
        )
        assert result.status_code == 422
