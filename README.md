# Gatehouse

Gatehouse is the backend API for a multi-tenant event ticketing system. It supports authentication, organization and event management, public discovery, reserved and general-admission inventory, promo codes, ticket transfers, orders with service fees and tax, mock payments, refunds, a financial ledger, FIFO waitlists, coordinated event cancellation, ticket check-in, attendee CSV import and export, event covers, nested teams and signed, team-scoped webhooks.

[Judge guide](JUDGE-GUIDE.md) · [Architecture](ARCHITECTURE.md) · [Requirements](docs/REQUIREMENTS.md) · [Decisions](DECISIONS.md) · [Agent harness](HARNESS.md)

## Run

From the repository root, with Docker Engine and Compose available:

```sh
docker compose up
```

From another terminal:

```sh
curl --fail --silent --show-error http://localhost:8080/api/health
```

The ready response is HTTP 200 with `{"status":"ok"}`. First startup builds pinned images, generates credentials, initializes PostgreSQL and applies the SQL migrations automatically. Only the API publishes a port, bound to IPv4 loopback. `docker compose restart` keeps the database and cursor key. For a disposable installation, `docker compose down -v` discards both named volumes and the next startup initializes fresh state.

## Test

With this project's Compose services running:

```sh
docker compose run --rm --build tests
```

The suite runs in its own container against a separate disposable PostgreSQL service (`test-db`), so it never shares data or background workers with the running API. It uses PostgreSQL to verify sessions, tenant isolation, error precedence, pagination and concurrent writes. The suite also checks event publication, DST conversion, readiness and migrations. Order, finance and attendee tests use real TCP requests with PostgreSQL lock barriers to verify concurrency and reconcile persisted inventory, ticket states, ledger totals, waitlist priority and outbox events. Webhook tests use local loopback receivers, a local test certificate authority and a fake DNS resolver, so they never contact external hosts.

The independent HTTP suite covers Addendum B and its interactions with the original specification and Addendum A. It includes an integer-cent financial oracle, quick and complete runs, and machine-readable per-case results. [Independent acceptance instructions](acceptance/README.md)

## Benchmark

`tests/benchmark.py` builds the full-scale fixture through the public API, measures the seven scoring routes with 50 concurrent clients and then checks persisted inventory, order, ticket and ledger invariants in PostgreSQL. Run it in its own Compose project so it never touches the normal installation:

```sh
docker compose -p gatehouse-bench up -d --build --wait db api
docker compose -p gatehouse-bench --profile test run --rm --build --no-deps \
    -e DB_HOST=db -e PYTHONPATH=. tests python tests/benchmark.py --base http://api:8080
docker compose -p gatehouse-bench --profile test down -v
```

The fixture has one organization, 100 events, 11,715 tickets and 5,410 ledger entries. Each route gets 250 warm-up and 2,000 timed requests from 50 clients, with default pagination. On the final application commit `b697a82`, all seven routes met the 500 ms p95 threshold. The largest p95 was 376.06 ms (organization order list). All 14,000 timed requests returned expected statuses, and persisted financial and inventory checks passed.

| Route | p95 (ms) | Timed requests | Unexpected |
| --- | ---: | ---: | ---: |
| Public event list | 328.88 | 2,000 | 0 |
| Public event detail | 126.95 | 2,000 | 0 |
| Order detail | 172.07 | 2,000 | 0 |
| Organization order list | 376.06 | 2,000 | 0 |
| Attendee list | 354.08 | 2,000 | 0 |
| Ledger | 357.01 | 2,000 | 0 |
| Order creation | 358.70 | 2,000 | 0 |

