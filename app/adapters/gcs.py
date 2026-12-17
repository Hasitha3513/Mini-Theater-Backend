from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast

from google.auth.credentials import Credentials
from google.auth.transport.requests import Request
from google.cloud import storage


@dataclass(frozen=True)
class StoredObject:
    generation: int
    size: int
    content_type: str | None
    crc32c: str | None


class QuarantineStorage:
    """Storage boundary only; caller must authorize booking and validate upload policy first.

    Document API owns metadata and quarantine policy. Completion metadata alone never
    implies content is safe. Large screening-video policies remain separate pending work.
    """

    def __init__(
        self,
        client: storage.Client,
        bucket: str,
        signer_email: str = "",
        credentials: Credentials | None = None,
    ) -> None:
        if not bucket:
            raise ValueError("A private quarantine bucket must be configured")
        self.bucket = client.bucket(bucket)
        self.signer_email = signer_email
        self.credentials = credentials

    def begin_resumable(self, object_key: str, content_type: str, size: int, origin: str) -> str:
        if not object_key.startswith("quarantine/") or ".." in object_key or size <= 0:
            raise ValueError("Use a generated quarantine key and positive byte length")
        blob = self.bucket.blob(object_key)
        return str(
            blob.create_resumable_upload_session(
                content_type=content_type,
                size=size,
                origin=origin,
                if_generation_match=0,
                timeout=30,
            )
        )

    def inspect(self, object_key: str) -> StoredObject:
        blob = self.bucket.blob(object_key)
        blob.reload(timeout=30)
        if blob.generation is None or blob.size is None:
            raise ValueError("Object upload is incomplete")
        return StoredObject(int(blob.generation), int(blob.size), blob.content_type, blob.crc32c)

    def require_private(self) -> None:
        self.bucket.reload(timeout=30)
        policy = self.bucket.iam_configuration
        if (
            policy.uniform_bucket_level_access_enabled is not True
            or policy.public_access_prevention != "enforced"
        ):
            raise ValueError("Private bucket requires uniform access and public access prevention")

    def signing_options(self) -> dict[str, Any]:
        if not self.signer_email:
            # Local key-backed ADC may sign directly. No key is loaded by this adapter.
            return {}
        if self.credentials is None:
            raise ValueError("Workload signing credentials are not configured")
        if not self.credentials.valid:
            cast(Callable[[Request], None], self.credentials.refresh)(Request())
        return {"service_account_email": self.signer_email, "access_token": self.credentials.token}

    def upload_url(self, key: str, content_type: str, size: int) -> str:
        from datetime import timedelta

        self.require_private()

        return str(
            self.bucket.blob(key).generate_signed_url(
                **self.signing_options(),
                version="v4",
                expiration=timedelta(minutes=10),
                method="PUT",
                content_type=content_type,
                headers={"x-goog-if-generation-match": "0", "Content-Length": str(size)},
            )
        )

    def prefix(self, key: str, generation: int) -> bytes:
        return bytes(
            self.bucket.blob(key, generation=generation).download_as_bytes(
                start=0,
                end=31,
                if_generation_match=generation,
                timeout=30,
            )
        )

    def download_url(self, key: str, generation: int) -> str:
        from datetime import timedelta

        self.require_private()

        return str(
            self.bucket.blob(key, generation=generation).generate_signed_url(
                **self.signing_options(),
                version="v4",
                expiration=timedelta(minutes=2),
                method="GET",
                response_disposition="attachment",
                query_parameters={"generation": str(generation)},
            )
        )
