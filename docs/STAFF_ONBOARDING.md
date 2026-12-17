# BACKEND-002 — initial administrator and staff invitations

17 December2026. Implemented after the owner approved the workflow explanation. Backend-only continuation in Mini-Theater-Backend; no frontend changes, cloud provisioning, email/SMS or real user operations.

## Delivered

- Interactive `python -m app.bootstrap` operator CLI, with explicit UID/project confirmation and hidden recent-MFA token input. No HTTP bootstrap or default credentials.
- Permanent project/tenant bootstrap marker and unique constraint prevent a second bootstrap, including concurrent attempts and retries after the original admin's roles are later changed.
- Super Admin create/list/cancel APIs. Allowed roles: payment_reviewer/super_admin. Recent MFA is mandatory for these operations, even if the general staff-access MFA setting is disabled.
- Cryptographically random single-use secret, digest-only persistence, no-store creation response and metadata-only paginated listing. Acceptance URL uses a fragment; the associated frontend page is still future work.
- Email normalization for intended-identity matching only; no linking/merging accounts by email. Explicit project/tenant and fresh-token UID/current-session binding.
- Acceptance locks issuer/intent/recipient, verifies current authority/eligibility, grants only the invited role, records actor/reference audit and consumes once. Existing staff roles cannot be replaced through invitations.
- Application-session revocation/reauthentication cutoff on bootstrap and acceptance. Successful acceptance clears the current cookie; fresh staff login is required. No provider custom claim or client-selected role grants access.
- Cancellation and reissue invalidate pending intent; partial unique index prevents duplicate pending invitations across different admin instances. Conflicting concurrent creation returns409 and rolls back.

## Data and migration

Alembic0002 adds bootstrap_states and staff_invitations with FK relationships, token uniqueness, issuer index and partial scoped-email uniqueness for PENDING records. Original account/session/invoice-related data is not replaced. Expired status is derived for listing without silently granting or consuming an invitation.

Default invitation24h, bounded1–168h, is a documented provisional configurable request policy requiring deployment review. Existing email_verified/MFA/session lifetimes retain the established service rules. Real provider enrollment/recovery remains a setup/integration responsibility.

## Actual verification

- **73 tests passed**, including the existing auth/GCS suite and five real PostgreSQL integration cases.
- PostgreSQL17 races: two first-bootstrap operators → one200/one409; duplicate acceptance → one grant and one acceptance audit event; accept/cancel → exactly one terminal outcome; multiple admins reissuing → only one pending scoped-email intent.
- API/security checks: customer/reviewer denied management, fresh Super Admin required, wrong UID/email/tenant rejected, expired/cancelled/used secrets denied, unsupported roles and TTL rejected, mandatory post-grant reauthentication, cookie replay denied, digest/list redaction, CSRF rejection and CLI configuration-secret redaction/noninteractive rejection.
- Ruff lint/format passed; strict mypy passed on13 source files; OpenAPI generation passed (10 distinct paths; GET/POST share the invitation collection path).
- Migration0002 upgrade/drift check and rollback-to0001/re-upgrade/drift check passed on disposable PostgreSQL only.
- Docker packaging build passed with existing pinned dependencies; no new dependency introduced. Existing Starlette/httpx test deprecation warning remains.
- A repeated regression run initially exposed fake session identifiers colliding with previous test records. Test providers now use a per-instance random prefix; the full repeated PostgreSQL suite passed afterward. No production check was relaxed.
- No live GCP/OAuth/MFA or real account grant was exercised. UI/screenshots not applicable to backend-only APIs. Hosted CI status is reported separately after pushing; local results are not a hosted CI claim.

## Files changed

app/bootstrap.py, app/onboarding.py, app/main.py, app/models.py; migrations/versions/0002_staff_onboarding.py; tests/test_onboarding.py, tests/test_onboarding_postgres.py and tests/conftest.py isolation fix; README.md, AGENTS.md, docs/ARCHITECTURE.md and this report. requirements/lockfiles and frontend source are unchanged.

## Delivery / next work

Commit/push only to the existing feature branch codex/auth-gcp-foundation in Hasitha3513/Mini-Theater-Backend. No merge/force-push/deployment. Follow up with the separately authorized frontend invitation-acceptance/login/MFA experience and development GCP/Cloud SQL configuration. Real invitation email, role-removal/change policies, broader denied-event auditing, rate controls and production readiness remain out of this task.
