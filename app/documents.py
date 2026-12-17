"""Private document lifecycle. Metadata validation is never a malware-safety verdict."""

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, BigInteger, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.adapters.gcs import StoredObject
from app.errors import ServiceError
from app.models import Base, identifier, now

MAX_BYTES = 5 * 1024 * 1024
TYPES = {
    "identity_front": {"image/jpeg", "image/png", "application/pdf"},
    "identity_back": {"image/jpeg", "image/png", "application/pdf"},
    "payment_slip": {"image/jpeg", "image/png", "image/webp", "application/pdf"},
}


class Upload(Base):
    __tablename__ = "document_uploads"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    owner_id: Mapped[str] = mapped_column(ForeignKey("accounts.id"), index=True)
    purpose: Mapped[str] = mapped_column(String(24))
    bucket: Mapped[str] = mapped_column(String(222))
    object_key: Mapped[str] = mapped_column(String(200), unique=True)
    content_type: Mapped[str] = mapped_column(String(80))
    size: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(32), default="INITIATED")
    generation: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    crc32c: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    validation: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)


class UploadInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    purpose: str
    content_type: str
    size: int = Field(gt=0, le=MAX_BYTES, strict=True)
    synthetic_document: bool


class DocumentStorage(Protocol):
    def upload_url(self, key: str, content_type: str, size: int) -> str: ...
    def inspect(self, key: str) -> StoredObject: ...
    def prefix(self, key: str, generation: int) -> bytes: ...
    def download_url(self, key: str, generation: int) -> str: ...


class Scanner(Protocol):
    def clean(self, key: str, generation: int) -> bool | None: ...


class UnavailableScanner:
    def clean(self, key: str, generation: int) -> None:
        return None


def signature(data: bytes, mime: str) -> bool:
    return {
        "image/jpeg": data.startswith(b"\xff\xd8\xff"),
        "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "application/pdf": data.startswith(b"%PDF-"),
        "image/webp": data[:4] == b"RIFF" and data[8:12] == b"WEBP",
    }.get(mime, False)


def begin(
    db: Session, owner: str, body: UploadInput, bucket: str, storage: DocumentStorage
) -> tuple[Upload, str]:
    if not bucket:
        raise ServiceError(
            503, "storage_unconfigured", "Private document storage is not configured"
        )
    if not body.synthetic_document or body.content_type not in TYPES.get(body.purpose, set()):
        raise ServiceError(
            422, "document_policy", "Use a supported synthetic demonstration document"
        )
    upload_id = identifier()
    key = "quarantine/" + owner + "/" + upload_id
    # URL is never persisted, logged or accepted from the client.
    url = storage.upload_url(key, body.content_type, body.size)
    row = Upload(
        id=upload_id,
        owner_id=owner,
        purpose=body.purpose,
        bucket=bucket,
        object_key=key,
        content_type=body.content_type,
        size=body.size,
        expires_at=now() + timedelta(minutes=10),
    )
    db.add(row)
    db.commit()
    return row, url


def finalize(db: Session, row: Upload, storage: DocumentStorage, scanner: Scanner) -> Upload:
    from app.main import aware

    if row.status == "QUARANTINED" and row.generation is not None:
        verdict = scanner.clean(row.object_key, row.generation)
        if verdict is not None:
            row.status = "READY" if verdict else "REJECTED"
            row.validation = {**row.validation, "scan": "clean" if verdict else "not_clean"}
            db.commit()
        return row
    if row.status != "INITIATED":
        return row
    if aware(row.expires_at) <= now():
        row.status = "EXPIRED"
    else:
        obj = storage.inspect(row.object_key)
        if obj.size != row.size or obj.content_type != row.content_type or not obj.crc32c:
            row.status = "REJECTED"
        elif not signature(storage.prefix(row.object_key, obj.generation), row.content_type):
            row.status = "REJECTED"
        else:
            row.generation = obj.generation
            row.crc32c = obj.crc32c
            verdict = scanner.clean(row.object_key, obj.generation)
            row.status = (
                "READY" if verdict is True else "REJECTED" if verdict is False else "QUARANTINED"
            )
            row.validation = {
                "metadata": "validated",
                "signature": "validated",
                "scan": "clean" if verdict is True else "not_clean",
            }
    db.commit()
    return row


