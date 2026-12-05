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

## D05 — Credentials, sessions and login throttling

Use the pinned `cryptography` package's Argon2id with a random 128-bit salt, 32 MiB of memory, three iterations, one lane and a 256-bit output. Store a PHC-encoded hash. Verify absent accounts against a randomly generated process-local dummy hash with the same cost. Each process admits at most 32 credential operations and runs at most two password jobs off the event loop. Up to eight login transactions in that process can hold pool connections at once. An exhausted admission budget returns a generic JSON 503.

Register and login issue 256-bit URL-safe random tokens. PostgreSQL holds SHA-256 token digests and database-clock expirations 24 hours after issue. Registration and its first session commit together. Every protected route uses `authenticate(request)` to resolve the public principal and session digest. Logout deletes that session. Shared response serializers allowlist user properties. API responses carry `Cache-Control: no-store` and the server disables access logs. The default bind is local loopback. Deployment beyond local loopback requires TLS at the ingress.

Registration, login and member lookup use the same lowercase ASCII email address with a dot-atom local part and DNS-style domain. Names accept 1 to 200 characters with some non-whitespace content. Identity request bodies have a 16 KiB transport cap. Login treats structurally valid short password inputs as failed credentials and caps password length at 1,024 characters.

Each login transaction takes a PostgreSQL advisory transaction lock keyed by a domain-separated 64-bit digest of the normalized email. The database counts failures newer than the current UTC time minus 60 seconds. The first ten failed attempts return the same 401 envelope on existing and absent emails. The eleventh commits a failure and returns 429 when the count exceeds ten. Further attempts, including correct passwords, return 429 without adding failures while the count exceeds ten. A success leaves earlier failures in the window. Expired rows are reclaimed in bounded batches on failed attempts. Decisions use the database clock and the failure response is raised after the transaction commits.

## D06 — Tenant access and membership writes

For private resources, resolve the caller first and use `require_org_access(connection, org_id, actor_id)` or an equivalent tenant-scoped join. Use `require_org_permission(role, OrgAction.…)` for the action check after resource visibility. Use `organization_role(connection, org_id, actor_id)` to obtain the caller's role in the resource's tenant for event and order rules. `require_event_visibility(role, published=…)` permits member access to drafts. Public acquisition flows use `authenticate` and `require_published_event(published=…)` before checking business eligibility. `require_order_access(actor_id=…, buyer_id=…, tenant_role=…, action=OrderAction.…)` enforces buyer ownership for payments and cancellations and tenant membership for viewing another buyer's order.

Every existing-organization membership write takes the same organization row lock through `lock_org_access` within a READ COMMITTED transaction. This helper re-reads the actor's membership after acquiring the lock. Resolve the target and authorize the action again before parsing buffered fields and writing. Within the lock, demotion and deletion of an owner verify another owner exists. Creation inserts the organization and first owner in one transaction. Downstream writes that depend on a stable role take the organization lock before the event lock and any descendant rows, then recheck the relevant resource and permission. Receive request bodies outside write locks.

Membership target lookup for PATCH and DELETE precedes the owner action check when the organization is visible. An owner adding a member receives 404 for an unknown email before any independent role or extra-field validation. Account lookup in the add-member flow is available only after owner authorization. Member-list visibility and the page query share a read-only snapshot. Cursor encryption binds both lists to the caller and resource type, and binds member lists to the organization ID.

## D07 — Event dates, visibility and discovery

Events store the IANA zone, both original wall times at database timestamp precision, and both derived UTC instants. Resolve local times by converting each fold to UTC and back to the zone, keeping candidates that reproduce the requested wall time. Choose the earliest UTC candidate, or return `400 invalid_local_time` when there is none. A timezone-only PATCH reinterprets both existing wall times in the new zone. A change to either local time or the zone validates the complete resulting interval. A title or description change preserves the stored dates and UTC instants.

Private reads use one read-only snapshot for membership, event and ticket types. Writes recheck membership under the A02 organization guard. Public reads select published events only. Detail reads resolve the event and its ticket types in one snapshot. The event lists use indexed keysets on creation time and ID, with tenant indexes for private and organization-filtered public queries. Publication needs an existing ticket type and leaves an already published event unchanged. A cancelled event is private and rejects event and ticket-type mutations. Cancellation is assigned to A05. Cover storage is assigned to A06.

## D08 — Inventory contract for A04 and A05

Each `ticket_types` row holds configured capacity and current `held` and `sold` counts. PostgreSQL checks that both counters are nonnegative and together fit within quantity. Availability is derived as `quantity - held - sold`. Use `bigint` for prices and downstream monetary totals. Future order data must store the state and allocation quantities that justify each counter transition. A transition and its order, ticket, ledger and outbox mutations belong to the same transaction.

Use `events.store.require_event` to resolve the actual tenant. Use `lock_org_access` first for tenant-authorized management writes. Use `events.store.lock_event_for_write` to acquire the existing event advisory lock and then the event row. Recheck state and authorization using locked data. Fetch ticket-type rows with `require_ticket_type(..., for_update=True)` in ascending ID order, followed by orders and then dependent rows as specified in D03. Public acquisition does not need an organization membership guard. A worker must use the same hierarchy, including releasing any preliminary claim transaction before locking the event.

`events.store.adjust_inventory` applies guarded signed deltas to one locked ticket type. A false return means no update occurred. The caller must reject or roll back the transition and its associated writes. Call `sales_open(event, ticket, now)` with an aware authoritative time after locks are acquired. The start bound is inclusive and both sales end and event start are exclusive. Check lifecycle and authorizations separately.

| Future transition | Held delta | Sold delta |
| --- | ---: | ---: |
| Create pending hold for n tickets | +n | 0 |
| Convert a pending hold to paid tickets | −n | +n |
| Issue n complimentary tickets directly | 0 | +n |
| Expire or cancel a pending hold | −n | 0 |
| Release n refunded or voided sold tickets | 0 | −n |

Each delta must happen once per persisted source transition, including on retries and races with expiry. On a release that makes tickets available for sale, process eligible waitlist entries in organizer-defined order under the same event lock. Allocate promoted holds in the releasing transaction before commit so a public purchaser cannot claim the released capacity first. If any promotion delivery happens asynchronously, commit its reservation and outbox entry in that transaction. Order, payment, refund, expiry and waitlist workflows and their end-to-end tests are assigned downstream. A03 verifies the locks, guarded counters and quantity reduction with local fixtures.

## D09 — Request limits for downstream routes

The shared JSON stream budget is 1 MiB, and identity routes use 16 KiB. The JSON reader counts the actual stream bytes and requires application/json. A04 should apply its order schema and verify the maximal official order request fits its chosen route-specific bound. CSV and cover routes need their own media handling and official size limits, including any multipart overhead, with streaming byte enforcement before write locks. Keep authentication and tenant visibility checks ahead of media decoding and domain validation. The organizer's downstream contracts determine concrete limits.
