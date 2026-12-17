from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.errors import ServiceError
from app.identity import Identity
from app.main import create_app
from app.models import Base


class FakeIdentity:
    def __init__(self) -> None:
        self.identity = Identity(
            "synthetic-uid",
            "customer@example.test",
            True,
            int(datetime.now(UTC).timestamp()),
            False,
        )
        self.failure: ServiceError | None = None
        self.revoked = False
        self.created = 0
        self.session_prefix = uuid4().hex

    def verify_id_token(self, token: str) -> Identity:
        if self.failure:
            raise self.failure
        if token != "synthetic-id-token":
            raise ServiceError(401, "invalid_identity", "Authentication is invalid")
        return self.identity

    def create_session(self, token: str, seconds: int) -> str:
        self.created += 1
        return "synthetic-session-" + self.session_prefix + "-" + str(self.created)

    def verify_session(self, cookie: str) -> Identity:
        if self.failure:
            raise self.failure
        return self.identity

    def revoke_sessions(self, uid: str) -> None:
        self.revoked = True


@pytest.fixture
def backend() -> Iterator[tuple[TestClient, FakeIdentity, sessionmaker[Session]]]:
    # SQLite is a unit-test double only. Runtime Settings explicitly rejects it.
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    settings = Settings(
        project_id="synthetic-project",
        database_url=SecretStr("postgresql+psycopg://unused:unused@localhost/unused"),
        csrf_secret=SecretStr("x" * 48),
        allowed_origins=["https://testserver"],
    )
    provider = FakeIdentity()
    with TestClient(
        create_app(settings, provider, factory), base_url="https://testserver"
    ) as client:
        yield client, provider, factory
    engine.dispose()


def login(client: TestClient) -> object:
    csrf = client.get("/api/auth/v1/csrf").json()["csrf_token"]
    return client.post(
        "/api/auth/v1/session",
        json={"id_token": "synthetic-id-token"},
        headers={"Origin": "https://testserver", "X-CSRF-Token": csrf},
    )
