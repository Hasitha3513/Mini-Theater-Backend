# Live backend module inventory — 17 December 2026

CONNECTED means the stated local API-backed subset, not liveGCP or production acceptance. Demo modules remain unchanged. All39 navigation routes rendered at1280x800 and390x844 in an isolated synthetic browser fixture; zero horizontal overflow. Reachability does not imply functional completeness.

| ID | Module / route | Coverage | Actual boundary |
|---|---|---|---|
| A01 | Administrative Dashboard — `/admin/dashboard` | PARTIAL | Canonical booking/income/refund/net totals; charts and drilldowns remain demo. |
| A02 | Cinema Room Management — `/admin/rooms` | PARTIAL | Create rooms; backend prospective update, schedules/extras/fees/discounts. No edit/gallery UI. |
| A03 | Room Category Management — `/admin/room-categories` | REPRESENTATIVE | Persistent draft/published catalogue; separate from room engine. |
| A04 | Room Availability Management — `/admin/availability` | PARTIAL | Authenticated availability API and customer quote form; dedicated admin grid not connected. |
| A05 | Booking Management — `/admin/bookings` | PARTIAL | Canonical list, cancellation/completion, review links; rescheduling not implemented. |
| A06 | Booking Calendar Management — `/admin/booking-calendar` | PARTIAL | Canonical booking list presented; actual calendar/timeline not connected. |
| A07 | Time Slot Management — `/admin/time-slots` | PARTIAL | Room opening intervals and step limits enforced; dedicated editor not connected. |
| A08 | Pricing Management — `/admin/pricing` | PARTIAL | Room hourly pricing, prioritized discounts and accepted fingerprint; advanced tariff engine pending. |
| A09 | Additional Fee Management — `/admin/fees` | PARTIAL | Room fixed/percentage fees and immutable lines; separate fee module not connected. |
| A10 | Additional Charge Management — `/admin/charges` | PARTIAL | Configured room/service charges only; independent charge catalogue engine pending. |
| A11 | Additional Service Management — `/admin/services` | REPRESENTATIVE | Catalogue separate from operational room extras; explicit warning. |
| A12 | Customer Account Management — `/admin/customers` | PARTIAL | Own customer profile API; full cross-customer administration not connected. |
| A13 | Customer History Management — `/admin/customer-history` | PARTIAL | Own derived booking/event history; read-only admin history route not connected. |
| A14 | NIC Verification Management — `/admin/nic-verifications` | PARTIAL | Synthetic profile/document checks, status/expiry/eligibility and admin queue; real scanning blocked. |
| A15 | Payment Management — `/admin/payments` | PARTIAL | Canonical payment-bearing bookings; no gateway or bank integration. |
| A16 | Payment Verification Management — `/admin/payment-verification` | CONNECTED | Submission/rejection/new-slip resubmission/idempotent approval; synthetic local tests. |
| A17 | Invoice Management — `/admin/invoices` | CONNECTED | Immutable invoice snapshot and valid sample PDF download; minimal PDF styling. |
| A18 | Transaction Management — `/admin/transactions` | PARTIAL | Booking list at route; canonical financial journal exists separately. |
| A19 | Advertisement Management — `/admin/advertisements` | REPRESENTATIVE | Draft/published catalogue; advertising delivery/analytics not connected. |
| A20 | Offer Management — `/admin/offers` | REPRESENTATIVE | Catalogue only; actual room discounts use room configuration. |
| A21 | Promotion Management — `/admin/promotions` | REPRESENTATIVE | Catalogue only; campaign qualification engine not connected. |
| A22 | Discount Management — `/admin/discounts` | REPRESENTATIVE | Catalogue only; room-bound prioritized discounts operate separately. |
| A23 | Promotional Code Management — `/admin/promo-codes` | REPRESENTATIVE | Catalogue only; codes supported on room-bound discount rules. |
| A24 | Customer Loyalty Management — `/admin/loyalty` | PARTIAL | One event ledger, earning/redemption/refund obligations; tiers/expiry/benefit engine pending. |
| A25 | Rewards Management — `/admin/rewards` | PARTIAL | Create/update API, create/redeem UI, stock/validity/customer limits; advanced eligibility pending. |
| A26 | Referral Programme Management — `/admin/referrals` | PARTIAL | Own direct graph, cycle prevention, one qualified award; cross-customer hierarchy UI pending. |
| A27 | Income Management — `/admin/income` | PARTIAL | Approved and manual journal income totals; route shows dashboard summary. |
| A28 | Expense Management — `/admin/expenses` | CONNECTED | Append-only simulated expense/income journal with idempotency. |
| A29 | Financial Management — `/admin/finance` | PARTIAL | Canonical totals/net/refunds; advanced financial reporting pending. |
| A30 | Reports and Analytics — `/admin/reports` | PARTIAL | Shared financial/booking totals; exports and analytics not connected. |
| A31 | Notification Management — `/admin/notifications` | PARTIAL | Customer in-app event stream; admin notification management not connected. |
| A32 | Email Template Management — `/admin/email-templates` | REPRESENTATIVE | Plain-text draft/published catalogue; no email delivery. |
| A33 | Website Content Management — `/admin/website-content` | REPRESENTATIVE | Structured text snapshots; website rendering/publishing engine not connected. |
| A34 | Media Management — `/admin/media` | PARTIAL | Private document metadata/GCS boundary; media library and screening video policies pending. |
| A35 | Administrative User Management — `/admin/users` | PARTIAL | Existing bootstrap/staff invitations at /admin/staff; full user administration not connected. |
| A36 | Role and Permission Management — `/admin/roles` | PARTIAL | Server-owned roles checked per request; no arbitrary permission editor or role removal. |
| A37 | System Settings — `/admin/settings` | PARTIAL | Canonical policy fields connected; complete original A–P field list unavailable. |
| A38 | Audit Log Management — `/admin/audit-logs` | PARTIAL | Canonical business audit/events stored; dedicated admin audit viewer not connected. |
| A39 | Help and Support Management — `/admin/support` | UNVERIFIED | Existing demo support retained; live support workflow not connected. |

Additional connected routes: refunds request/review/reserve/complete; private uploads and quarantine; /admin/staff existing MFA invitations. No legacy browser business records are automatically imported into provider accounts. Full enhancement master settings/layout/inventory fields and production retention/scanning remain pending reconciliation.
