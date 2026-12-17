"""Room commercial configuration and reusable duration templates."""

import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import date
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query
from pydantic import Field, ValidationError, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import business as b
from app.config import Settings
from app.identity import Identity
from app.models import Account, LoginSession, identifier
from app.onboarding import administrator
from app.operations import Catalogue


class RoomRevision(b.Strict):
    id: str = Field(min_length=1, max_length=36)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class RoomCommercialChange(b.Strict):
    rooms: list[RoomRevision] = Field(min_length=1, max_length=20)
    rate: b.RoomRate | None = None
    fee: b.ConditionalFee | None = None
    duration_template_id: str | None = Field(default=None, min_length=1, max_length=36)
    holiday_dates: list[date] | None = Field(default=None, max_length=366)

    @model_validator(mode="after")
    def validate_batch(self) -> "RoomCommercialChange":
        if len({room.id for room in self.rooms}) != len(self.rooms):
            raise ValueError("Duplicate target rooms")
        if all(
            item is None
            for item in (self.rate, self.fee, self.duration_template_id, self.holiday_dates)
        ):
            raise ValueError("Choose a configuration change")
        return self


def room_revision(data: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def install_room_commercial(
    app: FastAPI,
    config: Settings,
    database: Callable[..., Iterator[Session]],
    current: Callable[..., object],
    csrf: Callable[..., None],
) -> None:
    Db = Annotated[Session, Depends(database)]
    Current = Annotated[tuple[Account, LoginSession, Identity], Depends(current)]
    room_scope = (b.Room.project_id == config.project_id, b.Room.tenant_id == config.tenant_id)
    template_scope = (
        Catalogue.project_id == config.project_id,
        Catalogue.tenant_id == config.tenant_id,
        Catalogue.kind == "duration-templates",
    )

    def admin(db: Session, principal: tuple[Account, LoginSession, Identity]) -> None:
        administrator(db, principal[0].id, principal[2], config)

    def room_view(room: b.Room) -> dict[str, Any]:
        return {
            "id": room.id,
            "revision": room_revision(room.data),
            **{
                key: room.data[key]
                for key in (
                    "name",
                    "rate_bands",
                    "conditional_fees",
                    "holiday_dates",
                    "min_minutes",
                    "max_minutes",
                    "step_minutes",
                    "duration_template_id",
                )
                if key in room.data
            },
        }

    @app.get("/api/business/v1/admin/commercial-rooms")
    def commercial_rooms(
        db: Db, principal: Current, offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        admin(db, principal)
        return [
            room_view(room)
            for room in db.scalars(
                select(b.Room).where(*room_scope).order_by(b.Room.id).limit(20).offset(offset)
            )
        ]

    @app.get("/api/business/v1/admin/duration-templates")
    def duration_templates(
        db: Db, principal: Current, offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        admin(db, principal)
        return [
            {"id": template.id, **template.data}
            for template in db.scalars(
                select(Catalogue)
                .where(*template_scope)
                .order_by(Catalogue.id)
                .limit(20)
                .offset(offset)
            )
        ]

    @app.post(
        "/api/business/v1/admin/duration-templates", dependencies=[Depends(csrf)], status_code=201
    )
    def create_template(body: b.DurationTemplate, db: Db, principal: Current) -> dict[str, Any]:
        admin(db, principal)
        template = Catalogue(
            project_id=config.project_id,
            tenant_id=config.tenant_id,
            kind="duration-templates",
            data=body.model_dump(),
            published={},
        )
        db.add(template)
        db.flush()
        b.event(
            db, identifier(), principal[0].id, "duration_template_created", data={"id": template.id}
        )
        db.commit()
        return {"id": template.id, **template.data}

    @app.post(
        "/api/business/v1/admin/duration-templates/{template_id}", dependencies=[Depends(csrf)]
    )
    def update_template(
        template_id: str, body: b.DurationTemplate, db: Db, principal: Current
    ) -> dict[str, Any]:
        admin(db, principal)
        template = db.scalar(
            select(Catalogue).where(*template_scope, Catalogue.id == template_id).with_for_update()
        )
        if template is None:
            b.fail("duration_template_missing", "Duration template was not found", 404)
        assert template is not None
        template.data = body.model_dump()
        b.event(
            db, identifier(), principal[0].id, "duration_template_updated", data={"id": template.id}
        )
        db.commit()
        return {"id": template.id, **template.data}

    @app.post("/api/business/v1/admin/commercial-rooms/bulk", dependencies=[Depends(csrf)])
    def bulk_commercial_change(
        body: RoomCommercialChange, db: Db, principal: Current
    ) -> list[dict[str, Any]]:
        admin(db, principal)
        template = None
        if body.duration_template_id:
            record = db.scalar(
                select(Catalogue)
                .where(*template_scope, Catalogue.id == body.duration_template_id)
                .with_for_update(read=True)
            )
            if record is None or not record.data.get("active"):
                b.fail("duration_template_missing", "Choose an active duration template", 404)
            assert record is not None
            template = b.DurationTemplate.model_validate(record.data)
        revisions = {item.id: item.revision for item in body.rooms}
        rooms = list(
            db.scalars(
                select(b.Room)
                .where(*room_scope, b.Room.id.in_(revisions))
                .order_by(b.Room.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        if len(rooms) != len(revisions):
            b.fail("room_missing", "One or more target rooms were not found", 404)
        if any(room_revision(room.data) != revisions[room.id] for room in rooms):
            b.fail("commercial_changed", "Room settings changed. Reload and review the whole batch")
        for room in rooms:
            changes: dict[str, Any] = {}
            if template:
                changes.update(
                    template.model_dump(include={"min_minutes", "max_minutes", "step_minutes"})
                )
                changes["duration_template_id"] = body.duration_template_id
            if body.holiday_dates is not None:
                changes["holiday_dates"] = sorted({item.isoformat() for item in body.holiday_dates})
            for key, rule in [("rate_bands", body.rate), ("conditional_fees", body.fee)]:
                if rule:
                    changes[key] = [
                        item for item in room.data.get(key, []) if item["id"] != rule.id
                    ] + [rule.model_dump(mode="json")]
            old = {key: room.data.get(key) for key in changes}
            prospective = {**room.data, **changes}
            try:
                b.RoomInput.model_validate(prospective)
            except ValidationError:
                b.fail(
                    "commercial_invalid", "Check room rule limits and overlapping rate bands", 422
                )
            room.data = prospective
            b.event(
                db,
                identifier(),
                principal[0].id,
                "room_commercial_changed",
                data={"room_id": room.id, "before": old, "after": changes},
            )
        db.commit()
        return [room_view(room) for room in rooms]

    @app.get("/api/business/v1/admin/commercial-rooms/{room_id}/history")
    def commercial_history(
        room_id: str, db: Db, principal: Current, offset: int = Query(0, ge=0)
    ) -> list[dict[str, Any]]:
        admin(db, principal)
        room = b.room_for(db, room_id, principal[0], lock=False)
        return [
            {
                "id": item.id,
                "at": b.aware(item.created_at),
                "before": item.data["before"],
                "after": item.data["after"],
            }
            for item in db.scalars(
                select(b.Event)
                .where(
                    b.Event.kind == "room_commercial_changed",
                    b.Event.data["room_id"].as_string() == room.id,
                )
                .order_by(b.Event.created_at.desc(), b.Event.id)
                .limit(20)
                .offset(offset)
            )
        ]
