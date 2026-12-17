# Theater New backend

FastAPI authentication microservice using **GCP Identity Platform**, **PostgreSQL / Cloud SQL**, and **Secure HttpOnly session cookies**. Includes a private GCS screening-upload adapter. This is the first backend implementation slice, not a production launch.

## Implemented

- Provider-verified ID-token → session-cookie exchange; recent login and verified email required.
- PostgreSQL accounts, hashed session credentials and redacted success-event audit, with Alembic migration.
- Current-user lookup, immediate application-session revocation, logout-all/provider revocation and account suspension checks.
- Server-owned customer/staff roles; staff MFA checks; no client role grants or demo-persona trust.
- One-time operator bootstrap and single-use, email-bound staff invitations with cancellation/audit.
- Signed double-submit CSRF and exact HTTPS Origin checks for unsafe operations.
- GCS resumable quarantine adapter with no-overwrite precondition and object metadata inspection.
- Typed errors, OpenAPI, health endpoints, dependency locks, non-root Docker image and GitHub checks.

**Not yet implemented:** general staff role-edit/removal workflows, live GCP provisioning/validation, trusted scanning, screening video policies, scanning/transcoding, cleanup/retention jobs, edge rate limiting and production monitoring. Every new provisioned account receives `customer` only. There is no public staff registration or arbitrary role-changing API; staff access is granted only through operator bootstrap or a Super Admin invitation. No passwords are stored or proxied. NIC/payment/booking services remain separate future work.

## Local setup

Python3.14 is the validated runtime (project minimum3.12; other versions not locally validated). Use an isolated virtual environment:

```sh
python3.14 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.lock
cp .env.example .env
```

Configure `.env` locally: project ID, PostgreSQL URL, a random CSRF secret (at least32characters), and exact HTTPS frontend origins. Empty cloud settings intentionally produce readiness/auth503; liveness still responds. Never commit credentials. Locally use Application Default Credentials; on Cloud Run use a dedicated service account/workload identity. Do not set `FIREBASE_AUTH_EMULATOR_HOST`: the runtime refuses unsigned emulator credentials. Unit tests inject a provider double instead.

```sh
alembic upgrade head
alembic check
uvicorn app.main:app --host 127.0.0.1 --port 8080
```

Local API: `http://127.0.0.1:8080`; interactive contract: `/docs`. **Cookie login needs HTTPS**, including local browser integration; configure a local TLS reverse proxy and same-origin routing to the selected frontend. No insecure-cookie override is provided. The Docker image listens on8080; externally terminate HTTPS through approved infrastructure. Configure trusted proxy headers explicitly if later required; never trust arbitrary forwarded headers by default.

## Authentication API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/health/live` | Process liveness |
| GET | `/health/ready` | Required configuration and migrated DB schema check; does not claim live Identity Platform connectivity |
| GET | `/api/auth/v1/csrf` | Return signed CSRF token and matching Secure HttpOnly CSRF cookie |
| POST | `/api/auth/v1/session` | Body `{"id_token":"..."}`; exchange recently authenticated Identity Platform token |
| GET | `/api/auth/v1/me` | Current principal and server-owned roles |
| DELETE | `/api/auth/v1/session` | Idempotent current-session revocation and cookie clearing |
| POST | `/api/auth/v1/sessions/revoke-all` | Recent-auth requirement, local global revocation, then provider revocation |
| GET | `/api/auth/v1/staff/access` | Staff permission/MFA guard integration probe; no business approval action |
| POST | `/api/auth/v1/staff/invitations` | Recent-MFA Super Admin creates an invitation; secret returned once |
| GET | `/api/auth/v1/staff/invitations` | Super Admin lists metadata only; limit/offset pagination |
| POST | `/api/auth/v1/staff/invitations/accept` | Intended customer submits invite secret and recent MFA ID token |
| POST | `/api/auth/v1/staff/invitations/{id}/cancel` | Super Admin cancels a pending invitation |

For unsafe calls send an allowed `Origin` plus `X-CSRF-Token` returned by `/csrf`, and include cookies (`credentials: 'include'`). The browser authenticates with Identity Platform's web SDK using email/password or Google; send its Identity Platform ID token, **not a Google provider access token**. After successful cookie exchange, clear the client SDK session. Sessions do not auto-renew: reauthenticate and exchange when expired. No cookie/token belongs in localStorage or application logs.

Unknown tokens, suspended accounts, missing CSRF, stale login and unverified emails fail closed. Session identity is bound to the account's project/tenant/UID. Email is not used for account linking. Staff requirements are checked against current DB roles on every authenticated request. Global revocation records an account reauthentication cutoff before calling GCP, so provider outages do not leave local sessions valid.

