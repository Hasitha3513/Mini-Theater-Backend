# THEATER-NEW-BACKEND-INTEGRATION-001 — implementation increment

Date:17 December2026. Status: core local integration implemented; complete work package PARTIAL; realGCP/scanning acceptance BLOCKED. No production/deployment claim.

## Delivered architecture and behaviour

Existing React/Vite and FastAPI code preserved. Default demo mode and canonical fictional browser records remain isolated. Live mode now connects public room catalogue, customer profile/synthetic identity/documents, reservations/payments/invoices/refunds/activity/rewards/referrals and administration queues/configuration/journal. Existing cookie auth, CSRF, server-owned roles, bootstrap/invitations/MFA remain the authority. No new dependencies introduced in this increment.

Additive SQL migrations0003–0006 create owner-bound private uploads, synthetic profiles/identity snapshots, scoped rooms, canonical bookings, business event ledger, refund requests, central policy, direct referral graph, reward catalogue and representative draft/published catalogues. No auto-seed/reset/browser import is used. SQL room+owner locks serialize holds; pending/rejected review retains locks. Accepted quotes/invoices/deadlines survive configuration updates. UTC API timestamps drive refresh-recovering countdowns. Quote fingerprints prevent silently accepting a changed price/policy.

Document intents use signed exact-size/non-overwriting PUT access. Finalization verifies storage metadata, generation/checksum/signature. READY requires a trusted scan; no scanner means QUARANTINED. Owner/appropriate staff authorization and generation-pinned short-lived download links apply. Signing requires explicit private bucket policy. No actualGCS upload or real document was used.

Financial processing is simulated. Payment approval posts confirmation, immutable sample invoice, income, points and notification once. Refund approval reserves only; explicit completion posts separate negative finance and cumulative new-point reversal events. Cancellation preserves paid records and never posts a refund or points reversal. Reward redemption shares the ledger and rejects insufficient points; refund shortfalls become visible obligations, not cash charges. Direct referrals qualify once from approved bookings; no indirect rewards or automatic clawback.

## Verification actually executed

- Backend Ruff lint/format and strict mypy passed. Local Docker image build passed; no image was published.
- PostgreSQL17 migrations upgraded, compared with SQLAlchemy metadata, downgraded to0002 and re-upgraded on a disposable database; no drift detected. Existing authentication tables remained. Never run this destructive rollback on a real business database.
- Backend full suite:99 passing tests, including actual PostgreSQL concurrent hold (one201/one409) and concurrent approval (one income/points event), provider/storage/scanner doubles, auth/CSRF/ownership, spoofed/expired uploads, profile/identity gates, payment rejection/resubmission, immutable invoices, refunds/reversals/obligations, rewards, referrals and catalogue/journal idempotency. Test-only Starlette/httpx deprecation warning remains.
- Frontend typecheck, production demo build and live-mode build passed. Unit suite174 passed across11 files (includes10 new business-client tests and2 transport tests). Existing Zod annotation warnings are non-fatal. No frontend lint script or dedicated component suite exists.
- Complete browser fixture: synthetic identity system validation → room/extra/price → hold → slip submission → admin approval → customer confirmation → PDF download → notifications/35points. A second hold recovered after refresh (30:00 then29:55). Final quote-fingerprint creation retested successfully.
- Browser fixtures use the actual new React screens and FastAPI contracts with injected fake identities/storage/scanner and an isolated SQL fixture. A test-only proxy supplies fixture sessions; this DOES NOT validate real login, TLS, provider cookies, OAuth, MFA or GCS. Fixture code stays outside application/runtime/Git. Cleared synthetic document metadata was preseeded; browser did not upload to realGCS.
- All39 admin navigation routes rendered at1280x800 and390x844 (78 checks), zero horizontal overflow. All12 customer workspace routes checked at390px, zero overflow. Light and dark booking screenshots reviewed. This is not a formal WCAG audit or every-feature acceptance.
- Browser defects corrected: availability refresh cleared form/quote; retained same-key loaded data now preserves forms. Naive fixture timestamps caused an immediately expired countdown; all relevant API times now serialize UTC.
- Local ignored screenshots/geometry: frontend `docs/evidence/business-integration/`. Source-only delivery excludes these private artifacts.

## Coverage and incomplete scope

See MODULE_INVENTORY.md (frontend BACKEND_MODULE_INVENTORY.md) for every original module. Reachable routes do not imply connected engines. Catalogues are explicitly REPRESENTATIVE and publishing them does not activate pricing/CMS/advertising engines.

Incomplete: advanced tariff/global discount/tier/expiry/benefit rules; customer-specific room search/details/gallery polish; backend rescheduling/extensions; dedicated calendar/timeline/chart/report exports; layout/inventory operational synchronization; cross-customer account/history/referral/audit/support interfaces; arbitrary role editor/removal; complete original A–P settings fields; CMS/media rendering and screening-video pipeline. Existing demo functionality remains available separately. Historical browser balances/invoices are preserved locally, not migrated into real identities.

Known technical limits: minimal sample PDF styling; public room catalogue unpaginated; notifications are event history without read/unread preferences; no background expiry/scanning/retention jobs, rate/abuse limits or production monitoring; application-mediated locking requires all writers to use these APIs; no database exclusion constraint for direct SQL writers. Room updates are prospective and do not yet present impact acknowledgement. Reward redemption is simulated fulfilment. Some settings are API-only. These are remaining work, not completed production features.

## Owner configuration / acceptance gates

No actual project ID/region/HTTPS origins/CloudSQL/private bucket/workload identity or scanner was provided. “ok” answers did not provide values or select a scanner. No resources, IAM grants, billing, deployment, real user/email/SMS/payment/bank/NIC integration occurred. RealGCP acceptance remains BLOCKED. See backend GCP_DEVELOPMENT_SETUP.md for exact operator prerequisites. Retention/deletion/soft-delete and scanning decisions remain pending; do not add an always-clean bypass.

Next: supply development configuration and trusted scanning decision; validate real-provider auth/private upload flow; then complete the explicit partial modules in dependency order and reconcile original missing master settings. Do not describe this increment as completion of all10 phases.

## Source delivery

Backend branch: codex/business-integration in Hasitha3513/Mini-Theater-Backend. Frontend branch: codex/full-backend-integration in Hasitha3513/Mini-Theater. Owner authorised task-only commits/non-force pushes. Main and unrelated frontend UI changes are preserved. Frontend timing regression test uses the pre-existing local dynamic end-time fixture correction so tests no longer depend on a fixed26hour clock advance; no related business logic is changed. Commit hashes/push verification are reported in chat after delivery. No cloud publication.
