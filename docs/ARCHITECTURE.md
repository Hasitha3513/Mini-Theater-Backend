# Architecture and decision record

Owner confirmed17December2026: FastAPI, Identity Platform, PostgreSQL/Cloud SQL, HttpOnly cookies, email/password + Google customers, invite-only staff, GCS screening storage. Backend commit/push target is exclusively `Hasitha3513/Mini-Theater-Backend`. The separate frontend repository and all its pending UI changes remain untouched.

## Boundaries

- Identity Platform owns credentials/providers/email verification/MFA. Official Firebase Admin SDK verifies ID tokens/cookies with revocation checking, explicit project and optional tenant. No custom JWT issuer or password database.
- Auth service owns application accounts, sessions and current role/status checks. Its SQL repository is canonical for app authorization; provider custom claims never self-grant staff roles.
- Screening/media will own upload records and booking ownership. GCS adapter is included but not exposed before its policies are settled. Auth service does not process video bytes.
- Future booking/finance/NIC services must authorize server-side and validate ownership; existing frontend MSW/localStorage remains a simulation. Account/email verification does not approve NIC or authorize a real booking/payment.

## Account and session behavior

Account identity key: project + tenant + provider UID, unique in PostgreSQL. Concurrent first login retries the insert conflict and binds both sessions to one customer account. Application cookie digests (not raw credentials) are stored. Signed double-submit CSRF requires an allowed HTTPS Origin. `__Host-` cookies are Secure, HttpOnly, Path=/, no Domain, SameSite=Lax. Session expiry is absolute.

Provisional configurable defaults from the proposed plan: customer12h, staff1h, recent authentication5min; staff MFA on. These need client validation for deployment. Current-device logout invalidates the application session even if a cookie is stolen; global logout records a cutoff and revokes all DB sessions before invoking Identity Platform. Provider revocation errors return503; local revocation remains effective. New sessions require an auth_time later than the cutoff (reauthentication within the same second may require waiting/retrying).

Current role changes and suspension are checked against SQL state every request. All new sign-in accounts are customers. Operator-only initial bootstrap and single-use Super Admin invitations now grant staff access; arbitrary role updates/removal are not exposed. See STAFF_ONBOARDING.md for the transactional boundary and fresh-MFA requirements. No role administration should be performed through ad-hoc frontend state.

## Operational limits and next slices

- GCP project ID, region, ADC/runtime IAM, provider OAuth configuration, MFA enrollment/recovery and bucket names are still unavailable. No cloud setup/deployment authorized/performed.
- Cloud SQL PostgreSQL dialect/migration tested locally against PostgreSQL17, not a live Cloud SQL instance. Cloud SQL connection method/network/TLS/pool sizing needs deployment planning. Database URL is secret configuration.
- Cloud Run invoker IAM and end-user Identity Platform authentication are separate. Same-origin TLS hosting/ingress and per-service authentication must be configured before browser integration. No unauthenticated business endpoints are made available.
- Required before production: live onboarding/provider validation, denied-event audit/retention, application/edge rate controls, security review, concurrency/capacity tests, token/secret-redacted observability, session cleanup, dependency vulnerability checks, staging/provider integration and rollback.
- Lock files pin the installed graph; hash-pinned artifact verification and automated dependency update policy remain future hardening. Current Starlette emits a test-only httpx deprecation warning; tests pass.
- Never migrate fictional demo credentials/roles/NIC/payment records as real accounts. Do not collect real screening files until authorization, malware/content inspection and retention controls exist.

## Official references

- https://docs.cloud.google.com/identity-platform/docs/concepts-admin-auth-api
- https://firebase.google.com/docs/auth/admin/verify-id-tokens
- https://firebase.google.com/docs/auth/admin/manage-cookies
- https://firebase.google.com/docs/auth/admin/manage-sessions
- https://docs.cloud.google.com/storage/docs/access-control/signed-urls
- https://docs.cloud.google.com/storage/docs/public-access-prevention
- https://fastapi.tiangolo.com/async/

## Next implementation task

Operator bootstrap and staff invitation APIs are implemented and locally tested. Next integrate the existing React frontend through a mode-controlled identity adapter in its own separately authorized repository change. Screening API implementation needs file types/size/retention and booking-service authorization decisions first.


## Current business integration addendum
The owner subsequently authorised frontend and business APIs. Separate `documents`, `business`, `business_api`, `benefits`, and `operations` modules now share this deployment unit/auth dependencies/PostgreSQL transaction boundary. Existing prior “future” statements above describe the original authentication-only slice. See BUSINESS_API.md and MODULE_INVENTORY.md for the implemented subset; INVITE role checks and the provider boundary remain unchanged.
