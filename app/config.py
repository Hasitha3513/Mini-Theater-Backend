import os

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="THEATER_", env_file=".env", extra="ignore")

    project_id: str = ""
    tenant_id: str = ""
    database_url: SecretStr = SecretStr("")
    csrf_secret: SecretStr = SecretStr("")
    allowed_origins: list[str] = Field(default_factory=lambda: ["https://localhost:5173"])
    customer_session_seconds: int = Field(default=43200, ge=300, le=1209600)
    staff_session_seconds: int = Field(default=3600, ge=300, le=43200)
    recent_login_seconds: int = Field(default=300, ge=60, le=600)
    require_staff_mfa: bool = True
    quarantine_bucket: str = ""
    storage_signer_email: str = ""

    @model_validator(mode="after")
    def secure_configuration(self) -> "Settings":
        url = self.database_url.get_secret_value()
        if url and not url.startswith("postgresql+psycopg://"):
            raise ValueError(
                "Use PostgreSQL with the psycopg driver; no production SQLite fallback"
            )
        secret = self.csrf_secret.get_secret_value()
        if secret and len(secret) < 32:
            raise ValueError("CSRF secret must be at least 32 characters")
        if any(
            not origin.startswith("https://") or origin.endswith("/")
            for origin in self.allowed_origins
        ):
            raise ValueError("Allowed origins must be exact HTTPS origins without trailing slash")
        if os.environ.get("FIREBASE_AUTH_EMULATOR_HOST"):
            raise ValueError("Emulator credentials are not accepted by this runtime")
        return self

    @property
    def configured(self) -> bool:
        return bool(
            self.project_id
            and self.database_url.get_secret_value()
            and self.csrf_secret.get_secret_value()
        )
