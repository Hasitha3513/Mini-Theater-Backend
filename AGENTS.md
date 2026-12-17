# Theater New backend

- This repository owns FastAPI backend changes only. Never commit/push the separate frontend repository as part of backend delivery.
- Read README.md and docs/ARCHITECTURE.md before implementation. Latest explicit owner decisions win.
- Approved: FastAPI, GCP Identity Platform, PostgreSQL/Cloud SQL, HttpOnly cookie sessions, customer email/password and Google providers, invite-only staff, private GCS screening uploads.
- Do not create/deploy cloud resources, enable billing, send emails/SMS or upload sensitive documents without explicit task authorization. Use fictional test data.
- Provider credentials/passwords stay with Identity Platform. No custom password store/JWT issuer, client-assigned roles or demo identity headers.
- Preserve frontend prototype data and unrelated changes. No production NIC/payment/banking behavior is authorized here.
- Test provider/repository boundaries, authorization, CSRF/revocation and idempotency. Report actual tests and gaps. Never claim live GCP verification from fakes.
- Commit/push only to the owner-specified backend origin; use a feature branch, no force push or merge. Never commit secrets, virtualenvs or credentials.

## Staff onboarding (BACKEND-002)
- Bootstrap is a trusted interactive operator CLI only. Permanent project/tenant marker closes it forever; no HTTP reset/backdoor/default admin password.
- Only recent-MFA Super Admins create/cancel invitations; acceptance checks fresh verified-email/MFA proof, exact intended email/current UID, active issuer and project/tenant scope.
- Store invitation digests only; secret returned once in no-store response, link fragment only. Never send real email or implement frontend screens without task scope.
- One pending invite per scoped normalized email; accept/cancel/reissue must remain transactional and race-safe. Role grants revoke application sessions and require fresh login.
- Migration0002 must precede deployment; test rollbacks only on disposable databases. Preserve original account/session records. No general staff role-edit/removal endpoint is approved by this task.


## Owner task BACKEND-INTEGRATION-001
- Latest owner scope permits code, migrations and non-force source delivery in this backend and separately in Mini-Theater frontend, on codex/ branches; never main/deployment. Preserve unrelated frontend UI changes.
- Business contracts/current limits: docs/BUSINESS_API.md and MODULE_INVENTORY.md. One canonical SQL booking/event source, owner/room locks, immutable accepted quotes/invoices, explicit idempotent refund posting.
- GCP configuration and scanner remain unset. Never bypass quarantine, trust client roles, import browser personas or claim real-cloud acceptance. Temporary QA fixtures stay outside runtime source.
