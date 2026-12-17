"""Opt-in integration checks against the isolated PostgreSQL test database only."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.main import create_app
from app.models import Account
from tests.conftest import FakeIdentity, login

pytestmark = pytest.mark.skipif(
    not os.environ.get("THEATER_TEST_DATABASE_URL"),
    reason="Isolated PostgreSQL integration URL not configured",
)


def test_concurrent_first_login_and_persisted_sessions() -> None:
    url = os.environ["THEATER_TEST_DATABASE_URL"]
    assert "theater" in url  # Never invoke this test against an unidentified live database.
    engine = create_engine(url, pool_pre_ping=True)
    factory = sessionmaker(engine, expire_on_commit=False)
    provider = FakeIdentity()
    provider.identity = replace(provider.identity, uid="test-" + uuid4().hex)
    config = Settings(
        project_id="synthetic-project",
        database_url=SecretStr(url),
        csrf_secret=SecretStr("x" * 48),
        allowed_origins=["https://testserver"],
    )
    app = create_app(config, provider, factory)

    def sign_in() -> int:
        with TestClient(app, base_url="https://testserver") as client:
            result = login(client)
            assert client.get("/api/auth/v1/me").status_code == 200
            return result.status_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert list(workers.map(lambda _: sign_in(), range(2))) == [200, 200]
    with factory() as db:
        accounts = db.scalars(
            select(Account).where(Account.provider_uid == provider.identity.uid)
        ).all()
        assert len(accounts) == 1
        assert accounts[0].roles == ["customer"]
    with TestClient(app, base_url="https://testserver") as client:
        assert client.get("/health/ready").status_code == 200
    engine.dispose()
