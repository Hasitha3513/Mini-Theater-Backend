# Theater New backend

- This repository owns FastAPI backend changes only. Never commit/push the separate frontend repository as part of backend delivery.
- Read README.md and docs/ARCHITECTURE.md before implementation. Latest explicit owner decisions win.
- Approved: FastAPI, GCP Identity Platform, PostgreSQL/Cloud SQL, HttpOnly cookie sessions, customer email/password and Google providers, invite-only staff, private GCS screening uploads.
- Do not create/deploy cloud resources, enable billing, send emails/SMS or upload sensitive documents without explicit task authorization. Use fictional test data.
- Provider credentials/passwords stay with Identity Platform. No custom password store/JWT issuer, client-assigned roles or demo identity headers.
- Preserve frontend prototype data and unrelated changes. No production NIC/payment/banking behavior is authorized here.
- Test provider/repository boundaries, authorization, CSRF/revocation and idempotency. Report actual tests and gaps. Never claim live GCP verification from fakes.
- Commit/push only to the owner-specified backend origin; use a feature branch, no force push or merge. Never commit secrets, virtualenvs or credentials.