## First administrator and staff onboarding

Apply migration0002 before running the updated service. From a trusted operator terminal with database permissions and authorized ADC:

```sh
python -m app.bootstrap --uid EXPECTED_IDENTITY_PLATFORM_UID --confirm-project YOUR_PROJECT_ID
```

The command prompts for a recent, verified-email **MFA-authenticated Identity Platform ID token** using hidden terminal input. Never put the token in command arguments, environment variables, shell history or a pipeline. It must belong to the explicitly named UID in the configured project/tenant. Bootstrap creates/promotes one initial Super Admin and writes a permanent scope marker; repeat/concurrent attempts fail. An existing Super Admin also prevents bootstrap. This is an operator command, not an HTTP endpoint, startup hook or default password. Bootstrap revokes existing application sessions; sign in again with MFA after completion.

A Super Admin with recent MFA can POST an email, role (`payment_reviewer` or `super_admin`) and optional `expires_in_hours` to `/staff/invitations`. Default24h, bounded1–168h, is a provisional security default pending deployment-policy review. The response returns the invitation secret once plus an acceptance URL with the secret in a fragment, never a query string. **The frontend `/staff/accept-invitation` page is not implemented yet**; currently use the API contract. Real invitation emails are not sent. Treat the response/link as confidential, and never send it to analytics/logs. Listing responses contain metadata only; DB stores only the secret digest.

The intended recipient signs in as a customer, obtains a fresh MFA ID token, then POSTs `{"invitation_token":"...","id_token":"..."}` to `/staff/invitations/accept` with their customer cookie, CSRF header and allowed Origin. Only the verified matching email and current UID may consume the invitation. Acceptance atomically grants exactly the invited role, records audit, invalidates previous application sessions and clears the cookie. Reauthenticate to obtain a new staff-duration session; an old customer cookie cannot silently gain staff access. Same-second reauthentication may need a brief retry because authentication time must be later than the revocation cutoff.

Invitations can be cancelled before acceptance. Reissuing to the same normalized email invalidates earlier pending invitations. Expired, cancelled, already-used or wrong-project/tenant invitations fail closed; issuer must still be an active Super Admin at acceptance. Existing staff cannot accept an invitation to replace/downgrade their roles. Account linking by email is never performed.

See [onboarding delivery and tests](docs/STAFF_ONBOARDING.md). Frontend wiring, real provider/MFA setup, delivery and deployment require follow-up work.

## Screening files

GCS is the approved storage provider, but no upload endpoint is exposed yet. `QuarantineStorage` is an internal adapter only. Calling code must enforce screening ownership, allowed type/size/quota, upload-record persistence, finalization/idempotency, content inspection/security scanning and READY-state download authorization. GCS metadata inspection is not malware scanning or codec validation.

Use private per-environment quarantine/ready buckets, uniform bucket-level access, public access prevention, exact-origin CORS and least-privilege IAM. Resumable session URIs and signed URLs are bearer secrets. Keep them out of logs. Pending: screening file meaning/types, maximum sizes/counts, region, staff access and retention/soft-delete policy. No bucket or actual file was created/uploaded.

## Verification

```sh
ruff check app tests migrations
ruff format --check app tests migrations
mypy app
pytest -q
```

Default tests use SQLite as a test double only; runtime settings reject SQLite. For the PostgreSQL test, migrate an **isolated disposable** DB and set `THEATER_TEST_DATABASE_URL` to it before running pytest. Tests add synthetic records and must not run against customer/staging/production databases. CI provides its own PostgreSQL17 service. CI also builds the container; CI results are separate from local validation.

```sh
docker build -t mini-theater-auth:dev .
docker run --rm -p 127.0.0.1:8080:8080 mini-theater-auth:dev
```

No configuration is baked into the image. Provide runtime settings/secrets through the chosen environment. Do not run migrations automatically in every Cloud Run instance; use a separately authorized migration job.

See [architecture and decisions](docs/ARCHITECTURE.md) and [initial delivery results](docs/IMPLEMENTATION_REPORT.md). Frontend source/data is intentionally not included in this repository.


## Business integration increment (17 December 2026)

The same deployment unit now contains separated document, profile/identity, booking, simulated payment/refund, event-ledger benefit and representative catalogue modules. Existing auth contracts remain unchanged. Apply additive migrations0003–0006. No demo users are seeded in runtime and no browser records are imported. See [API contracts](docs/BUSINESS_API.md), [development setup](docs/GCP_DEVELOPMENT_SETUP.md), [coverage](docs/MODULE_INVENTORY.md) and [validation/limitations](docs/INTEGRATION_REPORT.md). Many advanced administration engines remain partial; realGCP and scanner acceptance are blocked.
