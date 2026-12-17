# Development cloud configuration — blocked until actual values are supplied

No GCP project, region, HTTPS domains, CloudSQL connection, private bucket or execution identity was supplied. Replies of “ok” do not set these values or select a malware scanner. No cloud resources, billing, IAM access, real users/documents/emails or deployments were created. The installed gcloud Snap could not launch during earlier environment validation.

## Operator prerequisites

1. Choose development project/region and exact frontend HTTPS origin. Prefer one origin routing `/api/auth` and `/api/business` to FastAPI. Production cookie rules require trusted HTTPS; never bypass certificate warnings or add insecure-cookie flags.
2. Configure Identity Platform email/password, Google provider, authorised domains, email verification/reset action URL `/auth/action`, and TOTP. Frontend public project/tenant configuration must match backend project/tenant. Use the existing trusted operator bootstrap; staff joins by invitation.
3. Supply THEATER_DATABASE_URL for PostgreSQL/CloudSQL with psycopg. Choose approved network/TLS/connector configuration outside application code. The URL and CSRF secret are secrets, not VITE variables.
4. Supply THEATER_QUARANTINE_BUCKET. Require uniform bucket-level access and explicit public access prevention=enforced. No public ACL. Configure exact development origin CORS for signed PUT/GET, Content-Type and x-goog-if-generation-match. Browser supplies Content-Length automatically. Do not grant anonymous storage access to fix CORS.
5. Configure ADC/workload identity plus THEATER_STORAGE_SIGNER_EMAIL for keyless signing. Operator must review minimal bucket metadata/object operations and IAM signBlob grants for the chosen identities. This source task does not authorize applying IAM changes.
6. Select/integrate a trusted malware scanner through the DocumentStorage/Scanner boundary. Until then valid objects remain quarantined. Do not add a production “always clean” switch. Define retention/deletion/soft-delete policy before real documents.
7. Take a database backup and apply `alembic upgrade head` (0003–0006 additive tables), then `alembic check`. Rollbacks drop new business tables and must be rehearsed on disposable databases only; never use a production rollback as reset.
8. Run backend on loopback (README). Frontend: copy `.env.live.example` to ignored `.env.local`, set public config and VITE_AUTH_MODE=live; AUTH_PROXY_TARGET points to local backend. Vite development proxies both API prefixes. For deployed/preview builds the HTTPS reverse proxy must route both prefixes; Vite preview does not provide the dev proxy.
9. Complete real-provider acceptance: customer auth/verification/recovery, cookie flags/CSRF/origin, Google/TOTP, bootstrap/invitations/role revocation, private signed uploads/denied access, real scanner outage/reject/clean, complete synthetic booking/payment/refund flow. Local fakes are not evidence for these cloud operations.

## Remaining gates

Actual values, cloud IAM/provisioning approval, trusted TLS hosting, scanner and retention decisions, security/abuse/rate-limit review, operational monitoring/backups and reconciliation of incomplete business modules are prerequisites to production. No production-readiness claim.

References: https://docs.cloud.google.com/storage/docs/access-control/signed-urls and https://docs.cloud.google.com/storage/docs/public-access-prevention .
