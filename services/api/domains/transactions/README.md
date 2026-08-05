# Transaction orchestration (P2-4)

This domain is an orchestration and immutable-snapshot layer. It is not an accounting,
payment-clearing, e-signature, warehouse, carrier, or CRM system. All bundled providers are
deterministic local sandboxes and every provider response reports that production is not ready.

## Authoritative sequence

1. Sales creates a quote version from a real inquiry. Product, SKU, price, MOQ, lead time, and
   commercial terms are copied into immutable quote-line snapshots.
2. Submission evaluates the organization approval policy. Only OWNER/ADMIN may approve, reject,
   send, configure providers, trigger sandbox callbacks, or retry sensitive steps.
3. Sending freezes the approved version, generates a deterministic local PDF, and returns a bearer
   token once. Only its SHA-256 hash is stored; a repeated send never returns the plaintext token.
4. Buyer acceptance marks that accepted version and its inquiry as authoritative WON. Revenue
   attribution uses the accepted frozen total grouped by currency, never inquiry intent values.
5. If e-sign is enabled, the signed webhook gates payment creation. A verified successful payment
   gates the single idempotent ERP/WMS order, which may create one shipment. CRM uses stable upserts.

## Quote lifecycle contract

- `POST /api/v1/quotes/{quote_id}/withdraw` and
  `POST /api/v1/quotes/{quote_id}/revise` are OWNER/ADMIN-only and require
  `Idempotency-Key`.
- A sent quote must be withdrawn before revision. Withdrawal locks the quote and current version,
  records actor/time/audit/timeline evidence, and invalidates the buyer token. Revision creates V2+
  from a locked terminal/pre-send state; ordinary version creation cannot bypass this flow.
- V1 remains an immutable historical snapshot. An accepted quote is permanently closed to both
  withdrawal and revision.
- Official PDFs are generated only by `LocalQuoteDocumentProvider` using ReportLab's Unicode CID
  font (`STSong-Light`), repeating table headers and page numbers. Stored bytes and SHA-256 are
  reused after freezing, so later reads cannot silently regenerate different commercial evidence.

## Failure and webhook rules

- Each downstream action has an `OrchestrationStep` with attempts, error, and
  PENDING/RUNNING/FAILED/SUCCEEDED state. A downstream outage never rolls back an already verified
  buyer, contract, or payment fact.
- Public and authenticated sandbox callbacks share the same HMAC ingestion path. Timestamp,
  timezone-aware `occurred_at`, event ID, payload shape, tenant, and signature are validated.
- Only a `PROCESSED` receipt returns `DUPLICATE`. A failed receipt with the same event ID and payload
  is retried safely and increments `attempt_count`; concurrent processing returns `IN_PROGRESS`.
  The same ID with different content is `409 EVENT_ID_CONFLICT`. Rejected
  signature/expiry receipts retain only a payload hash and rejection reason, not the raw payload.
- Every webhook response includes `classification`, `retryable`, and `attempt_count`. Contract,
  payment and shipment updates compare timezone-aware `occurred_at`; stale or invalid transitions
  are retained as ignored evidence. Refunds require a previously succeeded payment, and shipment
  progression is `CREATED -> PICKED_UP -> IN_TRANSIT -> DELIVERED`.
- CRM accepts only the monotonic stages `QUOTE_SENT`, `ACCEPTED`, `PAID`, `CREATED`, `PICKED_UP`,
  `IN_TRANSIT`, and `DELIVERED`. Both callback and manual synchronization compare source
  `occurred_at` under a row lock, so a delivered deal cannot regress.
- Every ignored contract, payment, shipment, or CRM update writes a uniform
  `STATUS_UPDATE_IGNORED` timeline record with classification, provider/event identifiers,
  current/requested state, source time, external ID, and `downstream_triggered=false`.

## Operating read models

- `GET /api/v1/approvals` is the OWNER/ADMIN global approval inbox.
- `GET /api/v1/orders` and `GET /api/v1/orders/{order_id}` provide tenant- and salesperson-scoped
  fulfillment views.
- Quote-version responses embed contract, payments, order, shipments, and orchestration steps so
  the operating UI does not infer downstream state from quote status.
- Manual shipment transitions use the same state machine, write timeline and audit evidence, and
  trigger the idempotent CRM synchronization step.

## Sandbox controls

Configure each kind through `POST /api/v1/transaction-providers` with `ESIGN`, `PAYMENT`, `ORDER`,
`CARRIER`, or `CRM`. Toggle outage/recovery with
`POST /api/v1/transaction-providers/{kind}/{outage|recover}`. The authenticated page can emit a
signed callback through `POST /api/v1/transactions/sandbox/events`, inspect receipts, and retry a
failed operation using `POST /api/v1/transactions/steps/{id}/retry`.

Real production use requires separately reviewed provider credentials, contracts, KYC, legal and
settlement configuration, carrier coverage, and CRM authorization. Sandbox success is not evidence
that any of those production services are connected.