def install_documents(
    app: object,
    config: object,
    database: Callable[..., Iterator[Session]],
    current: Callable[..., object],
    csrf: Callable[..., None],
    storage: DocumentStorage | None,
    scanner: Scanner | None,
) -> None:
    # Dependencies are supplied by the auth application, never duplicated.
    from functools import lru_cache
    from typing import Annotated

    import google.auth
    from fastapi import Depends, FastAPI, Query, Response
    from google.cloud import storage as gcs
    from sqlalchemy import select

    from app.adapters.gcs import QuarantineStorage
    from app.config import Settings
    from app.identity import Identity
    from app.models import Account, LoginSession

    assert isinstance(app, FastAPI)
    assert isinstance(config, Settings)
    Db = Annotated[Session, Depends(database)]
    Current = Annotated[tuple[Account, LoginSession, Identity], Depends(current)]

    @lru_cache(maxsize=1)
    def backend() -> DocumentStorage:
        if storage:
            return storage
        if not config.quarantine_bucket:
            raise ServiceError(503, "storage_unconfigured", "Private storage is unavailable")
        try:
            credentials, _ = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            return QuarantineStorage(
                gcs.Client(project=config.project_id, credentials=credentials),
                config.quarantine_bucket,
                config.storage_signer_email,
                credentials,
            )

        except Exception:
            raise ServiceError(
                503, "storage_unavailable", "Private storage is unavailable"
            ) from None

    def accessible(db: Session, upload_id: str, actor: Account, review: bool = False) -> Upload:
        row = db.scalar(select(Upload).where(Upload.id == upload_id).with_for_update())
        if row is None:
            raise ServiceError(404, "document_missing", "Document not found")
        privileged = "super_admin" in actor.roles or (
            row.purpose == "payment_slip" and "payment_reviewer" in actor.roles
        )
        if row.owner_id != actor.id and not (review and privileged):
            raise ServiceError(404, "document_missing", "Document not found")
        if row.bucket != config.quarantine_bucket:
            raise ServiceError(
                503, "storage_configuration_changed", "Document storage requires review"
            )
        return row

    def view(row: Upload) -> dict[str, object]:
        from app.main import aware

        state = row.status
        if state == "INITIATED" and aware(row.expires_at) <= now():
            state = "EXPIRED"
        return {
            "id": row.id,
            "purpose": row.purpose,
            "status": state,
            "size": row.size,
            "content_type": row.content_type,
            "expires_at": aware(row.expires_at),
            "validation": row.validation,
        }

    @app.post("/api/business/v1/uploads", dependencies=[Depends(csrf)], status_code=201)
    def initiate(
        body: UploadInput, db: Db, actor: Current, response: Response
    ) -> dict[str, object]:
        db.refresh(actor[0], with_for_update=True)
        active = db.scalars(
            select(Upload).where(
                Upload.owner_id == actor[0].id,
                Upload.status == "INITIATED",
                Upload.expires_at > now(),
            )
        ).all()
        if len(active) >= 10:
            raise ServiceError(
                429, "upload_limit", "Finish existing uploads before starting another"
            )
        try:
            row, url = begin(db, actor[0].id, body, config.quarantine_bucket, backend())
        except ServiceError:
            raise
        except Exception:
            raise ServiceError(
                503, "storage_unavailable", "Private upload could not start"
            ) from None
        response.headers["Cache-Control"] = "no-store"
        return {
            **view(row),
            "upload_url": url,
            "method": "PUT",
            "headers": {"Content-Type": row.content_type, "x-goog-if-generation-match": "0"},
        }

    @app.get("/api/business/v1/uploads")
    def uploads(
        db: Db,
        actor: Current,
        response: Response,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, object]]:
        response.headers["Cache-Control"] = "no-store"
        rows = db.scalars(
            select(Upload)
            .where(Upload.owner_id == actor[0].id)
            .order_by(Upload.created_at.desc(), Upload.id)
            .limit(limit)
            .offset(offset)
        )
        return [view(row) for row in rows]

    @app.post("/api/business/v1/uploads/{upload_id}/complete", dependencies=[Depends(csrf)])
    def complete(upload_id: str, db: Db, actor: Current, response: Response) -> dict[str, object]:
        row = accessible(db, upload_id, actor[0])
        try:
            finalize(db, row, backend(), scanner or UnavailableScanner())
        except ServiceError:
            raise
        except Exception:
            raise ServiceError(
                503, "upload_incomplete", "Upload is incomplete or storage is unavailable"
            ) from None
        response.headers["Cache-Control"] = "no-store"
        return view(row)

    @app.post("/api/business/v1/uploads/{upload_id}/cancel", dependencies=[Depends(csrf)])
    def cancel(upload_id: str, db: Db, actor: Current) -> dict[str, object]:
        row = accessible(db, upload_id, actor[0])
        if row.status in {"INITIATED", "QUARANTINED"}:
            row.status = "CANCELLED"
            db.commit()
        return view(row)

    @app.post("/api/business/v1/uploads/{upload_id}/download", dependencies=[Depends(csrf)])
    def download(upload_id: str, db: Db, actor: Current, response: Response) -> dict[str, str]:
        row = accessible(db, upload_id, actor[0], review=True)
        if row.status != "READY" or row.generation is None:
            raise ServiceError(409, "document_quarantined", "Document is not cleared for download")
        try:
            # Pin downloads to the validated generation; replacement cannot inherit approval.
            url = backend().download_url(row.object_key, row.generation)
        except Exception:
            raise ServiceError(
                503, "storage_unavailable", "Private download is unavailable"
            ) from None
        response.headers["Cache-Control"] = "no-store"
        return {"download_url": url, "expires_in_seconds": "120"}
