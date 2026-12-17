# Cinema business API — integration increment

All paths below use `/api/business/v1`. Existing `/api/auth/v1` sessions, verified email, current SQL roles, staff MFA and signed CSRF apply. Every POST requires exact allowed Origin and X-CSRF-Token; responses are no-store. No client role or demo-persona header is trusted. Validation errors never echo credentials. Only `GET /rooms` is public (configured service required).

| Contract | Behaviour |
|---|---|
| GET/POST /profile | Own synthetic profile; critical changes invalidate identity. |
| POST /identity/submit | Cleared owned front/back IDs plus explicitly simulated extracted fields; match profile/NIC/date and minimum age. No OCR or government API. |
| GET /admin/identity; POST /admin/identity/{account_id} | Recent-MFA Super Admin review with reason; approval requires current system validation. |
| GET /rooms; POST /admin/rooms[/{id}] | Scoped rooms; explicit opening intervals, closed dates, limits, extras, fees and prioritized discounts. Customer DTO omits discount definitions/codes. Existing snapshots are preserved. |
| GET /configuration; POST /admin/configuration | Canonical provisional policy; current request snapshots retained. |
| POST /availability | BookingInput returns available, server_now and quote with fingerprint. No hold created. |
| POST /bookings | Same BookingInput + current quote_fingerprint. Owner+room row locks, overlap/buffer check, account identity gate and idempotency. Price/policy changes require a new quote. |
| GET /bookings; GET /admin/bookings | Canonical customer/staff lists, limit/offset. Staff scope checked server-side. |
| POST /bookings/{id}/payment | Cleared owned sample-slip ID. Validate deadline on server. Pending/rejected payment review retains reservation lock until an explicit staff close. |
| POST /admin/bookings/{id}/payment | approve flag + mandatory reason. One confirmation/invoice/income/points award on retries. |
| POST /bookings/{id}/actions | cancel or complete + reason. Staff closes submitted reviews; completion only after confirmed session end. Cancellation never refunds/reverses points. |
| GET /bookings/{id}/invoice | Authorized minimal sample PDF from immutable paid snapshot; not a tax/accounting certificate. |
| GET /payment-instructions | Clearly fictional bank label/reference; never transfer money. |
| POST /bookings/{id}/refunds; GET /refunds | Request amount/reason; one active request, current policy snapshotted, paid remainder/window/status/non-refundable room/cap checks. Admin list uses admin_view=true. |
| POST /refunds/{id}/actions | review/information/approve/reject/process/complete/cancel + reason. Approval reserves; explicit completion posts one separate negative journal and cumulative eligible points reversal. |
| GET /events | Own canonical notifications/financial/points events, balance and reversal obligation. No second balance store. |
| GET /admin/dashboard | Booking/review counts, income/refunds/net totals. |
| GET /rewards; POST /admin/rewards[/{id}] | Point cost, dates, stock and customer limits. |
| POST /rewards/{id}/redeem | Owner lock, sufficient points, stock and stable idempotency key. Snapshot redemption in same event ledger. |
| GET/POST /referrals | Immutable pre-booking direct relationship; scoped graph lock blocks concurrent cycles. One qualifying approved-booking event, zero default reward, no indirect rewards or clawback. |
| GET/POST /admin/catalogues/{kind}; POST .../{id}; POST .../{id}/publish | Explicitly REPRESENTATIVE structured-text catalogue. Draft/published separate; not connected to operational engines. |
| GET/POST /admin/journal | Recent-MFA Super Admin append-only fictional income/expenses. Idempotency prevents retry duplicates. |

Pricing is integer LKR minor units; decimal half-up per line. One room-scoped eligible discount, highest numeric priority then stable ID; equal-priority overlaps rejected. Percentage fee uses discounted room base. More advanced global tariffs/tier-benefit engines remain incomplete (module inventory).

## Private document lifecycle

POST `/uploads`: purpose identity_front/identity_back/payment_slip, declared content_type/size, synthetic_document=true. Server assigns opaque unique private key and returns ten-minute signed PUT URL. Content-Type, exact Content-Length and x-goog-if-generation-match:0 are signed; browser supplies Content-Type and no-overwrite header, automatically supplies byte length. No URL/token is stored in SQL or browser storage. Up to10 active intents per owner, serialized on the account.

Identity JPEG/PNG/PDF; slips additionally WebP; positive maximum5MiB. POST `/{id}/complete` reads actual size/MIME/checksum/generation and a generation-pinned prefix; mismatches/signature spoofing reject. Scanner must independently return clean before READY. No configured scanner => QUARANTINED, downloads and business submission blocked. Calling completion again can recheck that same quarantined generation after a trusted scanner becomes available. Scanner outage returns safe503, never approval. Fake scanner is injected only by tests.

GET `/uploads` paginates own records. POST `/{id}/cancel` marks pending/quarantined records cancelled, without deleting objects. POST `/{id}/download` authorizes owner or appropriate staff and issues a two-minute generation-pinned attachment URL only for READY. URLs are bearer capabilities until expiry; do not log/copy/store them. Cancelling a database record cannot revoke previously issued URLs instantly.

GCS signing checks uniform bucket access and public-access-prevention=enforced before issuing a capability. Private bucket metadata read and signing permissions must be configured. Workload ADC signing uses THEATER_STORAGE_SIGNER_EMAIL plus IAM signBlob; no service-account key in browser. No IAM grants are performed by application code. Local key-backed ADC can sign directly if explicitly supplied by the operator outside Git.

Expired/incomplete/rejected/cancelled records do not automatically delete GCS objects. Retention, soft delete, quotas/cost controls, scanning service and cleanup jobs require owner policy; do not claim these exist. Large screening video/resumable playback/transcoding remains outside these small document contracts.
