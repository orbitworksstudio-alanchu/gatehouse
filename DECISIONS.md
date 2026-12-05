# Engineering decisions

## D01 — Runtime and trust boundaries

Compose generates an independent PostgreSQL administrator password, application password and 256-bit pagination key in a named credentials volume. The one-shot writer publishes each secret atomically. PostgreSQL and the API mount that volume read-only, with file ownership limiting each reader. The API runs as UID 10001 with a read-only root filesystem and no Linux capabilities. The application database role owns only its schema, allowing automatic migrations. The database port stays on the Compose network and TCP database authentication uses SCRAM. Keep the database and credential volumes paired for recovery.

Use one async Psycopg pool per API process with 1–12 connections, at most 64 queued checkouts, a two-second checkout timeout and a ten-second statement timeout. Readiness checks the latest migrated schema record over a live connection with a one-second checkout budget. Operational loss returns a JSON 503. Unexpected failures return a generic JSON 500. Both operational codes are local conventions because A01 defines business error codes through 429. Unmatched paths and methods use the specified 404 envelope. HTTP errors sent before an ASGI request is formed are handled by the HTTP server.

Migration files are contiguous `NNNN_name.sql` scripts. Apply pending migrations and ledger entries in one transaction under a dedicated advisory lock, verifying the installed SHA-256 prefix before writing. Add an onward migration once a file has been applied. Use transaction-compatible SQL in this runner.

## D02 — Request order, pagination and serialization

For protected handlers, resolve the principal first, look up the resource within the principal's tenant or other authorized visibility, check action permission, validate input, then check domain conflicts. Return 404 for a cross-tenant resource. Keep FastAPI body models and validation-sensitive path and query declarations out of protected route signatures. Read and validate inputs explicitly at the relevant stage. `parse_json` streams up to 1 MiB by default, accepts UTF-8 `application/json`, and rejects duplicate keys, unexpected fields, type coercions and invalid JSON. Routes with an official size or file contract supply their own bound and parser.

List queries apply visibility and normalized filters on every page, order by `created_at ASC, id ASC`, and use a composite keyset boundary `(created_at, id) > (%s, %s)` when a cursor is supplied. Use `timestamptz` and a bytewise ID collation so the index and cursor share an ordering. Fetch one extra row. A cursor encrypts and authenticates the last visible row's position with AES-256-GCM. Bind it to the resource, tenant and normalized filters, including caller-specific visibility when it changes the result. Treat the token solely as a page boundary.

Use `json_response` at API boundaries to serialize aware timestamps in UTC with a `Z` suffix. Use 192-bit URL-safe random IDs for public resources. Use integer cents in JSON and PostgreSQL `bigint` with domain bounds and overflow checks when money columns are introduced.

## D03 — Locking and inventory invariants

Business services use one short explicit `transaction(pool)` at PostgreSQL's READ COMMITTED default. Pass the same connection to repositories and the outbox. An exception escaping this boundary rolls back every write. Translate expected failures outside the transaction or use a savepoint for a deliberately recoverable statement. Release the connection before external network calls.

For writes, take any required organization-level authorization or membership guard first. For every inventory-affecting operation, then acquire `lock_event(connection, organization_id, event_id)` before locking any event or descendant row and before any authoritative inventory read. Recheck tenant scope, permission if it can change, availability and current state under the relevant locks before updating. Acquire the event row, ticket-type rows ordered by ID, order rows ordered by ID, then dependent ticket, refund or waitlist rows in deterministic type and ID order. Acquire higher-order locks before touching lower-order rows. Keep event inventory work to one event per transaction. Apply the same hierarchy to hold expiry and other background jobs. If a worker claims work in a short preliminary transaction, release it before entering this hierarchy.

Every state transition that changes capacity or consumption must serialize through the same event lock, including holds, confirmation, expiry, refunds, cancellation and waitlist allocation. The next domain assignment must enforce database constraints and guarded updates for nonnegative counters and capacity, and test concurrent buyers against the invariant. A01 verifies the lock primitive and rollback against PostgreSQL.

## D04 — Transactional outbox

Domain code calls `enqueue(connection, organization_id=..., topic=..., payload=...)` within its mutation transaction. Rows are durable upon commit and invisible to other transactions until commit. Keep credentials, payment input and signing secrets out of event payloads. A later migration may add durable delivery state and leases. The delivery worker must claim or record state in short database transactions and perform HTTP between transactions. Its retry, idempotency and destination validation rules come from the official spec.
