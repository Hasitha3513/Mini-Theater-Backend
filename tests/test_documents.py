from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.adapters.gcs import StoredObject
from app.config import Settings
from app.documents import Upload
from app.main import create_app
from app.models import Base, now
from tests.conftest import FakeIdentity, login
from tests.test_auth import headers


class Storage:
    def __init__(self) -> None:
        self.obj = StoredObject(7, 100, "application/pdf", "checksum")
        self.bytes = b"%PDF-1.7 synthetic"
        self.downloads = 0

    def upload_url(self, key: str, content_type: str, size: int) -> str:
        assert key.startswith("quarantine/")
        return "https://storage.example.test/synthetic-signed-upload"

    def inspect(self, key: str) -> StoredObject:
        return self.obj

    def prefix(self, key: str, generation: int) -> bytes:
        assert generation == 7
        return self.bytes

    def download_url(self, key: str, generation: int) -> str:
        assert generation == 7
        self.downloads += 1
        return "https://storage.example.test/synthetic-signed-download"


class Scan:
    verdict: bool | None = True

    def clean(self, key: str, generation: int) -> bool | None:
        return self.verdict


class ConfirmationFixture:
    def __init__(self):
        self.receipts = {}

    def confirmed(self, refund_id):
        return self.receipts.get(refund_id)


@pytest.fixture
def documents():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    provider, storage, scan = FakeIdentity(), Storage(), Scan()
    cfg = Settings(
        project_id="synthetic-project",
        quarantine_bucket="synthetic-private",
        database_url=SecretStr("postgresql+psycopg://unused/unused"),
        csrf_secret=SecretStr("x" * 48),
        allowed_origins=["https://testserver"],
    )
    confirmations = ConfirmationFixture()
    app = create_app(cfg, provider, factory, storage, scan, refund_confirmation=confirmations)
    app.state.confirmations = confirmations
    with TestClient(app, base_url="https://testserver") as client:
        yield client, factory, provider, storage, scan
    engine.dispose()


def intent(client):
    return client.post(
        "/api/business/v1/uploads",
        headers=headers(client),
        json={
            "purpose": "identity_front",
            "content_type": "application/pdf",
            "size": 100,
            "synthetic_document": True,
        },
    )


def test_auth_csrf_policy_and_extra_fields(documents):
    c, *_ = documents
    assert c.get("/api/business/v1/uploads").status_code == 401
    login(c)
    assert c.post("/api/business/v1/uploads", json={}).status_code == 403
    for data in [
        {"size": 0},
        {"size": 5242881},
        {"content_type": "text/html"},
        {"synthetic_document": False},
        {"object_key": "other"},
    ]:
        body = {
            "purpose": "identity_front",
            "content_type": "application/pdf",
            "size": 100,
            "synthetic_document": True,
            **data,
        }
        assert c.post("/api/business/v1/uploads", headers=headers(c), json=body).status_code == 422


def test_owner_isolation_and_no_secret_persistence(documents):
    c, factory, provider, _, _ = documents
    login(c)
    row = intent(c).json()
    assert "upload_url" in row
    assert "upload_url" not in c.get("/api/business/v1/uploads").text
    with factory() as db:
        assert db.get(Upload, row["id"]).object_key.endswith(row["id"])
    provider.identity = replace(provider.identity, uid="another", email="other@example.test")
    login(c)
    assert (
        c.post(f"/api/business/v1/uploads/{row['id']}/complete", headers=headers(c)).status_code
        == 404
    )


@pytest.mark.parametrize(
    "verdict,expected", [(True, "READY"), (False, "REJECTED"), (None, "QUARANTINED")]
)
def test_scan_boundary_and_idempotency(documents, verdict, expected):
    c, _, _, storage, scan = documents
    login(c)
    scan.verdict = verdict
    row = intent(c).json()
    url = f"/api/business/v1/uploads/{row['id']}"
    assert c.post(url + "/complete", headers=headers(c)).json()["status"] == expected
    assert c.post(url + "/complete", headers=headers(c)).json()["status"] == expected
    response = c.post(url + "/download", headers=headers(c))
    assert response.status_code == (200 if verdict is True else 409)
    assert storage.downloads == (1 if verdict is True else 0)


@pytest.mark.parametrize("change", ["size", "type", "signature", "checksum"])
def test_object_spoofing_rejected(documents, change):
    c, _, _, storage, _ = documents
    login(c)
    row = intent(c).json()
    if change == "size":
        storage.obj = replace(storage.obj, size=101)
    if change == "type":
        storage.obj = replace(storage.obj, content_type="text/html")
    if change == "signature":
        storage.bytes = b"<script>"
    if change == "checksum":
        storage.obj = replace(storage.obj, crc32c=None)
    assert (
        c.post(f"/api/business/v1/uploads/{row['id']}/complete", headers=headers(c)).json()[
            "status"
        ]
        == "REJECTED"
    )


def test_expiry_cancel_and_upload_limit(documents):
    c, factory, *_ = documents
    login(c)
    row = intent(c).json()
    with factory() as db:
        db.get(Upload, row["id"]).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert (
        c.post(f"/api/business/v1/uploads/{row['id']}/complete", headers=headers(c)).json()[
            "status"
        ]
        == "EXPIRED"
    )
    for _ in range(10):
        assert intent(c).status_code == 201
    assert intent(c).status_code == 429
    last = c.get("/api/business/v1/uploads").json()[0]
    assert (
        c.post(f"/api/business/v1/uploads/{last['id']}/cancel", headers=headers(c)).json()["status"]
        == "CANCELLED"
    )


def test_quarantined_document_can_be_rescanned_without_changing_generation(documents):
    c, factory, _, storage, scan = documents
    login(c)
    scan.verdict = None
    row = intent(c).json()
    url = f"/api/business/v1/uploads/{row['id']}/complete"
    assert c.post(url, headers=headers(c)).json()["status"] == "QUARANTINED"
    scan.verdict = True
    assert c.post(url, headers=headers(c)).json()["status"] == "READY"
    with factory() as db:
        assert db.get(Upload, row["id"]).generation == 7
