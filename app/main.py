from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app import onboarding
from app.adapters.gcp_identity import GcpIdentityProvider
from app.benefits import install_benefits
from app.business_api import install_business
from app.config import Settings
from app.database import session_factory
from app.documents import DocumentStorage, Scanner, install_documents
from app.errors import ServiceError
from app.identity import Identity, IdentityProvider
from app.models import Account, AuditEvent, LoginSession, StaffInvitation, now
from app.operations import install_operations
from app.refund_confirmation import RefundConfirmationReader
from app.room_commercial import install_room_commercial
from app.security import CSRF_COOKIE, SESSION_COOKIE, check_csrf, digest, issue_csrf


class SessionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id_token: SecretStr = Field(min_length=1, max_length=16384)


class InvitationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    role: Literal["payment_reviewer", "super_admin"]
    expires_in_hours: int = Field(default=24, ge=1, le=168)

    @field_validator("email")
    @classmethod
    def normalized_email(cls, value: str) -> str:
        return onboarding.email_key(value)


class InvitationAcceptance(SessionInput):
    invitation_token: SecretStr = Field(min_length=40, max_length=128)


class InvitationView(BaseModel):
    id: str
    email: str
    role: str
    status: str
    expires_at: datetime


class InvitationCreated(InvitationView):
    invitation_token: str
    acceptance_url: str


def invitation_view(invitation: StaffInvitation) -> InvitationView:
    status = invitation.status
    if status == "PENDING" and aware(invitation.expires_at) <= now():
        status = "EXPIRED"
    return InvitationView(
        id=invitation.id,
        email=invitation.email,
        role=invitation.role,
        status=status,
        expires_at=invitation.expires_at,
    )


class Principal(BaseModel):
    id: str
    email: str
    roles: list[str]
    email_verified: bool


def aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def create_app(
    settings: Settings | None = None,
    provider: IdentityProvider | None = None,
    sessions: sessionmaker[Session] | None = None,
    storage: DocumentStorage | None = None,
    scanner: Scanner | None = None,
    refund_confirmation: RefundConfirmationReader | None = None,
) -> FastAPI:
    config = settings or Settings()
    app = FastAPI(title="Theater New authentication", version="0.1.0")
    factory = sessions or (
        session_factory(config) if config.database_url.get_secret_value() else None
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type", "X-CSRF-Token"],
    )

    @app.exception_handler(ServiceError)
    async def service_error(request: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status,
            content={"code": exc.code, "message": exc.message},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(SQLAlchemyError)
    async def database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"code": "database_unavailable", "message": "Account service unavailable"},
            headers={"Cache-Control": "no-store"},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Do not echo id_token or other credential-bearing request input.
        return JSONResponse(
            status_code=422,
            content={"code": "invalid_request", "message": "Request validation failed"},
            headers={"Cache-Control": "no-store"},
        )

    def configured() -> None:
        if not config.configured:
            raise ServiceError(503, "not_configured", "Authentication service is not configured")

    @lru_cache(maxsize=1)
    def identity_provider() -> IdentityProvider:
        configured()
        return provider or GcpIdentityProvider(config)

    def database() -> Iterator[Session]:
        configured()
        if factory is None:
            raise ServiceError(503, "not_configured", "Account storage is not configured")
        with factory() as db:
            yield db

    Db = Annotated[Session, Depends(database)]
    Provider = Annotated[IdentityProvider, Depends(identity_provider)]

    def csrf(request: Request) -> None:
        configured()
        check_csrf(request, config)

    def authorize(account: Account, identity: Identity) -> None:
        if not account.active:
            raise ServiceError(403, "account_suspended", "Account access is disabled")
        if not identity.email_verified:
            raise ServiceError(403, "email_unverified", "Verify your email before continuing")
        if (
            account.tokens_valid_after
            and identity.auth_time <= aware(account.tokens_valid_after).timestamp()
        ):
            raise ServiceError(401, "reauthentication_required", "Sign in again")
        if set(account.roles) - {"customer", "payment_reviewer", "super_admin"}:
            raise ServiceError(403, "invalid_roles", "Account permissions require review")
        if any(role != "customer" for role in account.roles):
            if config.require_staff_mfa and not identity.second_factor:
                raise ServiceError(
                    403, "mfa_required", "Staff access requires multi-factor authentication"
                )

    def current(
        request: Request, db: Db, identity: Provider
    ) -> tuple[Account, LoginSession, Identity]:
        cookie = request.cookies.get(SESSION_COOKIE)
        if not cookie:
            raise ServiceError(401, "authentication_required", "Sign in to continue")
        record = db.get(LoginSession, digest(cookie))
        if record is None or record.revoked or aware(record.expires_at) <= now():
            raise ServiceError(401, "invalid_session", "Sign in again")
        verified = identity.verify_session(cookie)
        account = db.get(Account, record.account_id)
        if account is None or (account.provider_uid, account.project_id, account.tenant_id) != (
            verified.uid,
            config.project_id,
            config.tenant_id,
        ):
            raise ServiceError(401, "invalid_session", "Sign in again")
        authorize(account, verified)
        return account, record, verified

    Current = Annotated[tuple[Account, LoginSession, Identity], Depends(current)]

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/health/ready")
    def ready(db: Db) -> dict[str, str]:
        # Check the migrated schema, not merely whether a database socket opens.
        db.execute(text("SELECT digest FROM login_sessions LIMIT 1"))
        db.execute(text("SELECT scope FROM bootstrap_states LIMIT 1"))
        db.execute(text("SELECT token_digest FROM staff_invitations LIMIT 1"))
        db.execute(text("SELECT id FROM document_uploads LIMIT 1"))
        db.execute(text("SELECT id FROM cinema_bookings LIMIT 1"))
        return {"status": "ready", "identity_provider": "configured_not_live_probed"}

    @app.get("/api/auth/v1/csrf")
    def csrf_token(response: Response, _: Annotated[None, Depends(configured)]) -> dict[str, str]:
        token = issue_csrf(config)
        response.set_cookie(
            CSRF_COOKIE, token, secure=True, httponly=True, samesite="lax", max_age=3600, path="/"
        )
        response.headers["Cache-Control"] = "no-store"
        return {"csrf_token": token}

    @app.post("/api/auth/v1/session", dependencies=[Depends(csrf)])
    def exchange(body: SessionInput, response: Response, db: Db, provider: Provider) -> Principal:
        token = body.id_token.get_secret_value()
        identity = provider.verify_id_token(token)
        age = now().timestamp() - identity.auth_time
        if age < -30 or age > config.recent_login_seconds:
            raise ServiceError(
                401, "recent_login_required", "Sign in again before creating a session"
            )
        query = select(Account).where(
            Account.project_id == config.project_id,
            Account.tenant_id == config.tenant_id,
            Account.provider_uid == identity.uid,
        )
        account = db.scalar(query)
        if account is None:
            account = Account(
                project_id=config.project_id,
                tenant_id=config.tenant_id,
                provider_uid=identity.uid,
                email=identity.email,
                roles=["customer"],
            )
            db.add(account)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                existing = db.scalar(query)
                if existing is None:
                    raise
                account = existing
        # Serialize role/account checks with operator updates at session creation.
        account = db.scalars(
            select(Account).where(Account.id == account.id).with_for_update()
        ).one()
        authorize(account, identity)
        duration = (
            config.staff_session_seconds
            if any(r != "customer" for r in account.roles)
            else config.customer_session_seconds
        )
        cookie = provider.create_session(token, duration)
        record = db.get(LoginSession, digest(cookie))
        if record and (record.revoked or record.account_id != account.id):
            raise ServiceError(401, "invalid_session", "Sign in again")
        if record is None:
            db.add(
                LoginSession(
                    digest=digest(cookie),
                    account_id=account.id,
                    expires_at=now() + timedelta(seconds=duration),
                )
            )
            db.add(AuditEvent(account_id=account.id, action="session_created"))
        db.commit()
        response.set_cookie(
            SESSION_COOKIE,
            cookie,
            secure=True,
            httponly=True,
            samesite="lax",
            max_age=duration,
            path="/",
        )
        response.headers["Cache-Control"] = "no-store"
        return Principal(
            id=account.id,
            email=account.email,
            roles=account.roles,
            email_verified=identity.email_verified,
        )

    @app.get("/api/auth/v1/me")
    def me(response: Response, principal: Current) -> Principal:
        account, _, verified = principal
        response.headers["Cache-Control"] = "no-store"
        return Principal(
            id=account.id,
            email=account.email,
            roles=account.roles,
            email_verified=verified.email_verified,
        )

    @app.delete("/api/auth/v1/session", dependencies=[Depends(csrf)])
    def logout(request: Request, response: Response, db: Db) -> dict[str, str]:
        cookie = request.cookies.get(SESSION_COOKIE, "")
        record = db.get(LoginSession, digest(cookie))
        if record and not record.revoked:
            record.revoked = True
            db.add(AuditEvent(account_id=record.account_id, action="session_revoked"))
            db.commit()
        response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
        response.headers["Cache-Control"] = "no-store"
        return {"status": "signed_out"}

    @app.post("/api/auth/v1/sessions/revoke-all", dependencies=[Depends(csrf)])
    def logout_all(
        response: Response, principal: Current, db: Db, provider: Provider
    ) -> dict[str, str]:
        account, _, verified = principal
        if now().timestamp() - verified.auth_time > config.recent_login_seconds:
            raise ServiceError(
                401, "recent_login_required", "Reauthenticate before revoking all sessions"
            )
        account = db.scalars(
            select(Account).where(Account.id == account.id).with_for_update()
        ).one()
        account.tokens_valid_after = now()
        db.execute(
            update(LoginSession).where(LoginSession.account_id == account.id).values(revoked=True)
        )
        db.add(AuditEvent(account_id=account.id, action="all_sessions_revoked"))
        db.commit()  # Local access is revoked even if Identity Platform is unavailable.
        response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
        response.headers["Cache-Control"] = "no-store"
        provider.revoke_sessions(account.provider_uid)
        return {"status": "all_sessions_revoked"}

    @app.get("/api/auth/v1/staff/access")
    def staff_access(principal: Current) -> dict[str, str]:
        account, _, _ = principal
        if not set(account.roles) & {"payment_reviewer", "super_admin"}:
            raise ServiceError(403, "permission_denied", "Staff permission required")
        return {"status": "allowed"}

    @app.post("/api/auth/v1/staff/invitations", status_code=201, dependencies=[Depends(csrf)])
    def invite_staff(
        body: InvitationInput, response: Response, principal: Current, db: Db
    ) -> InvitationCreated:
        actor, _, verified = principal
        invitation, token = onboarding.create_invitation(
            db, actor.id, verified, config, body.email, body.role, body.expires_in_hours
        )
        response.headers["Cache-Control"] = "no-store"
        return InvitationCreated(
            **invitation_view(invitation).model_dump(),
            invitation_token=token,
            acceptance_url=config.allowed_origins[0] + "/staff/accept-invitation#token=" + token,
        )

    @app.get("/api/auth/v1/staff/invitations")
    def invitations(
        response: Response,
        principal: Current,
        db: Db,
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ) -> list[InvitationView]:
        actor, _, verified = principal
        onboarding.administrator(db, actor.id, verified, config)
        rows = db.scalars(
            select(StaffInvitation)
            .where(
                StaffInvitation.project_id == config.project_id,
                StaffInvitation.tenant_id == config.tenant_id,
            )
            .order_by(StaffInvitation.created_at.desc(), StaffInvitation.id)
            .offset(offset)
            .limit(limit)
        )
        response.headers["Cache-Control"] = "no-store"
        return [invitation_view(row) for row in rows]

    @app.post("/api/auth/v1/staff/invitations/accept", dependencies=[Depends(csrf)])
    def accept_staff(
        body: InvitationAcceptance,
        response: Response,
        principal: Current,
        db: Db,
        provider: Provider,
    ) -> dict[str, str]:
        account, _, _ = principal
        verified = provider.verify_id_token(body.id_token.get_secret_value())
        invitation = onboarding.accept_invitation(
            db, account.id, verified, config, body.invitation_token.get_secret_value()
        )
        response.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax", path="/")
        response.headers["Cache-Control"] = "no-store"
        return {"status": "accepted", "role": invitation.role, "next": "reauthenticate"}

    @app.post("/api/auth/v1/staff/invitations/{invitation_id}/cancel", dependencies=[Depends(csrf)])
    def cancel_staff(
        invitation_id: str, response: Response, principal: Current, db: Db
    ) -> InvitationView:
        actor, _, verified = principal
        invitation = onboarding.cancel_invitation(db, actor.id, verified, config, invitation_id)
        response.headers["Cache-Control"] = "no-store"
        return invitation_view(invitation)

    install_documents(app, config, database, current, csrf, storage, scanner)
    install_business(app, config, database, current, csrf, refund_confirmation)
    install_benefits(app, config, database, current, csrf)
    install_operations(app, config, database, current, csrf)
    install_room_commercial(app, config, database, current, csrf)
    return app


app = create_app()
