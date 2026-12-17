"""Representative persistent business catalogues and append-only manual journal entries.

These are deliberately not represented as complete marketing/CMS/accounting engines.
"""

from collections.abc import Callable, Iterator
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Query
from pydantic import Field
from sqlalchemy import JSON, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app import business as b
from app.config import Settings
from app.identity import Identity
from app.models import Account, Base, LoginSession, identifier
from app.onboarding import administrator

KINDS = {
    "room-categories",
    "services",
    "advertisements",
    "offers",
    "promotions",
    "discounts",
    "membership-benefits",
    "membership-tiers",
    "inventory",
    "room-layouts",
    "content",
    "notification-templates",
}


PUBLIC_KINDS = {"content", "offers"}


class Catalogue(Base):
    __tablename__ = "business_catalogues"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=identifier)
    project_id: Mapped[str] = mapped_column(String(128))
    tenant_id: Mapped[str] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(40), index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON)
    published: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class CatalogueInput(b.Strict):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=2000)
    active: bool = False
    # Structured plain text only. No arbitrary executable HTML/JS or external CTA.


class Journal(b.Strict):
    kind: Literal["income", "expense"]
    amount_minor: int = Field(gt=0, le=1000000000, strict=True)
    description: str = Field(min_length=1, max_length=1000)
    category: str = Field(min_length=1, max_length=100)
    idempotency_key: str = Field(pattern=r"^[A-Za-z0-9-]{8,80}$")
    simulated: Literal[True]


def install_operations(
    app: FastAPI,
    config: Settings,
    database: Callable[..., Iterator[Session]],
    current: Callable[..., object],
    csrf: Callable[..., None],
) -> None:
    Db = Annotated[Session, Depends(database)]
    Current = Annotated[tuple[Account, LoginSession, Identity], Depends(current)]

    def admin(db: Session, actor: tuple[Account, LoginSession, Identity]) -> None:
        administrator(db, actor[0].id, actor[2], config)

    @app.get("/api/business/v1/catalogues/{kind}/published")
    def public_catalogue(
        kind: Literal["content", "offers"],
        db: Db,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        rows = db.scalars(
            select(Catalogue)
            .where(
                Catalogue.project_id == config.project_id,
                Catalogue.tenant_id == config.tenant_id,
                Catalogue.kind == kind,
                Catalogue.published["active"].as_boolean().is_(True),
            )
            .order_by(Catalogue.id)
            .limit(limit)
            .offset(offset)
        )
        return [
            {
                "id": row.id,
                "name": row.published["name"],
                "description": row.published["description"],
            }
            for row in rows
        ]

    @app.get("/api/business/v1/admin/catalogues/{kind}")
    def catalogue(
        kind: str,
        db: Db,
        actor: Current,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
        q: str = Query("", max_length=120),
    ) -> dict[str, Any]:
        admin(db, actor)
        if kind not in KINDS:
            b.fail("catalogue_missing", "Unknown representative catalogue", 404)
        query = select(Catalogue).where(
            Catalogue.project_id == config.project_id,
            Catalogue.tenant_id == config.tenant_id,
            Catalogue.kind == kind,
        )
        if q.strip():
            query = query.where(
                Catalogue.data["name"].as_string().icontains(q.strip(), autoescape=True)
            )
        rows = db.scalars(query.order_by(Catalogue.id).limit(limit).offset(offset))
        return {
            "coverage": "CONNECTED" if kind in PUBLIC_KINDS else "REPRESENTATIVE",
            "operational_engine_connected": kind in PUBLIC_KINDS,
            "records": [{"id": r.id, "draft": r.data, "published": r.published} for r in rows],
        }

    @app.post("/api/business/v1/admin/catalogues/{kind}", dependencies=[Depends(csrf)])
    def create(kind: str, body: CatalogueInput, db: Db, actor: Current) -> dict[str, Any]:
        admin(db, actor)
        if kind not in KINDS:
            b.fail("catalogue_missing", "Unknown representative catalogue", 404)
        row = Catalogue(
            project_id=config.project_id,
            tenant_id=config.tenant_id,
            kind=kind,
            data=body.model_dump(),
        )
        db.add(row)
        db.flush()
        b.event(
            db, identifier(), actor[0].id, "catalogue_created", data={"id": row.id, "kind": kind}
        )
        db.commit()
        return {"id": row.id, "draft": row.data, "published": row.published}

    @app.post("/api/business/v1/admin/catalogues/{kind}/{record_id}", dependencies=[Depends(csrf)])
    def update(
        kind: str, record_id: str, body: CatalogueInput, db: Db, actor: Current
    ) -> dict[str, Any]:
        admin(db, actor)
        row = db.scalar(
            select(Catalogue)
            .where(
                Catalogue.id == record_id,
                Catalogue.kind == kind,
                Catalogue.project_id == config.project_id,
                Catalogue.tenant_id == config.tenant_id,
            )
            .with_for_update()
        )
        if row is None:
            b.fail("catalogue_missing", "Record not found", 404)
        assert row is not None
        row.data = body.model_dump()
        db.commit()
        return {"id": row.id, "draft": row.data, "published": row.published}

    @app.post(
        "/api/business/v1/admin/catalogues/{kind}/{record_id}/publish", dependencies=[Depends(csrf)]
    )
    def publish(kind: str, record_id: str, db: Db, actor: Current) -> dict[str, Any]:
        admin(db, actor)
        row = db.scalar(
            select(Catalogue)
            .where(
                Catalogue.id == record_id,
                Catalogue.kind == kind,
                Catalogue.project_id == config.project_id,
                Catalogue.tenant_id == config.tenant_id,
            )
            .with_for_update()
        )
        if row is None:
            b.fail("catalogue_missing", "Record not found", 404)
        assert row is not None
        row.published = dict(row.data)
        b.event(db, identifier(), actor[0].id, "catalogue_published", data={"id": row.id})
        db.commit()
        return {
            "id": row.id,
            "published": row.published,
            "operational_engine_connected": kind in PUBLIC_KINDS,
        }

    @app.post("/api/business/v1/admin/journal", dependencies=[Depends(csrf)])
    def journal(body: Journal, db: Db, actor: Current) -> dict[str, Any]:
        admin(db, actor)
        key = "manual:" + actor[0].id + ":" + body.idempotency_key
        existing = db.get(b.Event, key)
        data = body.model_dump()
        if existing:
            if existing.data != data:
                b.fail("idempotency_conflict", "Journal key belongs to another entry")
        else:
            b.event(
                db,
                key,
                actor[0].id,
                body.kind,
                amount=body.amount_minor if body.kind == "income" else -body.amount_minor,
                data=data,
            )
        db.commit()
        return {"id": key, "simulated": True, "posted": True}

    @app.get("/api/business/v1/admin/journal")
    def entries(
        db: Db, actor: Current, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        admin(db, actor)
        return [
            {
                "id": e.id,
                "kind": e.kind,
                "booking_id": e.booking_id,
                "amount_minor": e.amount_minor,
                "created_at": b.aware(e.created_at),
                "data": e.data,
            }
            for e in db.scalars(
                select(b.Event)
                .join(Account)
                .where(
                    Account.project_id == config.project_id,
                    Account.tenant_id == config.tenant_id,
                    b.Event.kind.in_(["income", "expense", "refund_completed"]),
                )
                .order_by(b.Event.created_at.desc(), b.Event.id)
                .limit(limit)
                .offset(offset)
            )
        ]
