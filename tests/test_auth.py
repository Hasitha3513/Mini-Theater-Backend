from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.errors import ServiceError
from app.main import create_app
from app.models import Account, AuditEvent, LoginSession, now
from app.security import CSRF_COOKIE, SESSION_COOKIE, digest
from tests.conftest import FakeIdentity, login

Backend = tuple[TestClient, FakeIdentity, sessionmaker[Session]]


def headers(client: TestClient) -> dict[str, str]:
    return {"Origin": "https://testserver", "X-CSRF-Token": client.cookies[CSRF_COOKIE]}


def test_unconfigured_fails_closed() -> None:
    client = TestClient(create_app(Settings()))
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 503
    assert client.get("/api/auth/v1/me").status_code == 503


def test_session_exchange_and_cookie_flags(backend: Backend) -> None:
    client, _, factory = backend
    result = login(client)
    assert result.status_code == 200
    assert result.json()["roles"] == ["customer"]
    cookie = result.headers["set-cookie"]
    for flag in ["Secure", "HttpOnly", "SameSite=lax", "Path=/"]:
        assert flag in cookie
    assert "Domain=" not in cookie
    assert client.get("/api/auth/v1/me").status_code == 200
    with factory() as db:
        record = db.scalar(select(LoginSession))
        assert record.digest == digest(client.cookies[SESSION_COOKIE])
        assert record.digest != client.cookies[SESSION_COOKIE]
        assert db.scalar(select(AuditEvent)).action == "session_created"


def test_account_provisioning_is_idempotent(backend: Backend) -> None:
    client, _, factory = backend
    login(client)
    login(client)
    with factory() as db:
        assert len(db.scalars(select(Account)).all()) == 1
        assert len(db.scalars(select(LoginSession)).all()) == 2


@pytest.mark.parametrize("code,status", [("invalid_identity", 401), ("identity_unavailable", 503)])
def test_provider_failure(backend: Backend, code: str, status: int) -> None:
    client, provider, _ = backend
    provider.failure = ServiceError(status, code, "Safe error")
    assert login(client).status_code == status


def test_recent_login_required(backend: Backend) -> None:
    client, provider, _ = backend
    provider.identity = replace(provider.identity, auth_time=int(now().timestamp()) - 601)
    assert login(client).status_code == 401


def test_unverified_email_denied(backend: Backend) -> None:
    client, provider, _ = backend
    provider.identity = replace(provider.identity, email_verified=False)
    assert login(client).status_code == 403


def test_client_roles_cannot_escalate(backend: Backend) -> None:
    client, _, _ = backend
    token = client.get("/api/auth/v1/csrf").json()["csrf_token"]
    result = client.post(
        "/api/auth/v1/session",
        json={"id_token": "synthetic-id-token", "roles": ["super_admin"]},
        headers={"Origin": "https://testserver", "X-CSRF-Token": token},
    )
    assert result.status_code == 422
    login(client)
    assert client.get("/api/auth/v1/staff/access").status_code == 403


def test_missing_session_and_demo_header_denied(backend: Backend) -> None:
    client, _, _ = backend
    assert (
        client.get("/api/auth/v1/me", headers={"X-Demo-Persona": "admin:super"}).status_code == 401
    )


@pytest.mark.parametrize(
    "origin,token", [("https://evil.test", "valid"), ("https://testserver", "wrong"), ("", "valid")]
)
def test_csrf_and_origin_rejection(backend: Backend, origin: str, token: str) -> None:
    client, _, _ = backend
    actual = client.get("/api/auth/v1/csrf").json()["csrf_token"]
    result = client.post(
        "/api/auth/v1/session",
        json={"id_token": "synthetic-id-token"},
        headers={"Origin": origin, "X-CSRF-Token": actual if token == "valid" else token},
    )
    assert result.status_code == 403


def test_logout_revokes_cookie_replay(backend: Backend) -> None:
    client, _, _ = backend
    login(client)
    cookie = client.cookies[SESSION_COOKIE]
    assert client.delete("/api/auth/v1/session", headers=headers(client)).status_code == 200
    client.cookies.set(SESSION_COOKIE, cookie)
    assert client.get("/api/auth/v1/me").status_code == 401


def test_global_logout_blocks_old_id_token(backend: Backend) -> None:
    client, provider, _ = backend
    login(client)
    assert (
        client.post("/api/auth/v1/sessions/revoke-all", headers=headers(client)).status_code == 200
    )
    assert provider.revoked
    assert login(client).status_code == 401


def test_account_suspension_applies_immediately(backend: Backend) -> None:
    client, _, factory = backend
    login(client)
    with factory() as db:
        account = db.scalar(select(Account))
        account.active = False
        db.commit()
    assert client.get("/api/auth/v1/me").status_code == 403


def test_expired_application_session(backend: Backend) -> None:
    client, _, factory = backend
    login(client)
    with factory() as db:
        db.scalar(select(LoginSession)).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert client.get("/api/auth/v1/me").status_code == 401


def test_staff_requires_mfa_and_server_owned_role(backend: Backend) -> None:
    client, provider, factory = backend
    login(client)
    with factory() as db:
        db.scalar(select(Account)).roles = ["payment_reviewer"]
        db.commit()
    assert client.get("/api/auth/v1/staff/access").status_code == 403
    provider.identity = replace(provider.identity, second_factor=True)
    assert client.get("/api/auth/v1/staff/access").status_code == 200
    with factory() as db:
        db.scalar(select(Account)).roles = ["customer"]
        db.commit()
    assert client.get("/api/auth/v1/staff/access").status_code == 403


def test_validation_does_not_echo_credential(backend: Backend) -> None:
    client, _, _ = backend
    client.get("/api/auth/v1/csrf")
    result = client.post(
        "/api/auth/v1/session", json={"id_token": "secret" * 10000}, headers=headers(client)
    )
    assert result.status_code == 422
    assert "secret" not in result.text


def test_current_account_binding_is_checked(backend: Backend) -> None:
    client, provider, _ = backend
    login(client)
    provider.identity = replace(provider.identity, uid="different-customer")
    assert client.get("/api/auth/v1/me").status_code == 401


def test_readiness_checks_schema(backend: Backend) -> None:
    client, _, _ = backend
    assert client.get("/health/ready").status_code == 200
