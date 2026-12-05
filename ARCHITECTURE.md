# Gatehouse architecture

Gatehouse runs one FastAPI process with PostgreSQL 16. The API process also starts an order-expiry task and a webhook worker. Persisted hold deadlines and delivery state let both resume after restart.

## Request and data flow

```mermaid
flowchart LR
    Client[HTTP client] --> Routes[FastAPI routes]
    Routes --> Validation[Authentication, tenant scope, validation]
    Validation --> Domain[Domain services]
    Domain --> Tx[PostgreSQL transactions]
    Expiry[Order expiry task] --> Tx
    Tx --> DB[(PostgreSQL)]
    DB --> Queue[Persisted webhook deliveries]
    Queue --> Worker[Webhook worker]
    Worker --> Receiver[Subscriber endpoint]
```

1. Protected routes resolve the caller, check resource visibility and permission, then validate inputs. Lists apply the caller's scope and use keyset pagination.
2. Inventory writes serialize per event. When required, writes take an organization authorization guard or a request idempotency lock before the event lock. Inventory, promo redemptions, seats and price snapshots commit with the order. The same event lock coordinates payment, cancellation, expiry and refunds. [Lock order](DECISIONS.md#d03--locking-and-inventory-invariants)
3. Inventory released by individual order cancellation, expiry or refund goes to the waitlist before it returns to sale. Event cancellation instead clears its waitlist and reimburses qualifying tickets within the cancellation transaction.
4. Business transactions append outbox events. A trigger creates delivery rows for subscriptions eligible at event time, including team-scoped subscriptions. The worker uses its own connection pool to claim and record attempts, and sends signed HTTP requests between those transactions. [Outbox](DECISIONS.md#d04--transactional-outbox) · [Delivery and retries](DECISIONS.md#d18--webhook-engine-and-team-scoped-recipients-a08)

## Ownership boundaries

| Package | Owns | Shared rule it must respect |
| --- | --- | --- |
| `identity/` | Users, sessions, login throttling, organization membership, permissions | Resolve the caller before any lookup; cross-tenant is 404 |
| `teams/` | Team tree, team membership, `covers`/`leads` scope (Addendum A) | Access never flows up or sideways ([roles.md](roles.md)) |
| `events/` | Events, ticket types, seat maps (`seats.py`), discovery, covers | Inventory counters change only under the event lock |
| `orders/` | Orders, pricing snapshots (`pricing.py`), promos, seat allocation, payment, expiry, ticket view and transfer (`tickets.py`), inventory release | Price values are written once at creation and never updated |
| `finance/` | Refunds, ledger reads, event cancellation | A ticket can appear in at most one refund. Ledger net equals payments minus refunds |
| `waitlist/` | FIFO entries and in-transaction promotion | Freed stock goes to the waitlist before public sale |
| `attendees/` | Check-in, attendee list, CSV import and export | Export reads one consistent snapshot |
| `webhooks/` | Subscriptions, SSRF-safe destinations, signing, delivery worker | The worker sends HTTP between transactions |
| `db/` | Pool, `transaction()`, `lock_event()`, migrations, idempotency, ledger, outbox | Short transactions and consistent read snapshots |
| `api/` | Error envelope, input parsing, cursors, serialization, admission queues | Same error shape on every route |

## How the design evolved

| Stage | What changed | How it fit the existing design |
| --- | --- | --- |
| Original spec (A01–A06) | Identity, tenancy, events, orders, payments, refunds, ledger, waitlist, check-in, CSV, covers | Built the transaction helper, event lock, outbox and idempotency store first, then each domain on top |
| Addendum A — teams (A07–A08) | Nested teams, team-scoped event access, team-scoped refunds/ledger/webhooks | A shared scope layer applies organization roles and team subtrees on affected routes. `events.team_id` and two team tables were added. The outbox trigger captures eligible webhook subscriptions in the business transaction |
| Addendum B — money, promos, seats, transfers (A13) | Fees, tax, promo codes, reserved seats, ticket transfer | Pricing is a pure function (`orders/pricing.py`) applied once and stored. The existing event lock serializes promo and seat allocation. Transfer is a ticket update plus one outbox event. Migration 0009 backfills prior pricing and refund values. The subsequent migrations add promos, fixed seat inventory and transfer counts |

## Data model

Built from migrations `0001`–`0012`. `schema_migrations` records applied files and their SHA-256.

```mermaid
erDiagram
    users ||--o{ sessions : has
    users ||--o{ memberships : has
    organizations ||--o{ memberships : has
    organizations ||--o{ teams : has
    teams |o--o{ teams : "parent of"
    teams ||--o{ team_memberships : has
    memberships ||--o{ team_memberships : "required for"
    organizations ||--o{ events : owns
    teams |o--o{ events : "scopes (optional)"
    events ||--o{ ticket_types : has
    ticket_types ||--o{ seats : "seated types"
    events ||--o{ promo_codes : has
    promo_codes ||--o{ promo_ticket_types : "limited to"
    promo_codes ||--o{ promo_redemptions : counts
    users ||--o{ orders : places
    events ||--o{ orders : for
    orders ||--o{ order_items : contains
    orders ||--o| promo_redemptions : uses
    orders |o--o{ tickets : issues
    seats |o--o{ tickets : "assigned over time"
    orders ||--o{ refunds : has
    refunds ||--o{ refund_tickets : covers
    orders ||--o{ ledger_entries : records
    ticket_types ||--o{ waitlist_entries : queues
    organizations ||--o{ webhook_subscriptions : has
    outbox ||--o{ webhook_deliveries : fans_out
    webhook_subscriptions ||--o{ webhook_deliveries : receives
    webhook_deliveries ||--o{ webhook_attempts : logs
```

| Area | Tables | Rules enforced in PostgreSQL |
| --- | --- | --- |
| Identity | `users`, `sessions`, `login_failures`, `organizations`, `memberships` | Sessions belong to users. Memberships are unique per organization and user |
| Teams (A) | `teams`, `team_memberships`, `events.team_id` | A team member must already be an organization member; parent team must be in the same organization |
| Inventory | `events`, `ticket_types` (`quantity`, `held`, `sold`), `seats` (B) | Nonnegative counters, no oversell; seated quantities ≤ 5,000; seat `status`/`order_id` consistent; one live ticket per seat (`tickets_active_seat`) |
| Orders | `orders`, `order_items`, `tickets`, `idempotency_records` | `total = subtotal − discount + fees + tax`; price, fee, tax and seat columns are immutable after insert (triggers); ticket codes unique |
| Promos (B) | `promo_codes`, `promo_ticket_types`, `promo_redemptions` | Code unique per event (stored uppercase); one redemption per order and per (code, user) |
| Money | `refunds`, `refund_tickets`, `ledger_entries` | One payment entry per order, at most one ledger entry per refund, a ticket's `refunded_cents` never exceeds price paid + fee + tax |
| Waitlist | `waitlist_entries` | One entry per user per ticket type; identity column gives FIFO order |
| Delivery | `outbox`, `webhook_subscriptions`, `webhook_deliveries`, `webhook_attempts` | One delivery per (outbox row, subscription) |
| Media | `event_covers` | One cover per event |

**Transfers** have no separate table. A transfer updates the ticket's holder, rotates its `code`, increments `transfer_count` (CHECK 0–3) and writes one `ticket.transferred` outbox event. The transfer preserves order, seat and prices.

**How older orders keep their values.** Migration `0009_pricing.sql` adds the new money columns with defaults and backfills them once: `subtotal_cents = total_cents`, `price_paid_cents = unit_price_cents`, zero fee and tax, and `refunded_cents` from the existing refund links. Immutability triggers then freeze pricing on existing and new orders. Events and ticket types created before Addendum B have 0 % tax and zero fees. Stored idempotent responses are kept, so replaying an old request returns its original body ([D21](DECISIONS.md#d21--addendum-b-pricing-and-refund-history)).
