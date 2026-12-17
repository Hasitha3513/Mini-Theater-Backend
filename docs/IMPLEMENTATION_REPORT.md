# BACKEND-001 — authentication and GCS foundation

17 December2026. Initial development slice in the previously empty owner-specified backend repository. Not production-ready; no live GCP service was configured or invoked.

## Approved direction / delivered scope

FastAPI authentication microservice; Identity Platform adapter; PostgreSQL/Cloud SQL schema and migrations; Secure HttpOnly cookie exchange; server-owned roles and staff MFA guard; private GCS adapter boundary. Owner confirmed PostgreSQL and cookie/customer provider/invite-only staff architecture during development. Backend-only commit/push authorized. No frontend source changed or committed by this task.

Implemented endpoints: liveness, schema/config readiness, CSRF issuance, ID-token/session-cookie exchange, current principal, current-session logout, global revocation and staff-guard probe. Seven OpenAPI paths/eight operations. Customer accounts provision idempotently by project/tenant/UID, without client role grants. Session credentials are stored as digests. Current account state, role and session revocation checks apply at request time. Provider failure paths fail closed.

GCS supports internal resumable upload initiation with no-overwrite precondition and metadata inspection. Public upload/download routes deliberately absent until screening ownership/policy, upload metadata persistence, validation/scanning and retention are implemented.

## Files / dependencies

Source: app/config.py, database.py, models.py, security.py, identity.py, errors.py, main.py, adapters/gcp_identity.py and adapters/gcs.py; package initializers. Alembic config/migration. Tests for API/security/adapters/PostgreSQL. Dockerfile, workflow, project metadata, pinned runtime/dev dependency graphs, .env.example and documentation.

Validated runtime Python3.14.4; Python3.12 minimum declared but not locally tested. Main installed dependencies: FastAPI0.168.1, Uvicorn0.58.0, Firebase Admin7.8.0, google-cloud-storage3.18.1, SQLAlchemy2.1.10, psycopg3.3.10, Alembic1.20.1, pydantic-settings2.16.4. Exact transitive pins in requirements.lock; pytest/ruff/mypy in requirements-dev.lock.

## Actual validation

- Ruff lint: passed.
- Ruff formatting:18 files passed.
- Strict mypy:11 source files passed.
- Python compile/OpenAPI generation: passed;7 paths/eight operations. An initial manual assertion incorrectly counted operations as distinct paths; corrected after inspecting generated schema, with no API code change needed.
- Security/API/SDK/GCS adapter unit suite:35 passed. Including opt-in PostgreSQL integration: **36 passed**.
- Real isolated PostgreSQL17 container: migrations upgrade, schema drift check, downgrade/re-upgrade and second schema drift check passed. Concurrent first login produced one account and successful persisted sessions.
- Docker image built successfully from pinned dependencies; non-root runtime UID10001.
- Actual container HTTP smoke: /health/live200, /openapi.json200, unconfigured /health/ready503 as designed.
- git diff --check: passed.
- No UI changes; screenshots not applicable. Provider/OAuth/MFA/email/GCS network integration was not tested against real services. SQLite only served as a unit-test repository double; runtime rejects it.

The sandboxed ASGI TestClient stalled even on liveness; the same tests passed outside the sandbox. Host Python initially lacked pip/venv support; a bundled runtime supplied the isolated environment installer. Default Docker Desktop socket was unavailable; the standard local Docker daemon worked. Test-only Starlette/httpx deprecation warning remains. No fabricated live-cloud verification or CI success is claimed.

## Verified security cases

Valid cookie exchange/flags, no credential echo, missing/demo persona rejection, invalid/expired/revoked/disabled identities, wrong/unexpected tenant rejection through official SDK boundary, provider outage, unverified email, old login, CSRF mismatch/origin rejection, forbidden client role input, cross-account session binding, expired/replayed/revoked cookies, immediate suspension/role downgrade, staff MFA, global revocation/new-login cutoff and concurrent account bootstrap. GCS tests verify generated quarantine intent restrictions and no-overwrite/size/origin arguments without uploading files.

## Remaining work / limitations

1. No staff invitation/bootstrap/role-management endpoints yet; all new accounts are customers. Invite-only architecture is preserved, but staff onboarding is not complete.
2. No React auth integration or real Google/email/recovery/MFA UI yet. Existing frontend stays its fictional prototype.
3. Need dev GCP project/region, provider setup, authorized ADC/IAM, Cloud SQL connection/network configuration and approved staging deployment task.
4. Need exact screening file requirements, ownership integration, record persistence/finalization, scanning/transcoding/download authorization and lifecycle/soft-delete decisions before exposing uploads.
5. Need denied-event auditing, edge/app rate controls, cleanup, monitoring, vulnerability review, operational rollback and staging concurrency/provider tests before production.
6. Session duration defaults (customer12h/staff1h/recent login5min) remain configurable provisional values. Managed cookies require reauthentication, not automatic silent renewal.

No cloud resources, public bucket, email/SMS, real personal data, sensitive uploads, production NIC/payment/banking logic, frontend changes, main merge or deployment were performed. No screenshots are required for API-only work.

## Delivery

Backend branch: codex/auth-gcp-foundation. Commit/push is only to https://github.com/Hasitha3513/Mini-Theater-Backend.git. No merge or force push. See Git history for the delivery commit; push synchronization is verified separately in the user-facing report.

Recommended next task: first-super-admin bootstrap/single-use staff invitation flow, then authorized development-project configuration and frontend integration. Public screening upload API remains blocked on its explicitly unresolved policy/ownership inputs.