[Environment and reconciliation](docs/engineering-log.md#a16--final-release-verification) · [Benchmark method](DECISIONS.md#d19--full-scale-benchmark-method-a10)

## Identity API

Send JSON for structured request bodies and multipart form data for file uploads. Protected routes take an `Authorization: Bearer <token>` header. The registration or login response provides the token. User objects contain `id`, `email`, `name` and `created_at`. An organization contains `id`, `name`, `slug` and `created_at`.

| Method and path | Access | Body | Success |
| --- | --- | --- | --- |
| `POST /api/auth/register` | Public | `email`, `password`, `name` | 201 `{user, token}` |
| `POST /api/auth/login` | Public | `email`, `password` | 200 `{user, token}` |
| `POST /api/auth/logout` | Signed in | Empty | 204 |
| `GET /api/me` | Signed in | — | 200 `{user}` |
| `POST /api/orgs` | Signed in | `name`, `slug` | 201 `{org}` |
| `GET /api/orgs` | Signed in | — | 200 `{items, next_cursor}`, each item is an organization with the caller's `role` |
| `GET /api/orgs/{orgId}` | Member | — | 200 `{org}` |
| `GET /api/orgs/{orgId}/members` | Member | — | 200 `{items, next_cursor}`, each item contains `user` and `role` |
| `POST /api/orgs/{orgId}/members` | Owner | `email`, `role` | 201 `{user, role}` |
| `PATCH /api/orgs/{orgId}/members/{userId}` | Owner | `role` | 200 `{user, role}` |
| `DELETE /api/orgs/{orgId}/members/{userId}` | Owner | Empty | 204 |

Registration accepts passwords of 10 to 1,024 characters. Emails are case-insensitive and stored lowercase. Slugs are 3 to 40 lowercase letters, digits or hyphens. The creator becomes an owner. Owners can add an existing user as an `owner` or `staff`, subject to the organization's last-owner rule.

Lists default to 50 items, cap `limit` at 100 and return the oldest records first. Pass the opaque `next_cursor` as `cursor` on the same list with the same caller. A null cursor marks the final page. Organization lists order by organization creation and member lists by membership creation.

Tokens expire after 24 hours. Logout revokes the token used for that request. The eleventh failed login for an email in a rolling 60-second window returns `429 rate_limited`. Even a correct password receives 429 while more than ten failures remain in that window. Error bodies use `{"error":{"code":"…","message":"…"}}`.

## Events and ticket types

In the table, `E` stands for `/api/orgs/{orgId}/events`.

| Method and path | Access | Body | Success |
| --- | --- | --- | --- |
| `POST E` | Owner or staff | `title`, `description`, `timezone`, `starts_at_local`, `ends_at_local`, optional `team_id`, `tax_rate_bps` | 201 `{event}` |
| `GET E` | Member | — | 200 `{items, next_cursor}` |
| `GET E/{eventId}` | Member | — | 200 `{event, ticket_types}` |
| `PATCH E/{eventId}` | Owner or staff | Any subset of event creation fields; changing `team_id` needs owner or lead of both teams | 200 `{event}` |
| `POST E/{eventId}/publish` | Owner or staff | Empty body or empty JSON object | 200 `{event}` |
| `POST E/{eventId}/ticket-types` | Owner or staff | `name`, `price_cents`, either `quantity` or `seats`, optional `fee_cents`, `max_per_order`, `sales_start`, `sales_end` | 201 `{ticket_type}` |
| `PATCH E/{eventId}/ticket-types/{ttId}` | Owner or staff | Editable ticket-type fields. Seated types have fixed labels and capacity. | 200 `{ticket_type}` |
| `GET /api/events` | Public | — | 200 `{items, next_cursor}` |
| `GET /api/events/{eventId}` | Public | — | 200 `{event, ticket_types}` |
| `GET /api/events/{eventId}/ticket-types/{ttId}/seats` | Public, published event | `limit`, `cursor` | 200 `{items, next_cursor}` |

New events are drafts. Publishing requires a ticket type and is idempotent. Organization members can read all statuses. Public discovery shows published events only and accepts an optional `org` slug on the list. An unknown slug produces an empty list. Private and public lists page oldest first, and cursors are bound to their endpoint and applicable tenant, caller and filter. Event and ticket-type responses use opaque IDs in `org` and `event` references.

Supply an IANA time zone and local timestamps without offsets. The API rejects nonexistent local times and resolves ambiguous times to the earlier UTC instant. A timezone-only edit preserves both local clock values and recalculates their UTC instants. The UTC end must follow the start. UTC responses end in `Z`.

A ticket type accepts integer `price_cents` and `fee_cents` from 0 to 100,000,000. An event accepts integer `tax_rate_bps` from 0 to 2,500. Fees and tax default to zero. General-admission quantities range from 1 to 1,000,000. The per-order limit ranges from 1 to 1,000 and defaults to 10. The sales window opens at `sales_start` when supplied, and closes at the earlier of `sales_end` and event start. Omit either bound or use JSON null to clear it. `remaining` subtracts both held and sold inventory from quantity. A quantity reduction below held plus sold returns `409 quantity_below_sold`.

A seated ticket type accepts 1–5,000 unique labels in `seats`. Each label has 1–10 ASCII letters, digits or hyphens. Labels match without regard to case and responses preserve creation spelling. Its quantity is the label count, `seated` is true and `remaining` counts available seats. The seat map returns `{label, status}` in creation order, with status `available`, `held` or `sold`.

## Promo codes (Addendum B)

All three routes require an organization owner or staff with access to the event. The path prefix is `/api/orgs/{orgId}/events/{eventId}/promo-codes`.

| Method and path | Input | Success |
| --- | --- | --- |
| `POST` | `code`, `discount_type`, `discount_value`, optional `max_redemptions`, `ticket_type_ids`, `starts_at`, `ends_at`, `active` | 201 `{promo_code}` |
| `GET` | `limit`, `cursor` | 200 `{items, next_cursor}` |
| `PATCH /{promoId}` | `max_redemptions`, `ends_at`, `active` | 200 `{promo_code}` |

Codes use 4–32 ASCII letters, digits or hyphens, are returned uppercase, and are unique per event (`409 promo_code_taken`). The discount is `percent` from 1 to 100 or `amount` from 1 cent. Omit eligible ticket types or supply an empty list to cover all types on the event. An optional UTC validity window includes its start and excludes its end. Codes default to active. A null redemption limit means unlimited, and an explicit limit must be positive. The response includes `id`, `redemptions` and `created_at`. Reducing the limit below the current count returns `409 max_redemptions_below_used`. Use `active: false` to deactivate a code.

Send one optional `promo_code` when creating an order. Unknown, inactive, out-of-window and inapplicable codes all return `400 invalid_promo_code`. A full code returns `409 promo_code_exhausted`. A user who already holds or has paid for an order with the code receives `409 promo_code_already_used`. Each successful order reserves one redemption. Cancelling or expiring an unpaid order releases its redemption. Paid, refunded and partially refunded orders retain theirs.


## Orders and tickets

| Method and path | Access | Input | Success |
| --- | --- | --- | --- |
| `POST /api/events/{eventId}/orders` | Signed in, published event | `Idempotency-Key`, `items` with `ticket_type_id` and `quantity` or `seats`, optional `promo_code` | 201 `{order, tickets}` |
| `POST /api/orders/{orderId}/pay` | Buyer | `card_number` string | 200 `{order, tickets}` |
| `POST /api/orders/{orderId}/cancel` | Buyer | Empty body | 200 `{order}` |
| `GET /api/orders/{orderId}` | Buyer or event organization member | — | 200 `{order, tickets}` |
| `GET /api/me/orders` | Buyer’s orders | `limit`, `cursor` | 200 `{items, next_cursor}`, each order includes `tickets` |
| `GET /api/me/tickets` | Matching holder email | `limit`, `cursor` | 200 `{items, next_cursor}` |
| `GET /api/tickets/{ticketId}` | Current holder | — | 200 `{ticket}` |
| `POST /api/tickets/{ticketId}/transfer` | Current holder | `to_email` | 200 `{ticket}` |
| `GET /api/orgs/{orgId}/orders` | Owner or staff (team staff: covered events) | `limit`, `cursor` | 200 `{items, next_cursor}` |

Order creation combines duplicate lines before checking each per-order limit. It checks all requested lines against the published event, sales window and remaining inventory. Seated lines use `seats` instead of `quantity`. The per-order limit counts all selected labels for a type. Unknown or duplicate labels, including across split lines, return `400 validation_error`. If any requested seat is already held or sold, the entire order returns `409 seat_unavailable`. A pending order includes `expires_at` and an empty `tickets` array. The default hold lasts 600 seconds. A purchase with a zero total is paid immediately.

For mock payments, send the string `4242424242424242` for success or `4000000000000002` for a decline. Payment captures the hold and issues one ticket per unit. A decline leaves the hold in place. Cancelling or expiring a pending order releases its hold. The API processes overdue holds automatically at startup and during operation.

Order items contain `ticket_type_id`, `quantity`, original `unit_price_cents` and assigned labels for seated lines. Orders report `subtotal_cents`, `discount_cents`, `fees_cents`, `tax_cents` and `total_cents`. Each ticket reports `price_paid_cents`, `fee_cents`, `tax_cents`, `refunded_cents`, `seat` and `transfer_count` alongside its original price, holder, status and identifiers. General-admission tickets have a null seat.

Purchases and waitlist promotions snapshot prices when the order is created. Percentage discounts round down per eligible ticket. Amount discounts stop at the ticket price. The service fee is charged in full. Tax applies to the discounted price plus the fee, rounded to the nearest cent with halves rounded up. A zero-price ticket with a fee requires payment.

Send 1–255 printable ASCII characters as the creation key. A matching key and normalized body replay the original 201, including its original order status and ticket array, while the event remains published. Reordering labels or lines, splitting a line or changing the case of a label or promo code preserves the request identity. A different selection, event or promo code with the same key returns `409 idempotency_conflict`. A rejected acquisition leaves the key available for a retry. The server keeps keys and payment input out of public order objects.

A valid ticket can transfer up to three times before its published event starts. The recipient email must differ from the current holder and may belong to someone who has yet to register. A transfer preserves the ticket ID, seat, order and prices and rotates the check-in code. The previous code immediately returns 404 on check-in. The current holder retrieves the new code through the ticket detail or ticket list. Checked-in and void tickets return `409 ticket_checked_in` and `409 ticket_void`. A closed transfer window returns `409 transfer_closed` and a fourth transfer returns `409 transfer_limit_reached`. Previous holders receive 404 from the holder routes. Buyers keep their order and see updated holder information with the code omitted for tickets held by someone else. Owners and authorized staff retain access to codes through organization-scoped views.

## Refunds, ledger, waitlists and event cancellation

| Method and path | Access | Input | Success |
| --- | --- | --- | --- |
| `POST /api/orgs/{orgId}/orders/{orderId}/refunds` | Owner, or lead of the order's event | `Idempotency-Key` header and `{"ticket_ids":["…"]}` | 201 `{refund, order}` |
| `GET /api/orgs/{orgId}/ledger` | Owner (all entries) or team lead (entries for led events) | `limit`, `cursor` | 200 `{items, next_cursor, summary}` |
| `POST /api/events/{eventId}/ticket-types/{ttId}/waitlist` | Signed in, published event | No body | 201 `{position}` |
| `DELETE /api/events/{eventId}/ticket-types/{ttId}/waitlist` | Signed in | No body | 204 |
| `GET /api/events/{eventId}/ticket-types/{ttId}/waitlist/me` | Signed in | — | 200 `{position}` or 404 |
| `POST /api/orgs/{orgId}/events/{eventId}/cancel` | Owner | No body | 200 `{event}` |

Refunds apply to tickets of a `paid` or `partially_refunded` order. The refund returns the selected tickets' discounted prices and tax to the original buyer. The service fee is retained and each void ticket stores its refunded amount. Refunded tickets become `void`, their inventory is released and the order becomes `refunded` once every ticket is void, otherwise `partially_refunded`. A ticket from another order returns `400 validation_error`. A void ticket returns `409 already_refunded` and a checked-in ticket returns `409 ticket_checked_in`. Any failure refunds nothing. Duplicate IDs in one request count once. Keys behave like order keys: a matching key and ticket set replay the original 201, a different request with the same key returns `409 idempotency_conflict`, and a failed request leaves the key unused. A refund object contains `id`, `order`, sorted `ticket_ids`, `amount_cents` and `created_at`.

Ledger items contain `id`, `org`, `order`, `type` (`payment` or `refund`), `amount_cents` and `created_at`, oldest first. Every successful ordinary refund creates one ledger entry, including refunds for zero cents. Replays return the original response. `summary` reports the sum of payments as `gross_cents`, the sum of refunds as `refunded_cents` and the difference as `net_cents`. It also returns retained `fees_cents` and `tax_cents`. For team leads, the summary covers the same led events as the entry list. Issuing a free order creates no payment entry.

A waitlist accepts a user while the ticket type has zero remaining units and the event has not started. Positions start at 1 and are first come, first served. Joining twice returns `409 already_on_waitlist`, available inventory returns `409 not_sold_out` and a started event returns `409 sales_closed`. When an order cancellation, expiry, refund or capacity increase frees units, the same transaction promotes the first waiting users, including after event start. Each promoted user receives a one-ticket order without a promo. Seated promotions assign a specific seat and start pending even at a zero total. Available seats are assigned to waiting users in seat creation order. A zero-total general-admission promotion settles immediately. Released units become available for other acquisitions once the queue is empty. Public purchases and new waitlist joins close at event start.

Cancelling an event is permanent and allowed for draft, published and started events. It voids every remaining ticket, including checked-in and complimentary tickets, refunds each of those tickets' paid price, fee and tax, cancels pending orders, clears waitlists without promoting anyone and removes the event from public routes. Tickets voided by earlier refunds retain their recorded refund. A second cancellation returns `409 event_cancelled`. Voiding a complimentary ticket releases its sold unit without creating a refund or ledger entry.

## Check-in, attendees and covers

In this table, `E` stands for `/api/orgs/{orgId}/events/{eventId}`.

| Method and path | Access | Input | Success |
| --- | --- | --- | --- |
| `POST E/check-in` | Owner or staff | `{"code":"…"}` | 200 `{ticket}` |
| `GET E/attendees` | Owner or staff | Optional `q`, `limit`, `cursor` | 200 `{items, next_cursor}` |
| `POST E/attendees/import` | Owner or staff | Multipart `file` field with UTF-8 CSV | 200 `{imported, errors}` |
| `GET E/attendees.csv` | Owner or staff | — | 200 `text/csv` |
| `PUT E/cover` | Owner or staff | Multipart `file` field with PNG or JPEG | 200 `{cover_url}` |
| `GET /api/events/{eventId}/cover` | Public, published event | — | 200 PNG or JPEG bytes |

Check-in moves a valid ticket to `checked_in`, records the PostgreSQL UTC time in `checked_in_at` and leaves inventory unchanged. It returns `409 already_checked_in` or `409 ticket_void` for those states and `404 not_found` for codes outside the event or unknown codes. Check-in and attendee responses include the seat and current holder. The attendee list includes all ticket states. It uses oldest-first pagination, with cursors tied to the organization, event, caller and `q`. Search is a case-insensitive substring match on holder name or email. `%` and `_` are literal characters.

CSV imports accept up to 1,048,576 file bytes and 1,000 data rows following the exact header `email,name,ticket_type`. Names are preserved and emails use the same lowercase normalization as registration. Ticket-type names are exact and case-sensitive. A blank or invalid row or an unknown, ambiguous or seated ticket type produces a row-numbered error. Repeated attendees can receive one ticket per valid row. Each complimentary ticket consumes a sold unit and has zero price, fee and tax, with a null order. Insufficient inventory yields `409 sold_out` before any import ticket is issued. Cancelled events reject import with `409 event_cancelled`.

CSV export streams all event tickets with columns `ticket_id,email,name,ticket_type,seat,status,checked_in_at`. Values that spreadsheet apps may interpret as formulas are prefixed with an apostrophe in the export. Stored names, email and ticket types retain their original values. Each API process streams two exports at a time. Further authorized exports wait for a free slot without holding a database connection; see [Known limitations](#known-limitations).

Covers are limited to 5,242,880 file bytes and stored in PostgreSQL. The server detects and decodes PNG or JPEG from the bytes, up to 25 million total decoded pixels across at most 100 frames. Each upload replaces the previous image atomically. An event has `cover_url: null` until its first upload. Public retrieval returns the detected image type and returns `404 not_found` for a draft, cancelled, missing, or coverless event. Imports and covers enforce their file limits and a separate 64 KiB allowance for multipart framing and fields.

Each of these state changes records a transactional outbox message that drives [webhook delivery](#webhooks).

## Teams (Addendum A)

In this table, `T` stands for `/api/orgs/{orgId}/teams`.

| Method and path | Access | Body | Success |
| --- | --- | --- | --- |
| `POST T` | Owner (root); lead of the parent or an ancestor (child) | `name`, optional `parent_team_id` | 201 `{team}` |
| `GET T` | Member | `limit`, `cursor` | 200 `{items, next_cursor}` |
| `PATCH T/{teamId}` | Owner | `name`, `parent_team_id` or both | 200 `{team}` |
| `DELETE T/{teamId}` | Owner | Empty | 204 |
| `GET T/{teamId}/members` | Member | `limit`, `cursor` | 200 `{items, next_cursor}`, each `{user, role}` |
| `POST T/{teamId}/members` | Owner; lead of the team or an ancestor | `user_id`, `role` (`lead` or `member`) | 201 `{team_id, user, role}` |
| `DELETE T/{teamId}/members/{userId}` | Owner; lead of the team or an ancestor | Empty | 204 |

Team objects contain `id`, `org`, `name`, `parent_team_id` and `created_at`. Teams nest at most five levels deep (`400 team_too_deep`). A team cannot become its own ancestor (`400 team_cycle`), and a team with child teams or any event cannot be deleted (`409 team_not_empty`). Deleting a team removes its memberships. Removing a user from the organization removes all of their team memberships. A user can be in several teams with one role in each. Adding an existing member returns `409 already_member`. Only organization members can join a team. Leads can add only users who are already in a team of their led subtree, and only an owner can add someone's first team or remove their last one.

Events carry `team_id` (null when unassigned) on every response. Staff in at least one team see and manage only unassigned events and events in their teams' subtrees. Everything else returns 404 and is filtered out of event, order, attendee and ledger lists. Staff in no team keep organization-wide access. Leads can also refund and view ledger entries for events in their led subtrees. Changing an event's team requires the owner role or leading both the current and the new team. Public routes and buyers' own orders and tickets are unaffected. [roles.md](roles.md) has the full matrix and [D16](DECISIONS.md#d16--teams-and-hierarchical-authorization-a07-addendum-a) has the design. Leads manage their own [webhooks](#webhooks), which receive only events they lead.

## Webhooks

In this table, `W` stands for `/api/orgs/{orgId}/webhooks`.

| Method and path | Access | Input | Success |
| --- | --- | --- | --- |
| `POST W` | Owner, or a current team lead | `{"url":"https://example.com/receiver","events":["order.paid"]}` | 201 `{webhook, secret}` |
| `GET W` | Owner (all), lead (own) | `limit`, `cursor` | 200 `{items, next_cursor}` |
| `DELETE W/{webhookId}` | Owner (any), lead (own) | Empty | 204 |
| `GET W/{webhookId}/deliveries` | Owner (any), lead (own) | `limit`, `cursor` | 200 `{items, next_cursor}` |

Supported events are `order.paid`, `order.refunded`, `ticket.checked_in`, `waitlist.promoted`, `event.cancelled` and `ticket.transferred`. Duplicate names collapse and unknown names return `400 validation_error`. A webhook object contains `id`, `org`, `url`, `events`, `scope` (`organization` or `lead`), `created_by` and `created_at`. The `secret` appears only in the creation response. Each delivery-history item is one attempt: `id`, `webhook_id`, `event_id`, `event_type`, `attempt` (1–5), `status_code` (null when no response arrived), `outcome` (`in_progress`, `succeeded` or `failed`), `error`, `created_at` and `completed_at`. Lists are oldest first, default 50, maximum 100, with cursors bound to the caller, organization and webhook.

**Team scope.** A webhook created by an owner receives every subscribed event in the organization. A webhook created by a lead belongs to that lead and receives an event only if, when the event fires, the event's team is in the subtree of a team the creator leads. Unassigned events have no lead. A lead lists, deletes and reads history only for their own webhooks; anything else returns 404. Staff who lead nothing get 403. A lead who loses lead status keeps their webhooks, which receive nothing new until they lead again. Missed events are not replayed. Removal from the organization works the same way. A webhook's scope is fixed when it is created and never changes with its creator's role.

**Delivery.** Each delivery is an HTTP POST with `Content-Type: application/json` and the body `{"id":"…","type":"…","created_at":"…","data":{…}}`. The `id` is unique to the logical event and is identical on every retry, as are the body bytes. `data` holds the event fields and API objects: `order` for `order.paid` and `waitlist.promoted`, `refund` and `order` for `order.refunded`, `ticket` for `ticket.checked_in` and `event` for `event.cancelled`. Ticket codes, holder contact details, card input, tokens and secrets never appear in webhook bodies. Every attempt sends:

- `X-Gatehouse-Timestamp`: Unix seconds at the time of the attempt.
- `X-Gatehouse-Signature`: `sha256=` followed by the hex HMAC-SHA256 of `timestamp + "." + raw_body`, keyed with the webhook secret.

Receivers should verify the signature over the exact bytes received and deduplicate on `id`. Delivery runs in the background and never delays or fails the API request that triggered it. A non-2xx response, any redirect (never followed) or no response within five seconds is a failed attempt. A webhook gets at most five attempts, and the delay after failed attempt n is `WEBHOOK_RETRY_BASE_SECONDS × 2^(n−1)` (2 s by default). Deliveries and retry schedules are stored in PostgreSQL and resume after a restart. Deleting a webhook cancels its queued and scheduled attempts. An attempt already in flight is recorded as failed with error `interrupted`, because its request cannot be recalled. A result committed before the deletion is kept.

**Destinations.** Only `http` and `https` URLs without credentials or fragments are accepted. Registration rejects any destination that resolves to a loopback, private, link-local, cloud metadata or other non-public address, including IPv4-mapped and alternate numeric forms. Each attempt resolves the name again, rejects it if any answer is forbidden and connects to a validated address, keeping certificate and hostname verification for HTTPS. Proxy environment variables are ignored. If the resolver itself fails, registration returns `503 service_unavailable` and can be retried. A name that does not exist is still accepted. `WEBHOOK_ALLOWED_HOSTS` (default empty) is a comma-separated list of exact hostnames, matched case-insensitively, that skip the address check. [D18](DECISIONS.md#d18--webhook-engine-and-team-scoped-recipients-a08) describes the design and its guarantees.

A `ticket.transferred` notification contains the ticket without its code, plus `from_email` and `to_email`. Delivery subscriptions follow the same event-time team scope as other notifications.

## Architecture

| Path | Responsibility |
| --- | --- |
| `gatehouse/main.py` | API assembly, lifespan and database-backed readiness |
| `gatehouse/api/` | Public error envelope, request parsing, keyset pagination and serialization |
| `gatehouse/db/` | Connection pool, transactions, migrations, idempotency, ledger and outbox |
| `gatehouse/events/` | Event lifecycle, discovery, timezone conversion, inventory and cover storage |
| `gatehouse/attendees/` | Check-in, attendee listings, complimentary import and CSV export |
| `gatehouse/orders/` | Acquisition, payment, settlement, ticket issuance, cancellation, expiry and the inventory release boundary |
| `gatehouse/finance/` | Refunds, the organization ledger and coordinated event cancellation |
| `gatehouse/waitlist/` | FIFO waitlist membership and in-transaction promotion |
| `gatehouse/teams/` | Team hierarchy, team membership routes and the shared hierarchical authorization scope |
| `gatehouse/webhooks/` | Webhook routes, SSRF-safe destination validation, pinned signed delivery and the retry worker |
| `gatehouse/identity/` | Authentication, membership, tenant visibility and permission rules |
| `docker/` | Automatic random credentials and application database role |
| `tests/` | Contract and PostgreSQL integration tests |

Gatehouse runs one FastAPI process and one PostgreSQL database. Inventory writes share a per-event transaction lock. An order records its integer-cent pricing, seat holds and promo redemption in that transaction. Payment and refunds use those snapshots. The order-expiry task reads stored deadlines. Webhook delivery uses a transactional outbox and a separate worker pool to resume queued sends after a restart. [Architecture and data model](ARCHITECTURE.md) · [Engineering log](docs/engineering-log.md)

## Known limitations

- **Tested platform.** All measurements ran on one Apple M3 Pro host, inside a Colima Linux arm64 VM with 4 vCPUs and 5.8 GiB of memory. Client, API and PostgreSQL shared that VM. Linux amd64 images were built and tested only under emulation, early in the project. Performance on native amd64 or on the organizer's hardware has not been measured.
- **Loopback port.** Compose publishes the API on `127.0.0.1:8080` for the local grader.
- **Load beyond 50 clients.** The published requirement is 50 concurrent clients, and the [benchmark](#benchmark) measures exactly that. Probes at 100 concurrent clients completed registrations, logins, orders and public reads with no errors (see the [engineering log](docs/engineering-log.md#a121--final-corrections)). No capacity figure is claimed beyond that.
- **Bounded request admission.** A single uvicorn process serves the API, and every limit below applies per process. Requests queue rather than fail, but each queue has a fixed length and a maximum wait. A request that cannot get a slot in time receives `503 service_unavailable`. That code is not in the published error list and appears only under overload or when the database is unreachable.

  | Resource | Concurrent | Queue | Maximum wait |
  | --- | ---: | ---: | ---: |
  | Database connections | 12 | 128 | 2 s |
  | Password hashing (registration and login) | 32 admitted, 2 hashing threads | 256 | 10 s |
  | CSV export streams | 2 | 32 | 10 s |

  On the test VM, a burst of 50 registrations or logins finished in about 2–3 s, because Argon2id hashing is deliberately expensive. A webhook registration whose DNS lookup fails also returns `503` and can be retried.
- **Base images.** The pinned `python:3.12.16-slim-bookworm` and `postgres:16.16-alpine3.23` images carry known operating-system advisories. They were triaged and the pins kept; the [engineering log](docs/engineering-log.md#a11--final-functional-compliance) lists them with the reasoning. Moving to Debian 13 or Alpine 3.24 is a platform change and was deferred.
- **Cold start.** A fresh clone reached health in 9.571 s using exact `docker compose up` with base images cached. Fully cold registry downloads were outside that measurement. [A16 run](docs/engineering-log.md#a16--final-release-verification)
- **Long exports.** A CSV export holds one database connection and a read-only snapshot while it streams. It is therefore subject to the database's 10 s statement timeout and 15 s idle-in-transaction timeout, as well as the connection limits above.
