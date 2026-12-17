from dataclasses import dataclass

from google.cloud import storage


@dataclass(frozen=True)
class StoredObject:
    generation: int
    size: int
    content_type: str | None
    crc32c: str | None


class QuarantineStorage:
    """Storage boundary only; caller must authorize booking and validate upload policy first.

    No public HTTP upload/download endpoint until screening policies and metadata storage
    have been implemented. Completion metadata alone never implies content is safe.
    """

    def __init__(self, client: storage.Client, bucket: str) -> None:
        if not bucket:
            raise ValueError("A private quarantine bucket must be configured")
        self.bucket = client.bucket(bucket)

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
