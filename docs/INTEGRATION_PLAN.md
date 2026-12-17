# Backend integration execution baseline — 17 December 2026

Owner task THEATER-NEW-BACKEND-INTEGRATION-001 authorizes code, migrations and non-force feature-branch source delivery in both repositories. No cloud deployment, IAM expansion or billing actions are authorized. Historical frontend approvals remain unchanged.

## Verified starting boundary

FastAPI provides Identity Platform cookie exchange, SQL account/session/role checks, CSRF, operator bootstrap and MFA staff invitations. GCS only has an internal resumable adapter. React has isolated demo/live auth applications. No live booking/profile/document/payment/benefit API exists initially. Existing frontend UI/pagination edits remain unstaged.

## Sequence and canonical records

1. Preserve auth contracts and rerun existing tests. Keep production PostgreSQL, injected SQLite/provider/storage doubles only in tests.
2. Add upload intent metadata with generated private keys, purpose/owner/expiry, checksum/generation and quarantine state. Approved prototype limits: identity JPEG/PNG/PDF5MiB; payment additionally WebP5MiB. No automatic deletion or unimplemented scanner claim. Signing requires configured private GCS and workload credentials.
3. Add profiles, account identity submissions/reviews/policy snapshots. Preserve14 statuses; account-level eligibility precedes holds/payments. Only simulated extraction/validation is permitted. Historical browser records are not automatically imported into real accounts.
4. Add configured rooms/schedules/pricing, accepted quotes and booking reservations. Lock canonical room rows transactionally, check UTC deadlines/overlap, both buffers and pending-review locks. Idempotency keys bind owner/request.
5. Add payment submissions/reviews and immutable invoice/finance/notification/event rows. Explicit refund lifecycle and cumulative points reversals share transaction boundaries. Money uses integer minor units. No external financial processing.
6. Incrementally connect separate live React screens through typed API contracts; no fallback to mock success. Inventory39 modules and label actual coverage rather than inferring completion from routes.

## Integrity, configuration and acceptance

Project+tenant+provider UID owns accounts; SQL roles and current sessions authorize every operation. Auth email verification is not NIC approval. Retain existing approved provisional reservation/pricing/refund/benefit defaults and accepted snapshots. Preserve existing records with additive migrations only. Administrative actions require current staff authority; staff-management mutations retain recent MFA.

Test auth/CSRF/ownership, upload spoofing/expiry/replay, identity gates, transactional competing holds, approval/refund/event idempotency and demo/live isolation. Run migration upgrade/check/rollback on disposable PostgreSQL only. Run backend lint/type checks/tests, frontend typecheck/build/tests and real browser inspections. Distinguish fakes from liveGCP evidence.

## Blockers / pending

No actual GCP project, region, HTTPS origins, private bucket, runtime identity or CloudSQL configuration supplied. Owner replied “ok” without values. Live cloud acceptance BLOCKED; continue local code/tests. Real document scanning, retention/deletion schedule and production eligibility remain unresolved; no unsafe public preview or automatic deletion. Original master Section23 fields remain unavailable; retain authorised fallback and do not claim exact completeness. No real OCR/payment/bank/SMS integration.
