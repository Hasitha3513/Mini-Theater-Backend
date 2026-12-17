from unittest.mock import MagicMock, patch

import pytest
from firebase_admin import auth, exceptions
from google.auth.exceptions import DefaultCredentialsError
from pydantic import SecretStr, ValidationError

from app.adapters.gcp_identity import GcpIdentityProvider
from app.adapters.gcs import QuarantineStorage
from app.config import Settings
from app.errors import ServiceError


def provider(tenant: str = "") -> GcpIdentityProvider:
    with (
        patch("app.adapters.gcp_identity.firebase_admin.initialize_app"),
        patch("app.adapters.gcp_identity.tenant_mgt.auth_for_tenant"),
    ):
        return GcpIdentityProvider(Settings(project_id="synthetic-project", tenant_id=tenant))


def claims() -> dict[str, object]:
    return {
        "sub": "fictional-uid",
        "email": "demo@example.test",
        "email_verified": True,
        "auth_time": 1,
        "firebase": {},
    }


def test_sdk_verification_checks_revocation() -> None:
    sdk = provider()
    with patch("app.adapters.gcp_identity.auth.verify_id_token", return_value=claims()) as verify:
        assert sdk.verify_id_token("fictional-token").uid == "fictional-uid"
        assert verify.call_args.kwargs["check_revoked"] is True
        assert verify.call_args.kwargs["app"] is sdk.app


@pytest.mark.parametrize(
    "error",
    [
        auth.ExpiredIdTokenError("expired", None),
        auth.RevokedIdTokenError("revoked"),
        auth.InvalidIdTokenError("wrong-project"),
        auth.UserDisabledError("disabled"),
    ],
)
def test_sdk_invalid_identity_returns_401(error: Exception) -> None:
    sdk = provider()
    with patch("app.adapters.gcp_identity.auth.verify_id_token", side_effect=error):
        with pytest.raises(ServiceError) as result:
            sdk.verify_id_token("fictional-token")
        assert result.value.status == 401


@pytest.mark.parametrize(
    "error", [DefaultCredentialsError("missing ADC"), exceptions.UnavailableError("offline")]
)
def test_sdk_outage_returns_503(error: Exception) -> None:
    sdk = provider()
    with patch("app.adapters.gcp_identity.auth.verify_id_token", side_effect=error):
        with pytest.raises(ServiceError) as result:
            sdk.verify_id_token("fictional-token")
        assert result.value.status == 503


def test_unexpected_tenant_is_rejected() -> None:
    sdk = provider()
    data = {**claims(), "firebase": {"tenant": "unconfigured-tenant"}}
    with patch("app.adapters.gcp_identity.auth.verify_id_token", return_value=data):
        with pytest.raises(ServiceError):
            sdk.verify_id_token("fictional-token")


def test_tenant_specific_sdk_is_used() -> None:
    sdk = provider("configured-tenant")
    sdk.tenant.verify_id_token.return_value = {
        **claims(),
        "firebase": {"tenant": "configured-tenant"},
    }
    sdk.verify_id_token("fictional-token")
    sdk.tenant.verify_id_token.assert_called_once_with("fictional-token", check_revoked=True)


def test_gcs_upload_prevents_overwrite_and_sets_size_origin() -> None:
    client = MagicMock()
    blob = client.bucket.return_value.blob.return_value
    blob.create_resumable_upload_session.return_value = "https://storage.example.test/session"
    storage = QuarantineStorage(client, "private-fictional-quarantine")
    assert storage.begin_resumable(
        "quarantine/random-id", "video/mp4", 1024, "https://frontend.example.test"
    ).startswith("https://")
    kwargs = blob.create_resumable_upload_session.call_args.kwargs
    assert kwargs["size"] == 1024
    assert kwargs["if_generation_match"] == 0
    assert kwargs["origin"] == "https://frontend.example.test"


@pytest.mark.parametrize(
    "key,size", [("public/file", 100), ("quarantine/../file", 100), ("quarantine/fictional", 0)]
)
def test_gcs_invalid_intent_rejected(key: str, size: int) -> None:
    storage = QuarantineStorage(MagicMock(), "private-fictional-quarantine")
    with pytest.raises(ValueError):
        storage.begin_resumable(key, "video/mp4", size, "https://frontend.example.test")


def test_runtime_rejects_sqlite_and_short_secret() -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=SecretStr("sqlite:///local.db"))
    with pytest.raises(ValidationError):
        Settings(csrf_secret=SecretStr("short"))


def test_runtime_rejects_emulator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FIREBASE_AUTH_EMULATOR_HOST", "localhost:9099")
    with pytest.raises(ValidationError):
        Settings()


def test_document_signed_urls_are_nonoverwriting_sized_and_generation_pinned() -> None:
    client = MagicMock()
    client.bucket.return_value.iam_configuration.uniform_bucket_level_access_enabled = True
    client.bucket.return_value.iam_configuration.public_access_prevention = "enforced"
    adapter = QuarantineStorage(client, "private-fictional-quarantine")
    adapter.upload_url("quarantine/generated", "application/pdf", 100)
    args = client.bucket.return_value.blob.return_value.generate_signed_url.call_args.kwargs
    assert args["headers"] == {"x-goog-if-generation-match": "0", "Content-Length": "100"}
    assert args["method"] == "PUT"
    adapter.download_url("quarantine/generated", 42)
    args = client.bucket.return_value.blob.return_value.generate_signed_url.call_args.kwargs
    assert args["query_parameters"] == {"generation": "42"}
    assert args["response_disposition"] == "attachment"


def test_workload_signing_uses_explicit_identity_without_embedded_key() -> None:
    credentials = MagicMock()
    credentials.valid = True
    credentials.token = "synthetic-workload-access-token"
    storage = QuarantineStorage(
        MagicMock(),
        "private-fictional-quarantine",
        "synthetic@example.iam.gserviceaccount.com",
        credentials,
    )
    assert storage.signing_options() == {
        "service_account_email": "synthetic@example.iam.gserviceaccount.com",
        "access_token": "synthetic-workload-access-token",
    }


@pytest.mark.parametrize("uniform,prevention", [(False, "enforced"), (True, "inherited")])
def test_document_signing_refuses_unconfirmed_private_bucket(uniform, prevention):
    client = MagicMock()
    client.bucket.return_value.iam_configuration.uniform_bucket_level_access_enabled = uniform
    client.bucket.return_value.iam_configuration.public_access_prevention = prevention
    adapter = QuarantineStorage(client, "private-fictional-quarantine")
    with pytest.raises(ValueError):
        adapter.upload_url("quarantine/generated", "application/pdf", 100)
    client.bucket.return_value.blob.return_value.generate_signed_url.assert_not_called()
