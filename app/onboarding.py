"""Transactional staff onboarding; no password, email delivery or browser-granted roles."""

import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.errors import ServiceError
from app.identity import Identity
from app.models import Account, AuditEvent, BootstrapState, LoginSession, StaffInvitation, now
from app.security import digest


def aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def email_key(value: str) -> str:
    return value.strip().casefold()


def fresh_mfa(identity: Identity, config: Settings) -> None:
    age = now().timestamp() - identity.auth_time
    if age < -30 or age > config.recent_login_seconds:
        raise ServiceError(
            401, "recent_login_required", "Reauthenticate before changing staff access"
        )
    if not identity.email_verified or not identity.second_factor:
        raise ServiceError(403, "staff_identity_required", "Verified email and MFA are required")


def scoped(account: Account, config: Settings) -> bool:
    return (account.project_id, account.tenant_id) == (config.project_id, config.tenant_id)


def invalidate(db: Session, account: Account) -> None:
    account.tokens_valid_after = now()
    db.execute(
        update(LoginSession).where(LoginSession.account_id == account.id).values(revoked=True)
    )


def lock_account(db: Session, account_id: str) -> Account:
    account = db.scalar(
        select(Account)
        .where(Account.id == account_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if account is None:
        raise ServiceError(403, "permission_denied", "Account access is unavailable")
    return account


def administrator(db: Session, account_id: str, identity: Identity, config: Settings) -> Account:
    fresh_mfa(identity, config)
    actor = lock_account(db, account_id)
    if not actor.active or not scoped(actor, config) or "super_admin" not in actor.roles:
        raise ServiceError(403, "permission_denied", "Super administrator access required")
    if (
        actor.tokens_valid_after
        and identity.auth_time <= aware(actor.tokens_valid_after).timestamp()
    ):
        raise ServiceError(401, "reauthentication_required", "Sign in again")
    if actor.provider_uid != identity.uid:
        raise ServiceError(403, "permission_denied", "Account identity does not match")
    return actor


def bootstrap(db: Session, identity: Identity, expected_uid: str, config: Settings) -> Account:
    fresh_mfa(identity, config)
    if not config.configured or identity.uid != expected_uid:
        raise ServiceError(
            403, "bootstrap_identity_mismatch", "Expected account identity does not match"
        )
    scope = digest(config.project_id + "\0" + config.tenant_id)
    if db.get(BootstrapState, scope):
        raise ServiceError(
            409, "bootstrap_closed", "Initial administrator bootstrap is already closed"
        )
    accounts = list(
        db.scalars(
            select(Account).where(
                Account.project_id == config.project_id, Account.tenant_id == config.tenant_id
            )
        )
    )
    if any("super_admin" in account.roles for account in accounts):
        raise ServiceError(409, "bootstrap_closed", "A super administrator already exists")
    account = next((account for account in accounts if account.provider_uid == identity.uid), None)
    try:
        if account is None:
            account = Account(
                project_id=config.project_id,
                tenant_id=config.tenant_id,
                provider_uid=identity.uid,
                email=identity.email,
                roles=["customer"],
            )
            db.add(account)
            db.flush()
        account = lock_account(db, account.id)
        if not account.active:
            raise ServiceError(403, "account_suspended", "Account access is disabled")
        if (
            account.tokens_valid_after
            and identity.auth_time <= aware(account.tokens_valid_after).timestamp()
        ):
            raise ServiceError(401, "reauthentication_required", "Sign in again")
        db.add(BootstrapState(scope=scope, account_id=account.id))
        db.flush()  # The unique scope persists forever and arbitrates concurrent first bootstraps.
        account.roles = ["super_admin"]
        account.email = identity.email
        invalidate(db, account)
        db.add(AuditEvent(account_id=account.id, action="admin_bootstrapped"))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ServiceError(
            409, "bootstrap_closed", "Bootstrap was completed concurrently; retry inspection"
        ) from exc
    return account


def create_invitation(
    db: Session,
    actor_id: str,
    identity: Identity,
    config: Settings,
    email: str,
    role: str,
    hours: int,
) -> tuple[StaffInvitation, str]:
    actor = administrator(db, actor_id, identity, config)
    if role not in {"super_admin", "payment_reviewer"}:
        raise ServiceError(422, "invalid_role", "Only supported staff roles may be invited")
    normalized = email_key(email)
    if normalized == email_key(identity.email):
        raise ServiceError(409, "self_invitation", "Self-invitations are not allowed")
    if not 1 <= hours <= 168:
        raise ServiceError(422, "invalid_expiry", "Invitation validity must be 1–168 hours")
    pending = db.scalars(
        select(StaffInvitation).where(
            StaffInvitation.project_id == config.project_id,
            StaffInvitation.tenant_id == config.tenant_id,
            StaffInvitation.email == normalized,
            StaffInvitation.status == "PENDING",
        )
    )
    # Reissuing cancels the previous pending intent, without changing existing grants.
    for previous in pending:
        previous.status = "CANCELLED"
        db.add(AuditEvent(account_id=actor.id, action="staff_invite_superseded:" + previous.id))
    db.flush()  # Release the pending-email unique slot before inserting the replacement.
    token = secrets.token_urlsafe(32)
    invitation = StaffInvitation(
        project_id=config.project_id,
        tenant_id=config.tenant_id,
        email=normalized,
        role=role,
        token_digest=digest(token),
        issuer_id=actor.id,
        expires_at=now() + timedelta(hours=hours),
    )
    db.add(invitation)
    try:
        db.flush()
        db.add(AuditEvent(account_id=actor.id, action="staff_invite_created:" + invitation.id))
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ServiceError(
            409, "invitation_conflict", "Another invitation was created concurrently; retry"
        ) from exc
    return invitation, token


def locked_invitation(db: Session, invitation_id: str, config: Settings) -> StaffInvitation:
    invitation = db.scalar(
        select(StaffInvitation)
        .where(
            StaffInvitation.id == invitation_id,
            StaffInvitation.project_id == config.project_id,
            StaffInvitation.tenant_id == config.tenant_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if invitation is None:
        raise ServiceError(404, "invitation_unavailable", "Invitation is unavailable")
    return invitation


def cancel_invitation(
    db: Session, actor_id: str, identity: Identity, config: Settings, invitation_id: str
) -> StaffInvitation:
    actor = administrator(db, actor_id, identity, config)
    invitation = locked_invitation(db, invitation_id, config)
    if invitation.status != "PENDING":
        raise ServiceError(409, "invitation_closed", "Invitation is already closed")
    invitation.status = "CANCELLED"
    db.add(AuditEvent(account_id=actor.id, action="staff_invite_cancelled:" + invitation.id))
    db.commit()
    return invitation


def accept_invitation(
    db: Session, account_id: str, identity: Identity, config: Settings, token: str
) -> StaffInvitation:
    fresh_mfa(identity, config)
    found = db.scalar(
        select(StaffInvitation).where(
            StaffInvitation.token_digest == digest(token),
            StaffInvitation.project_id == config.project_id,
            StaffInvitation.tenant_id == config.tenant_id,
        )
    )
    if found is None:
        raise ServiceError(404, "invitation_unavailable", "Invitation is unavailable")
    existing_account = db.get(Account, account_id)
    if existing_account is None or set(existing_account.roles) != {"customer"}:
        raise ServiceError(
            409, "already_staff", "Only a customer account can accept a staff invitation"
        )
    # Lock issuer before intent everywhere, avoiding cancellation/acceptance lock inversion.
    issuer = lock_account(db, found.issuer_id)
    invitation = locked_invitation(db, found.id, config)
    if not issuer.active or not scoped(issuer, config) or "super_admin" not in issuer.roles:
        raise ServiceError(403, "issuer_unavailable", "Invitation issuer no longer has authority")
    if invitation.status != "PENDING" or aware(invitation.expires_at) <= now():
        raise ServiceError(409, "invitation_closed", "Invitation has expired or is already closed")
    if invitation.role not in {"super_admin", "payment_reviewer"}:
        raise ServiceError(403, "invalid_role", "Invitation role is not supported")
    if invitation.email != email_key(identity.email):
        raise ServiceError(
            403, "invitation_identity_mismatch", "Invitation does not match this account"
        )
    account = lock_account(db, account_id)
    if (
        not account.active
        or not scoped(account, config)
        or account.provider_uid != identity.uid
        or account.id == issuer.id
    ):
        raise ServiceError(403, "permission_denied", "Account is not eligible for this invitation")
    if set(account.roles) != {"customer"}:
        raise ServiceError(
            409, "already_staff", "Existing staff roles cannot be replaced by an invitation"
        )
    if (
        account.tokens_valid_after
        and identity.auth_time <= aware(account.tokens_valid_after).timestamp()
    ):
        raise ServiceError(401, "reauthentication_required", "Sign in again")
    invitation.status = "ACCEPTED"
    invitation.accepted_by = account.id
    account.roles = [invitation.role]
    account.email = identity.email
    invalidate(db, account)
    db.add(AuditEvent(account_id=account.id, action="staff_invite_accepted:" + invitation.id))
    db.commit()
    return invitation
