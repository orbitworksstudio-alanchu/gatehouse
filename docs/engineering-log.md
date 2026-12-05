# Engineering log

## 2026-12-05 — A01 foundation

The assignment established Gatehouse's Compose runtime, PostgreSQL transaction conventions and shared API infrastructure. One Codex writer used `gpt-6.2-sol` at high effort, verified from native turn metadata.

Imported the permitted generic harness from `449c92f`, verified all ten skill links and initialized fresh Git history. The initial Gatehouse commit `c15ac25` was authored and committed at 11:05:46 AM EST on December 5. Added the container and dependency files, credential bootstrap, SQL migration, API helpers, transaction and outbox modules, integration tests and foundation documentation.

### Acceptance

The clean-clone application revision was `313590b551cfd6826377276de1cee512d063649e`. The local host used Apple Silicon with a Linux arm64 Colima engine (Docker 29.5.2, Compose 5.8.1).

| Check | Observed result |
| --- | --- |
| Exact root `docker compose up` | Fresh project and empty volumes returned ready HTTP in 4.049 s with cached base/build layers. An earlier passing build took 8.893 s. |
| Readiness | HTTP 200 and exactly `{"status":"ok"}`. Stopping PostgreSQL returned the JSON 503 envelope. Starting it restored HTTP 200. |
| Restart | A committed outbox marker, migration record and previously issued cursor all survived `docker compose restart`. |
| Reset | Scoped `docker compose down -v` and startup reached ready HTTP in 2.784 s. The marker disappeared, the old cursor failed and the migration was applied again. |
| Pytest | 40 passed, 0 failed, 0 skipped. Covered strict HTTP validation and precedence, forged and scope-mismatched cursors, UTC serialization, concurrent repeat migration, failed migration rollback, failed multi-row rollback, durable enqueue and event-lock contention. |
| Exposure | The API port mapped to `127.0.0.1:8080`. PostgreSQL had no host port binding. The application user could not read the administrator credential. |
| Linux amd64 compatibility | The pinned amd64 artifacts ran under Colima emulation. Compose reached health in 10.290 s with prebuilt images, and all 40 tests passed. |

### Defects corrected

- The local classic builder rejected `COPY --chmod`. The Dockerfile now uses permission instructions supported by that builder.
- A clean clone made with a restrictive umask copied unreadable application sources into the non-root container. Build steps now normalize source and initialization script permissions.
- Switched the test client to HTTPX's ASGI transport and changed the migration rollback test to induce a runtime SQL failure after DDL.

Fully cold registry downloads and native amd64 performance were outside the measured passing startup runs. The local classic builder could not select amd64 from the cached multi-platform indexes. The emulated check prebuilt the same sources against the amd64 child digests of those pinned indexes. Health was the only application route at the A01 checkpoint. The original conversation and raw machine evidence remain in private local storage.

## 2026-12-05 — A02 identity and tenancy

The starting revision was `3bcb03af1cb7a14de49eb8f5beb2ea0887858f03`. One Codex writer used `gpt-6.2-sol` at high effort, verified from native turn metadata.

| Check | Observed result |
| --- | --- |
| A01 baseline | 40 passed, 0 failed, 0 skipped on Linux arm64. |
| A02 and A01 regression | 64 passed, 0 failed, 0 skipped against upgraded PostgreSQL on Linux arm64. The suite includes 24 A02 cases. |
| Linux amd64 compatibility | 64 passed, 0 failed, 0 skipped in 38.49 s against emulated PostgreSQL on Apple Silicon. The classic builder used the amd64 child digests of the same pinned base images. |
| In-place database upgrade | Applied migration 0002, preserved the original 0001 checksum and application timestamp, and retained a committed A01 outbox marker. |
| Fresh Compose and HTTP | Exact `docker compose up` reached health in 3.093 s with cached images. An HTTP smoke test exercised all 11 identity routes through the loopback port on 8080. |
| Restart and reset | Restart preserved tokens, token revocation, memberships and failed-login state. A database stop returned JSON 503 and access recovered after the database started. Scoped reset reached health in 2.935 s and reapplied both migrations with fresh state. |
| Concurrent writes | PostgreSQL barriers confirmed simultaneous waiters for duplicate user, slug and membership writes, failed logins and three owner-mutation races. Fourteen overlapping failed logins produced ten 401s and four 429s with eleven stored failures. Every owner race retained exactly one owner. |
| Log and dependency checks | The Compose log check found none of the test credentials, tokens or Argon2 hash marker in API output. `pip-audit` 2.10.1 reported no known vulnerabilities in either Python lockfile on December 5. |

The first concurrency run showed that waiting login transactions could consume all pool connections. A process-level budget now reserves capacity for other requests, while PostgreSQL still serializes the same email. The first suite also caught a test SQL wildcard error, which was fixed by binding the pattern as a parameter. The A01 migration test now checks the complete migration prefix and injects a failing migration after its current end.

The startup measurements use cached image layers. Base-image advisory coverage and production-scale or native amd64 performance were outside the recorded checks. The private session evidence contains the supplied brief, native session record and verification logs.

## 2026-12-05 — A03 events and inventory

Local and remote `main` both started at `755a9d79ee06da71a63534f5212895db3a190f52` with a clean working tree. One Codex writer used `gpt-6.2-sol` at medium effort, verified from native turn metadata.

| Check | Observed result |
| --- | --- |
| Event API and regression | All 105 PostgreSQL-backed tests passed in 9.15 s, including 41 A03 tests and all 64 inherited tests. All nine routes were exercised. Coverage includes tenant isolation, cancellation fixtures, DST gaps and folds, ticket validation, pagination and error envelopes. |
| Overlap and constraints | PostgreSQL barriers confirmed overlapping publication and ticket PATCH requests, a quantity edit waiting on the event lock while a hold commits, and writes waiting during membership removal. Both disjoint edits survived. An edit below held plus sold returned 409, the raw database constraint rejected an invalid quantity, and both stale membership writes returned 404. |
| In-place upgrade | A02 ran on an isolated database before the update. Migration 0003 applied and the prior user, bearer session, organization and owner membership remained accessible. |
| Fresh Compose and restart | Exact `docker compose up` reached health in 3.711 s on Linux arm64 with cached build layers. A published event and ticket type remained identical after restart. |
| Dependency audit | `pip-audit` 2.10.1 reported no known vulnerabilities in the two existing Python lockfiles. |
| Public read probe | A local fixture of 56 published events, with up to 50 simultaneous clients, ran three waves of mixed list and detail requests. At 50 clients, list p95 was 53.56 ms and detail p95 was 57.27 ms, with zero errors across 150 requests. |

During review, changed non-temporal PATCH operations to preserve stored UTC instants across timezone-data updates. Accepted an empty JSON object for publication alongside a bodyless request, and adjusted the regression to exercise malformed JSON with the JSON media type and to distinguish the unsupported-media response. The clean-clone regression also corrected a discovery test that assumed its newest event would be on the first page after older performance fixtures were created. The test now follows the public cursors. The public read probe uses a small local dataset and cached images. The prescribed competition workload, coordinated cancellation, orders, payments, refunds, expiry, waitlist promotion and cover storage have separate acceptance work. D08 and D09 record the downstream inventory and request contracts.

## A04 — Transaction engine

On December 5, local and remote `main` started clean at `80ec4a919942645cffc46336a349c5bb722923ae`. Pytest collected 105 inherited cases. One writer used Codex `gpt-6.2-sol` at high effort, verified in the native turn record. The runtime candidate is `20fde98290c344f2ec8fc7acf430331dc8e70012`.

- All seven endpoints passed PostgreSQL-backed HTTP contract tests. The upgraded database passed 149 cases in 41.09 s. The release database passed 149 cases in 41.58 s, comprising 105 inherited cases and 44 A04 cases, with zero failures or skips.
- TCP race tests held PostgreSQL event locks and observed concurrent waiters before releasing the barriers. In each of two 50-buyer trials, ten requests reserved one of ten tickets and forty returned `sold_out`. In each of two 50-request replay trials, all responses matched and one hold existed. In each of two 50-payment trials, one payment succeeded, 49 returned `invalid_order_state` and the order had one ledger entry, one outbox event and four issued tickets.
- Same-event and cross-event conflicting-key trials each produced eight equivalent successes for one request identity and eight `idempotency_conflict` responses. In each payment/cancellation race, one transition committed. A payment observed waiting before the deadline lost to expiry after the deadline, with zero ledger rows and tickets. Thirty overlapping multi-item requests yielded six full holds and 24 `sold_out` responses. Quantity edits competing with a purchase preserved the capacity invariant. Three competing expiry processors and a public read released eight orders once. Test queries reconciled `held` against pending allocations and `sold` against nonvoid issued tickets.
- The A03 database retained its user, session, organization, owner membership, published event and ticket type when migration 0004 was applied. A clean clone with empty volumes reached `/api/health` on port 8080 in 3.041 s through exact `docker compose up` with cached layers. A full restart preserved orders, tickets, replay records, the ledger, the outbox and pending inventory. After a hold crossed its deadline while the API was stopped, the restarted worker released three units and preserved a separate unexpired hold. Four creation responses matched their original bytes after restart. The probe found neither mock card value in its inspected database rows or API and database logs.
- The scoped review verified parameterized SQL, tenant authorization before input validation, guarded inventory and state transitions, protected price snapshots, and allowlisted outbox data. Gitleaks found no leaks in the staged diff, clean tree or Git history. `pip-audit` 2.10.1 reported no known vulnerabilities in the two pinned Python lockfiles.

### Preliminary latency

The Linux arm64 Colima VM had four virtual CPUs and approximately 5.8 GiB of memory. The fixture used one hot event, two ticket types, 50 buyer identities and 300 initial orders, of which 25 were paid. Creation requested one unit of each type. Detail requests mixed pending and paid records, and the organization list returned the first 50 populated results. Each route ran 20 serial baseline requests, a 10-client warm-up and three timed 50-client TCP waves. Latencies use nearest-rank p95.

| Route | Serial p95 | 50-client p95 | Requests | Errors |
| --- | ---: | ---: | ---: | ---: |
| Order creation | 2.08 ms | 114.60 ms | 150 | 0 |
| Order detail | 4.09 ms | 91.71 ms | 150 | 0 |
| Organization orders | 4.22 ms | 112.42 ms | 150 | 0 |

The benchmark used a small, local fixture and cached images. The full competition workload, cold downloads, native amd64 and base-image advisory coverage were outside this run. Order-list status can reflect the period before the worker commits expiry. Inventory reads and purchase decisions process stale holds synchronously. FIFO waitlist promotion, refunds, the ledger API and coordinated event cancellation belong to A05. Attendee import and check-in belong to A06. Webhook delivery belongs to A07.

During verification, corrected the fixture SQL helper to handle updates without result sets and the restart probe to produce single-line JSON snapshots. The runtime review made replay byte-stable, added guarded expiry updates and kept raw card values at the HTTP boundary. Raw logs and the native session evidence remain in private local storage.

## A05 — Financial integrity

On December 5 at 12:24 EST, local and remote `main` both pointed to `d1e0f924cb5fb0bb094e8e12cae48056837ef30c` with a clean tree. The sole writer was Claude Code with model `claude-opus-5-5`, the first Claude implementation agent on this codebase. The session record does not expose a named reasoning-effort level. A baseline run of the inherited suite passed 149 of 149 cases.

**Scope delivered.** Migration 0005 adds refunds, refund tickets, ledger-to-refund linkage, waitlist entries and order provenance. It also adds integrity triggers and indexes. The release adds six endpoints in `gatehouse/finance/` and `gatehouse/waitlist/`. `orders/settlement.py` is the shared paid-order settlement path for purchases and free promotions. Waitlist promotion runs inside `orders.inventory.release_inventory`, and ticket-type capacity increases also promote waiters. [D13](../DECISIONS.md#d13--refunds-ledger-waitlist-and-event-cancellation-a05) records semantics, ambiguities and the lock hierarchy.

**Inherited transaction review.** The review covered lock order across purchases, payment, cancellation, expiry and detail repair, rollback paths, replay scoping, guarded counters, outbox payloads and logging. It found no material defect requiring a behavior change. The idempotency lock is taken after the organization guard and before the event lock, as D11 and D12 describe. Payment and cancellation recheck state under the event lock. Expiry rechecks under the event lock. A04 payloads contain no ticket codes or card input. One observed integration constraint is that check-in in A06 must use the event lock, because refund and cancellation updates guard ticket status and treat an unexpected concurrent change as an invariant failure.

**Verification.**

- Full suite on the candidate: 172 passed, 0 failed (149 inherited and 23 A05 cases) in 73.3 s. The repeated race subset passed three more times, 13 of 13 cases each time.
- The concurrency tests hold real PostgreSQL row or advisory locks until several application statements are observed waiting, then assert persisted state:
  - **A:** Thirty refunds of one ticket, in two trials, produced one refund and 29 `already_refunded` responses, with one release.
  - **B:** Thirty requests with the same key and permuted ticket order, in two trials, returned identical bytes and produced one refund, one ledger entry and one `order.refunded`.
  - **C:** Twenty overlapping ticket-set requests refunded no ticket twice.
  - **D:** Refunds raced 20 buyers without overselling.
  - **E:** Thirty public buyers competing with a cancellation that promoted three waiters all received `sold_out`. All three waiters received the units.
  - **F:** Concurrent joins and departures produced unique memberships and contiguous positions.
  - **G:** Three expiry processors and three detail reads expired four holds once and promoted four waiters in FIFO order.
  - **H–K:** Cancellation raced payment, refunds, order creation and five other cancellations. One cancellation succeeded, nothing stayed active, inventory returned to zero and the ledger net was zero.
- Every financial test ran `finance_reconcile`. It checks that gross equals the totals of orders that reached `paid` and that refunded totals equal both the refund-ticket prices and the prices of void ordered tickets. It also checks that the summary equals the SQL totals, that refunds per order stay within the order total, and that `order.refunded` and `waitlist.promoted` messages match refund rows and promoted orders. The inherited `reconcile` checks held units against pending allocations and sold units against non-void tickets.
- Checked-in and complimentary tickets used controlled database fixtures because A06 routes do not exist yet.
- Compose lifecycle, project `gh-a05-upgrade`:
  - A04 at `d1e0f92` was seeded over HTTP with a paid two-ticket order. Upgrading to the candidate on the same volumes applied migration 5 and preserved the order, tickets, order-key replay and 5,000-cent payment ledger.
  - A refund promoted a waitlisted user. A full restart preserved refunds, ledger, outbox, waitlist and inventory, and the refund replay matched byte for byte.
  - A promoted hold that expired while the API was stopped was expired by the restarted worker, which promoted the next waiter.
  - Event cancellation balanced the ledger at 5,000 gross and 5,000 refunded. The outbox contained one `event.cancelled`, two `order.refunded`, two `waitlist.promoted` and one `order.paid`.
  - API and database logs contained neither the mock card nor the bearer token.
  - Both A05 projects were removed with scoped `down -v`.

- Release candidate `cd166280dde6d197554771ff8db1c0dd1912e684` was cloned fresh from the private remote. With empty volumes and cached layers, exact `docker compose up` returned health on port 8080 in 3.840 s with body `{"status":"ok"}`. The full suite then passed 172 of 172 cases in 71.05 s against that project. Scoped `docker compose down -v` removed only that project's volumes. The next startup reported healthy with zero users and refunds and schema version 5, and was then removed. Gitleaks found no leaks in the staged diff, the clean tree or the Git history. A05 added no dependencies.

### Preliminary latency

The probe ran on the same local Colima arm64 environment as A04 and sent TCP requests to `api:8080`. The fixture was one organization with 5,000 ledger entries: 200 API-created paid orders and 4,800 payment rows seeded through SQL. It also had 200 refundable two-ticket orders, one sold-out type and 200 waitlist identities. Each route ran 20 serial requests, a 10-client warm-up and three timed 50-client waves. The table reports nearest-rank p95. After the run, inventory and finance reconciled: gross 1,080,000, refunded 270,000 and net 810,000.

| Route | Serial p95 | 50-client p95 | Requests | Errors |
| --- | ---: | ---: | ---: | ---: |
| Ledger first page (50) | 4.32 ms | 104.61 ms | 150 | 0 |
| Ledger cursor page (100) | 5.46 ms | 116.88 ms | 150 | 0 |
| Refund (one ticket, distinct orders) | 10.22 ms | 165.88 ms | 150 | 0 |
| Waitlist join | 4.13 ms | 108.60 ms | 150 | 0 |

Refunds in one organization serialize on the organization guard by design, which explains their higher concurrent latency. This was a local preliminary probe, not the official workload.

**Known limitations.**

- Outbox delivery belongs to A07.
- Check-in and complimentary import belong to A06. A05 covers them only with fixtures.
- Promotion uses the ticket-type price at promotion time and ignores ticket sales-window bounds, but not event start.
- After event start, waiters remain listed with no promotion.
- The ledger and other lists order by insertion time, as in earlier assignments.

## A06 — Attendees and check-in

On December 5 at 12:43 EST, local and private remote `main` matched at `37e5ff54462531763c0d13be443a0bb375fc80ce` with a clean checkout. A05 implementation commit `cd166280dde6d197554771ff8db1c0dd1912e684` and its verification commit were present. The inherited suite passed 172 of 172 cases on isolated PostgreSQL. Codex was the sole A06 writer. The native turn metadata records `gpt-6.2-sol` at high effort.

Migration 0006 adds `tickets.checked_in_at`, permits zero-value refund ledger entries and adds PostgreSQL cover storage. The six A06 routes use the existing organization and event guards. Check-in updates a valid ticket and appends one logical outbox row. Attendee import issues orderless, zero-price tickets against sold inventory. It processes expired holds and FIFO promotions before accepting stock demand. Export streams every status with formula-safe text. PNG/JPEG validation, storage and public visibility follow [D14](../DECISIONS.md#d14--attendees-cover-media-and-a05-alignment-a06). [D15](../DECISIONS.md#d15--a07-outbox-contract) defines the five A07 topics.

### Correctness and concurrency

- Fifty overlapping scanners returned one 200 and 49 `already_checked_in` responses. One transition and one code-free `ticket.checked_in` row were persisted.
- The tests observed both race orders for refunds and cancellation. Scan-first forced an ordinary refund to return `ticket_checked_in`. Refund-first voided the ticket and made the scan return `ticket_void`. Event cancellation voided the ticket and fully reconciled its original 500-cent purchase in both orders, retaining a successful prior check-in timestamp.
- Eight competing imports produced one atomic success and seven `sold_out` responses. The successful import issued eight tickets across two types. Import versus public order allowed only one acquisition. Import versus overdue-hold repair reserved the released unit for the first queued user and left the next user waiting.
- Import-first and cancel-first trials ended with zero active complimentary tickets and zero financial entries for complimentary tickets. Ten concurrent cover replacements left one complete image, with media type matching the persisted bytes.
- Functional tests exercised 1,000 accepted rows, 1,001 rejected rows, both exact file-byte limits and chunked oversize requests, Unicode, quoted multiline records, literal wildcard characters, all attendee states, cross-tenant denial, and a 112-ticket export.
- A05's ordinary zero-refund path now writes one ledger entry and preserves exact replay. On A05→A06 upgrade, existing positive entries and a historical zero-value refund's saved replay were preserved byte for byte where applicable. A06 promotes existing waiters after event start on order cancellation, expiry and refund. Both late public purchase and late waitlist join remain closed.
- The first attendee test run exposed an uncontrolled underscore in a synthetic buyer's randomized email. The search had correctly matched it literally. The fixture now excludes underscores from that unrelated email. The initial migration probe used a corrupt PNG fixture, which the API rejected. A CRC-valid fixture completed the probe.

### Runtime and security

The A05 upgrade used PostgreSQL 16.16 on the existing disposable volumes. SQL reported schema version 5 before upgrade and version 6 afterward. A05 order detail, both refund replay bodies and historical ledger matched. A full database and API restart preserved A06 import, check-in time, duplicate check-in rejection, CSV export and exact image bytes. The logical check-in event appeared once.

A clean clone of `9052585a6319eafa680cff8ee6e0e6ff3ef0bb14` used Docker 29.5.2 and Compose 5.8.1. From empty volumes, exact `docker compose up` returned HTTP 200 with `{"status":"ok"}` on port 8080 in 3.919 s. The smoke workflow exercised all six A06 endpoints on that service. Full clean-clone regression passed 193 of 193 tests, including 21 A06 cases, in 95.06 s. The project-scoped volume reset removed both volumes. Exact startup then reached health in 2.970 s with schema version 6 and zero users, tickets, covers or outbox rows.

`pip-audit` 2.10.1 reported no known vulnerabilities in both hash-locked Python requirements files. Gitleaks reported no findings in the staged patch, clean release tree and repository history. The scoped security review inspected authorization before decoding, parameterized SQL, guarded state and inventory, upload budgets and decoder isolation, CSV output escaping and allowlisted outbox payloads.

### Preliminary attendee latency

The probe ran through TCP in the local Linux arm64 Colima VM with four virtual CPUs and 5.8 GiB RAM. Ten CSV uploads issued 10,000 synthetic tickets to one published event. PostgreSQL confirmed 10,000 distinct codes, zero orders or held units, and 10,000 sold units. The probe ran 20 serial requests, a 10-client warm-up and three timed waves of 50 clients per scenario. Times are nearest-rank p95.

| Workload | Serial p95 | Concurrent p95 | Timed requests | Errors |
| --- | ---: | ---: | ---: | ---: |
| First page, 50 results | 3.15 ms | 96.62 ms | 150 | 0 |
| Cursor page, 100 results | 5.20 ms | 130.45 ms | 150 | 0 |
| Case-insensitive filter matching the final 200 tickets, 50 results | 7.68 ms | 149.34 ms | 150 | 0 |

The runs used local, warm-cache arm64 containers. Organizer benchmark data, native amd64 execution and base-image advisory coverage remain outside this run. Historical check-ins can lack a timestamp if they predate migration 0006. CSV export holds a database cursor while streaming and inherits the connection and transaction timeouts. Raw evidence and the active native session snapshot are kept privately.

## A07 — Teams and hierarchical authorization

At 13:11 EST on December 5, local and private remote `main` matched at `fd7c2081d4f315c58ea1c17bb22cbc522695d4fa` and the checkout was clean. The inherited suite passed 193 of 193 cases on an isolated Compose project (`gatehouse-a07`) before any change. Claude Code (`claude-opus-5-5`) was the sole writer.

Migration 0007 adds `teams`, `team_memberships` and `events.team_id`. `gatehouse/teams/access.py` provides one `TeamScope` that every private event, order, refund, ledger, attendee, CSV and cover route now uses. `gatehouse/teams/routes.py` implements the seven Addendum A endpoints. [D16](../DECISIONS.md#d16--teams-and-hierarchical-authorization-a07-addendum-a) records the design and interpretations. [D17](../DECISIONS.md#d17--a08-webhook-authorization-interface) records the webhook interface for A08.

### Correctness and concurrency

`tests/test_teams.py` has 22 cases, including parametrized trials. They run over TCP against PostgreSQL with a fixture containing two roots, a three-level branch, siblings, team-less staff, members, leads, a multi-team user, an outsider and a buyer. Coverage includes all seven endpoints, the visibility matrix on lists and details, 404 on all ten nested event routes for a hidden event, 403 for visible forbidden actions, reassignment rules, immediate effect of reparenting and reassignment, cursor reuse after a permission change, buyer access, lead refunds and the scoped ledger page and summary, and cross-tenant references.

Races A–I hold the real organization row lock until every competing HTTP request is blocked on it, then assert persisted state:

- A: reciprocal reparenting produced one 200 and one `team_cycle`, with exactly one root remaining.
- B: a subtree move and a deeper child creation, each valid alone, left at most five levels. One request returned `team_too_deep`.
- C: two lead removals of a user's last two teams, over two trials, returned one 204 and one 403. One membership remained.
- D: organization removal raced two team additions and left zero team memberships for the removed user.
- E: team deletion raced child creation and event assignment. The outcomes were `[204, 404]` or `[2xx, 409]` with no dangling references.
- F: event reassignment raced a covered staff edit. The edit committed only if it serialized first, otherwise it returned 404.
- G: lead removal raced a refund over two trials. A refund committed only before the removal, otherwise 403 with no refund row, and finance reconciled.
- H: event movement and team reparenting raced lead refunds and child-team creation. Outcomes matched lock order, a later retry was 404 and finance reconciled.
- I: ten buyers paid on a team event and 40 overlapping scans by a team member produced 20 check-ins and 20 `already_checked_in`, with 20 sold units and no holds.

The team suite passed 22 of 22 in three consecutive runs. In the working tree, the full suite passed 213 of 213 (193 inherited and 20 new) before the final reparenting race was added. A clean clone of `4e4bf1c9896efbdee6ad9a33a61ca67b4cb87718` passed 215 of 215 (193 inherited and 22 new) in 162.62 s. The only inherited test change adds `team_id: null` to an exact event-shape assertion, as Addendum A requires.

During development, one membership test assertion was wrong: it removed a membership that an earlier corrected step never created. The fixture was fixed. No application defect was observed in the new tests.

### Preliminary performance

The probe ran through TCP against `api:8080` in the local Colima arm64 VM. Each run used one organization with 230 teams (five roots, five levels), 2,001 published events (10% unassigned), 5,000 paid orders with 5,000 payment ledger rows over 500 events, and one lead-scoped event with 10,000 complimentary tickets. The restricted member covered 61 teams. Each route ran 20 serial requests, a 10-client warm-up and three 50-client waves. Times are nearest-rank p95.

| Route | Serial p95 | 50-client p95 | Timed requests | Errors |
| --- | ---: | ---: | ---: | ---: |
| Organization events, team member (restricted) | 5.48 ms | 107.26 ms | 150 | 0 |
| Organization events, owner | 3.84 ms | 154.78 ms | 150 | 0 |
| Organization orders, team member (restricted) | 10.57 ms | 119.48 ms | 150 | 0 |
| Ledger, lead-scoped | 10.11 ms | 146.72 ms | 150 | 0 |
| Attendees, lead | 4.35 ms | 107.09 ms | 150 | 0 |

The first probe ran immediately after the bulk SQL seed, before PostgreSQL had analyzed the new rows. The restricted order list measured 34.01 ms serial and 1,386.64 ms at 50 clients. The same query later executed in 0.29 ms (`EXPLAIN ANALYZE`, nested loop over `orders_org_page` with memoized event lookups) and about 4 ms over HTTP. The table above was rerun after explicit `ANALYZE`. Scope resolution is one recursive query per request, and every list filters in SQL before `LIMIT`. These are local preliminary results, not official benchmark compliance.

### Runtime, migration and security

A clean clone checked out at A06 `fd7c208` started with Compose and ran its own 193-test suite to populate PostgreSQL. The snapshot had 537 users, 254 organizations, 373 memberships, 132 events, 143 orders, 1,341 tickets, 74 ledger rows totaling 66,230 cents, 36 refunds, 32 waitlist entries, 2 covers, 148 idempotency records and 126 outbox rows. The same clone then checked out `4e4bf1c` and ran `docker compose up -d --build` on the existing volumes. The schema advanced from version 6 to version 7. Every count was unchanged, and content fingerprints for users, memberships, orders, tickets, ledger rows, refunds, waitlists, cover bytes, idempotency records and outbox rows were identical. All 132 existing events had a null `team_id`.

A fresh clone of `4e4bf1c` built images in advance and ran exact `docker compose up`. On empty volumes it returned HTTP 200 with `{"status":"ok"}` on port 8080 in 3.128 s. An HTTP smoke exercised all seven team endpoints, including a lead-created child, lead membership management, `team_not_empty` and `team_cycle`. A full restart of the API and database preserved teams, memberships, roles and event team assignments. The project-scoped `down -v` removed only that project's two volumes. Exact startup then reached health in 3.319 s with schema version 7 and zero users, teams, memberships or events. All isolated projects (`gatehouse-a07`, `gh-a07-upg`, `gh-a07-fresh`) were removed with their volumes.

Gitleaks found nothing in the staged A07 patch. A07 added no dependencies, and `pip-audit` was unavailable locally, so the dependency audit was not rerun. The security review covered SQL parameterization, including the constant ledger filter fragment, 16 KiB team body limits and authorization before body decoding. It also covered allowlisted user fields in team member listings, tenant-scoped team, parent and assignment lookups backed by composite foreign keys, and authorization checks repeated under the organization lock for every privilege-sensitive write.

**Known limitations and deferrals.**

- Team-scoped webhooks are not implemented. Lead webhook creation, listing and deletion, and event-time recipient eligibility, belong to A08 under [D17](../DECISIONS.md#d17--a08-webhook-authorization-interface). Addendum A compliance stays incomplete until A08 is accepted.
- Ledger and list visibility use each event's current team. Historical rows are not moved.
- Every team and membership write takes the organization row lock, so these writes serialize with other authorization-dependent writes in the same organization, as A05 refunds and A06 check-ins already do.
- Team names are not unique within a parent. The addendum defines no uniqueness rule.

## A08 — Webhook engine and team scoping

At 13:43 EST on December 5, local and private remote `main` matched at `36ecc805b1e63fa0a3d1aadfe554a422fb6f6c7c` and the checkout was clean. Claude Code (`claude-opus-5-5`) was the sole writer. With migration 0008 and the producer changes applied, the 215 inherited tests passed before any A08 test was added.

Migration 0008 adds subscriptions, logical deliveries with `UNIQUE (outbox_id, subscription_id)`, attempts, the shared `gatehouse_team_leads` function, the per-organization eligibility fence and the deferred capture trigger on `outbox`. `gatehouse/webhooks/` contains the routes, strict destination validation, pinned httpcore delivery, encrypted secrets and the lease-based worker. Producers add explicit API objects in `outbox.resources`, and the D15 `payload` fields are unchanged. [D18](../DECISIONS.md#d18--webhook-engine-and-team-scoped-recipients-a08) records the design, the linearization point and the delivery guarantee.

### Correctness and concurrency

`tests/test_webhooks.py` has 98 cases, including parametrized URL and address tables. The database cases run the API over TCP against PostgreSQL. Receivers are loopback servers that record raw request bytes, and a local CA serves HTTPS. A fake resolver supplies DNS answers, and a socket-level guard refuses any non-loopback connection, so no test contacts an external host or metadata service.

- **Contracts:** All four endpoints were exercised. The secret appeared only on creation and was stored only as ciphertext. Tests covered event validation, malformed JSON, 413 and 415 responses, pagination at limits 2 and 1000, and cursor rejection for another caller, another resource and tampering. Precedence was 401 → 404 → 403 → 404 → 400, and cross-tenant and deleted IDs returned 404. No 422 or 500 appeared.
- **Team scope:** Owners listed every webhook and leads only their own. Other creators' webhooks and their histories returned 404, and members and team-less staff got 403. A former lead got 403 until reinstated. Promotion and demotion kept each webhook's creation-time scope.
- **Eligibility matrix:** Over six events (none, T, M, J, S, V), the owner received all six. The M lead received M and J, and the S lead received S. Membership removal stopped capture, and reinstatement resumed it without replaying missed events. Reparenting J under S moved J to the S lead. Reassigning M to V removed it from the M lead. After organization removal the webhook stayed in place but captured nothing until the lead was re-added. A new webhook captured no earlier event.
- **Payloads:** All seven producers ran: ordinary and zero-price `order.paid`, ordinary and zero-value refunds, priced and free promotions, check-in, event cancellation and cancellation refunds. Every receipt matched an outbox row one to one. It verified with HMAC over the captured raw bytes and carried the expected resource object, and no ticket code, contact field or secret appeared in any receipt.
- **Delivery:** With a 0.25 s base, a 500 response produced exactly five attempts. Each gap from completion to the next start fell within the expected backoff to +0.6 s, and no sixth attempt arrived. Event ID and body bytes were identical across retries. A 503 followed by a 200 stopped after two attempts. A 302 recorded status 302 and the redirect target received nothing. A stalled receiver failed with a null status after 4.9–5.6 s. A refused connection recorded `connection_error`. An 8 KB response header succeeded without the body being read.
- **SSRF:** Tables covered 41 rejected URL forms and 30 forbidden addresses. Registration rejected private, metadata, mixed, mapped and link-local answers and accepted public, allowlisted and unresolvable names. At delivery, a name that rebound from public to loopback recorded `forbidden_destination` with no connection. A public answer connected to exactly `93.184.216.34:443`, intercepted by the test. With the system resolver pointed at a decoy on 127.0.0.2, the request still reached the validated 127.0.0.1 address with the original `Host`. Proxy variables were ignored. HTTPS failed with the default trust store and succeeded with the local CA. A pinned connection under another hostname failed hostname verification, and SNI matched the URL host.
- **Races:** Each race used a lock barrier and a `pg_stat_activity` lock-wait check rather than sleeps. Twelve concurrent payments, twelve scans and ten same-key refunds each yielded one logical event and one delivery per subscriber. A subscription created while a payment waited for the event lock was captured. One created while a payment was in its commit waited on the fence and was not. Deletion before capture prevented the delivery, and deletion after capture cancelled it. A lead removal waited on a payment in its commit and was captured; a removal committed first was not. Reassignment queued on the event lock before a payment won, and one queued after lost. The same ordering held for expiry-driven waitlist promotion against lead removal and reparenting. A 40-buyer storm with concurrent membership churn, reparenting and webhook creation and deletion had no 5xx and no deadlocks. The organization-wide webhook received all 40 events, with no orphans, and inventory and finance reconciled. Declined payments, failed refunds and rolled-back transactions produced no deliveries.
- **Recovery:** A delivery queued while the worker was paused was sent once after restart. A delivery scheduled for retry resumed as attempt 2. An attempt interrupted by shutdown was recorded as `interrupted` and retried after its lease expired, which the test shortened. A deleted webhook's scheduled retries stopped. A delivery whose secret could not be decrypted was marked failed without blocking the rest of the queue.

A clean clone of `6e1511b` passed 313 of 313 (215 inherited and 98 new) in 235.72 s with the API container running, and the A08 file then passed 98 of 98 twice more. The only inherited test change is a letter prefix on generated test emails (see defects).

### Asynchronous latency and preliminary workload

Pay latency was measured over 20 sequential payments per scenario with three subscriptions on each order. Times are clean-clone medians and maximums.

| Receiver | Median | Max |
| --- | ---: | ---: |
| No subscriptions | 49.9 ms | 61.6 ms |
| Fast 204 receiver | 49.7 ms | 56.3 ms |
| Receiver that never responds | 51.3 ms | 61.2 ms |

Receiver speed does not change business latency, because capture is one insert at commit and HTTP runs later in the worker. The preliminary workload had 50 concurrent clients, each creating, paying and checking in one order across five team events with an owner and a lead webhook. It ran 150 requests in 0.42 s, all 200 or 201. The run captured 120 deliveries, 20 of them for the lead's led events, and all 120 were received with distinct signatures. This is a local fixture, not official workload compliance.

### Runtime, migration and security

A clean clone at `36ecc80` started with Compose (project `gh-a08-upg`) and ran its own 215 tests to populate PostgreSQL. The snapshot had 704 users, 279 organizations, 499 memberships, 99 teams, 101 team memberships, 217 events, 166 orders, 1,381 tickets, 101 ledger rows totaling 109,130 cents, 40 refunds, 32 waitlist entries, 3 covers, 175 idempotency records and 175 outbox rows. The same volumes then started `f9ded8b`. The schema moved from 7 to 8, and every count and content fingerprint was identical, including outbox payloads. There were no subscriptions or deliveries, and every historical outbox row had empty `resources`. An organization-wide webhook added directly to the organization with 30 historical events got zero deliveries. An HTTP smoke with the default empty allowlist rejected loopback, metadata, IPv6 loopback, `localhost`, credential-bearing and `ftp` URLs with 400, and accepted an unresolvable `.invalid` host. A free order then returned 201 in 8.4 ms. Its delivery recorded `dns_error` attempts that continued through a full API and database restart and stopped at exactly five.

A fresh clone of `6e1511b` ran exact `docker compose up` and reached HTTP 200 on port 8080 in 3.3 s. That startup built images from a warm local layer cache, so it is not a fully uncached build. Separately, `docker compose build --no-cache` for the API, credential and database images took 24 s, with base images already pulled and wheels downloaded again. An end-to-end uncached `up` was not timed. Only the API publishes a port, `127.0.0.1:8080`. After an API and database restart, a webhook and its attempt history were still present. A project-scoped `down -v` removed only that project's volumes, including the test database. Exact `up` then reached health in 3.2 s from prebuilt images, with schema 8, no rows and the default `WEBHOOK_RETRY_BASE_SECONDS=2`, empty `WEBHOOK_ALLOWED_HOSTS` and `ORDER_HOLD_SECONDS=600`. All isolated projects were removed with their volumes.

The A08 runtime gains `httpcore` 1.0.9 and `certifi`, both already pinned with hashes for the test image and now moved to the runtime lock. Gitleaks found no leaks in the staged A08 changes. Its findings in the working directory are all in the git-ignored private `.hh-local/` records, which are never committed. `pip-audit` was unavailable locally, so the dependency audit was not rerun. The security review covered parameterized SQL, including the constant webhook visibility fragment. It also checked 16 KiB body limits, authorization before body decoding and DNS, authority rechecks under the organization guard, and secrets that are never logged or listed. Logs carry only exception class names, never URLs.

### Defects found and corrected

- The verified TLS context was rebuilt for every HTTPS attempt, which loaded the CA bundle on the event loop. It is now built once.
- A delivery whose secret could not be decrypted would have rolled back every claim pass and stalled the queue. It is now marked failed on its own, and a test covers it.
- Once the API container ran the A08 worker, it shared the application database with the test suite and claimed the tests' deliveries. A clean-clone run failed 7 tests this way. The `tests` service now uses its own disposable `test-db` (test profile, no published port), and the rerun passed 313 of 313.
- An inherited fixture generated emails from `new_id().lower()`, which starts with `-` about once in 64. CSV export then correctly escapes the value and the export test failed. The fixture now adds a letter prefix, and the assertion is unchanged.

**Known limitations.**

- External receipt is at least once. A crash after sending but before recording can repeat a receipt with the same `id` and body, so receivers should deduplicate on `id`. Logical deliveries are exactly once.
- An interrupted attempt is detected only when its 30-second lease expires. A request already sent when its webhook is deleted cannot be recalled.
- Each API process runs one worker with 16 concurrent attempts and no per-destination rate limiting. A slow destination occupies a slot for up to five seconds per attempt.
- DNS uses the system resolver. A stalled lookup is abandoned after two seconds, but its thread finishes only when the OS resolver returns. Since A09 those threads come from a dedicated bounded pool of 16. Names that do not exist are accepted at registration and fail at delivery.
- Secrets are encrypted under a key derived from the mounted application key. Replacing that key makes existing secrets unusable, and their deliveries are marked failed.
- Eligibility writers (team membership, reparenting, organization removal and webhook writes) wait for in-flight event commits in the same organization, and those commits wait for them. Both are short.
- History lists attempts only, so a queued delivery with no attempt yet does not appear. History is kept indefinitely, with no retention policy.

## A09 — Security hardening (partial)

A09 was a security review assignment, and its session was interrupted by a usage limit before it documented or committed anything. During A10.1 the founder authorized committing its working-tree changes. This entry records only what the private A09 evidence and the A10 runs show. It does not claim that the full A09 assignment passed.

**Changes.**

- Authorization pre-checks that run before a request body is read now use a read-only REPEATABLE READ snapshot (`read_snapshot`), so multi-query visibility checks see one committed view. This applies to events, orders, refunds, waitlists, check-in, imports, covers, membership, team and webhook writes.
- CSV export authorizes and streams inside one snapshot opened in the ASGI response, so the connection is released when the client disconnects. Each API process allows two concurrent exports and returns `503 service_unavailable` when both are busy.
- Webhook DNS runs in its own 16-thread pool. When every slot is held by a lookup that has not returned, registration fails fast instead of queuing.
- A name that does not exist is still accepted at registration, but a resolver failure now returns `503 service_unavailable`.
- Deprecated IPv6 site-local addresses (`fec0::/10`) are now forbidden.
- Deleting a webhook marks its in-flight attempts `failed` with error `interrupted`. A result committed before the deletion is kept, and later results are ignored.
- The worker's finish step locks the delivery before its attempt, the same order recovery uses.

**Evidence.**

- Gitleaks found no leaks in the 19-commit history or the tracked files at the start of A09.
- `pip-audit` 2.10.1 found no known vulnerabilities in the locked Python dependencies.
- A targeted A09 run passed 37 of 37 selected tests.
- The A09 full-suite candidate log ends partway through the run.
- The exact patch, byte-identical to the private A09 candidate patch, passed the full suite twice in A10 (320 of 320 each time) and the A10 benchmark and Docker checks. The new tests cover the export authorization snapshot, order actions during concurrent membership removal, DNS slot retention after a timeout, the registration 503 and terminal attempts after deletion.

**Outstanding.**

- A Trivy scan of the two pinned base images reported OS-package advisories: PostgreSQL had 1 critical and 39 high, and Python had 2 critical and 84 high. They were not triaged, and no base image was changed.
- The two-export limit has no dedicated test.
- The A09 upgrade lifecycle probe ran, but its log does not record a pass or fail result.
- No A09 security report or checkpoint was written.

## A10 — Full-scale performance and correctness

Claude Code (`claude-opus-5-5`, effort as configured in the session) was the sole writer. The run started at `6451860`, which matched `origin/main`. The working tree held uncommitted A09 changes to 14 application files and 3 test files, left by an interrupted session. They were preserved, not edited, and every measurement below ran against that working tree. In A10.1 they were committed unchanged as the A09 commit, so the results describe the A09 application code. A10 added only `tests/benchmark.py` and documentation.

### Regression and concurrency

| Run | Result |
| --- | --- |
| Baseline, full suite | 320 collected, 320 passed, 0 failed, 0 skipped, 241.72 s (pytest) |
| Final, full suite | 320 collected, 320 passed, 0 failed, 0 skipped, 241.72 s (pytest, 249 s wall including build); the identical figure was checked against a separate fresh run log |
| Concurrency subset repeated | 81 selected (concurrent, race, overlap, storm, replay, expiry, promotion, cancellation and the lettered race scenarios), 81 passed in 106.77 s |

These tests use real TCP requests, PostgreSQL lock barriers and persisted-state assertions. They cover overselling, concurrent creation, idempotent replay, payment, check-in, same-key refunds, expiry against cancellation, FIFO waitlist promotion, complimentary imports, event cancellation and ledger reconciliation.

### Full-scale benchmark

The benchmark follows [D19](../DECISIONS.md#d19--full-scale-benchmark-method-a10). The host was an Apple M3 Pro. Docker ran in the Colima `hh001` Linux aarch64 VM with 4 vCPUs and 5.8 GiB of memory, using Docker 29.5.2 and Compose 5.8.1. A single uvicorn process ran against PostgreSQL 16.16 in the isolated project `gatehouse-bench`. The client ran inside the same VM. The fixture was built entirely through the API in about 25 s:

| Rows | Count |
| --- | --- |
| Organizations, users | 1, 251 (1 owner, 250 buyers) |
| Events | 100: 90 published, 5 cancelled after sales, 5 draft (200 ticket types) |
| Orders | 5,200: 4,590 paid, 47 partially refunded, 363 refunded, 105 cancelled, 95 pending |
| Tickets | 11,715: 10,715 valid, 500 checked in, 500 void; 5,000 complimentary |
| Ledger entries | 5,410: 5,000 payments and 410 refunds (150 direct, 260 from event cancellation) |

Each route had 250 warm-up requests and 2,000 timed requests from 50 concurrent closed-loop clients, using default pagination. Run 2 used a fresh volume and is the reported run. Run 1 produced the same fixture, and its p95 values were within 61 ms of run 2 (order creation 338.97 ms, all others within 33 ms). Its report step failed on JSON serialization after all routes had been measured.

| Route | p50 | p95 | p99 | Throughput | Timed | Unexpected |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Public event list | 40.25 ms | 164.67 ms | 256.71 ms | 861.8 req/s | 2,000 | 0 |
| Public event detail | 38.03 ms | 142.14 ms | 206.07 ms | 961.4 req/s | 2,000 | 0 |
| Order detail | 33.59 ms | 116.78 ms | 180.02 ms | 1,095.5 req/s | 2,000 | 0 |
| Organization order list | 91.95 ms | 354.59 ms | 518.27 ms | 388.7 req/s | 2,000 | 0 |
| Attendee list | 89.26 ms | 321.16 ms | 444.22 ms | 417.0 req/s | 2,000 | 0 |
| Ledger | 81.20 ms | 309.68 ms | 482.75 ms | 439.1 req/s | 2,000 | 0 |
| Order creation | 68.36 ms | 277.63 ms | 420.86 ms | 504.9 req/s | 2,000 | 0 |

Every p95 is below 500 ms. After the workload, which included 2,250 extra pending holds from the creation route and its warm-up, PostgreSQL showed zero violations in each check:

- Ticket-type `held` and `sold` matched the pending items and non-void tickets, with nothing negative and no oversell.
- Each payment entry equaled its order total, and no unpaid order had a payment.
- Each refund amount equaled the sum of its refunded tickets and its ledger entry.
- No order was refunded beyond its total.
- Every refunded ticket was void, and every order status matched its ticket states.
- Cancelled events had no live tickets or orders.
- No ticket code was duplicated.

The ledger API summary matched SQL: gross 21,435,000, refunded 1,555,500 and net 19,879,500 cents. Autovacuum had analyzed `orders`, `tickets`, `ledger_entries` and `events` before the measurements.

No route needed optimization: none missed the requirement, and no functional defect was found. The p95-to-p50 ratio of about 4 is consistent with one Python event loop sharing four vCPUs with PostgreSQL and the load generator.

### Docker

The isolated project `gatehouse-a10dock` ran against the same working tree. The default `gatehouse` project and older assignment volumes were left untouched.

- `build --no-cache` took 26 s, with base images cached locally.
- With prebuilt images, `up` returned HTTP 200 `{"status":"ok"}` on `127.0.0.1:8080` in 3.18 s.
- After `restart`, health returned within 0.63 s of the command finishing. The registered user's session and organization persisted.
- After `down` and `up` without `-v`, health took 3.00 s and login succeeded.
- `down -v` removed only that project's two volumes. The next `up` was ready in 3.03 s, and the old login returned 401.

The project was then removed with its volumes, as were `gatehouse-bench` and `gatehouse-a10`.

### Defects and limitations

The only defect found was in the new benchmark: its first report could not serialize PostgreSQL `Decimal` sums. Values are now converted to integers, and the script exits nonzero on any unexpected status or invariant violation. No application defect was found.

Known limitations:

- These are local results from a single arm64 VM in which the client competes with the server for CPU. Native amd64, organizer hardware and fully cold registry downloads were not measured.
- Startup timing used either prebuilt images or a separate uncached rebuild, not one combined cold run.
- The numbers describe the application code committed as A09, not `6451860` alone.

## A11 — Final functional compliance

Claude Code (`claude-opus-5-5`) was the sole writer. The run started at `097c6f3`, which matched `origin/main` with a clean tree. Application code is unchanged. A11 adds one test and documentation.

**Sources.** The complete original Build spec is not stored locally as one document. Requirements came from the A01–A08 briefs, which reproduce the operative spec sections, and from Addendum A as reproduced in the A07 brief. Those briefs are in the private record. All 50 functional routes and health map one-to-one to the briefs. Each Addendum A clause maps to a passing test, as shown in the [A11 matrix](REQUIREMENTS.md#a11--final-functional-compliance). No functional defect was found, so no application code was corrected.

**CSV export limit.** The two-export limit is an internal A09 decision, not a published rule. The new test holds two exports open. While they are held, an unauthenticated request gets 401, an outsider gets 404 and a third authorized request gets `503 service_unavailable`. Both held exports then finish with 200 and the CSV header, and two new exports succeed.

**Upgrade lifecycle.** A clean clone at `6451860` (A08, schema 8) was seeded through the HTTP API in the isolated project `gatehouse-a11-upgrade`. The seed created two users, a team, a published event, a paid order with its ledger entry and a webhook. The API was then rebuilt at `097c6f3` on the same volumes. Session, ledger, webhook list, order and CSV responses were byte-identical, and the saved idempotent order creation replayed its original 201 body exactly. The comparison passed again after restarting the API and database. Neither A09 nor A11 adds a migration. The project and its volumes were removed.

**Base-image advisories.** The 126 critical and high findings from the A09 Trivy scans were triaged as follows.

- `postgres:16.16-alpine3.23`: 14 Alpine package findings (OpenSSL, libxml2 and BusyBox) and 26 Go standard-library findings in `gosu`. All have upstream fixes. The database is reachable only on the Compose network, Gatehouse does not use XML functions, and `gosu` only drops privileges at startup. The pinned digest is still the current digest for this tag on Docker Hub, and 16.16 is the newest PostgreSQL 16 release. A newer Alpine 3.24 variant (`16.16-alpine3.24`) exists. It was not checked for the fixed packages.
- `python:3.12.16-slim-bookworm`: 86 Debian 12 findings. Eighty have no Debian fix or are deferred or marked will-not-fix. They include Kerberos, SQLite, util-linux, ncurses and the zlib minizip CVE. The 6 with fixes are PAM, zstd and zlib. The application does not use PAM, SQLite or minizip, and `psycopg-binary` bundles its own libpq. The pinned digest is still current for both `3.12.16-slim-bookworm` and `3.12-slim-bookworm`.
- Decision: keep both pins. A newer distribution base (Alpine 3.24 or Debian 13) is a platform change and would need a full Docker, upgrade and benchmark rerun. That is left for a separately authorized change.

**Regression and Docker.** The full Compose suite passed 321 of 321 tests (320 from A10.1 plus 1 new), with 0 failures and 0 skips, in 238.27 s. All three CSV export tests also passed in a separate targeted run. In the isolated project `gatehouse-a11dock`, a prebuilt `up` returned `{"status":"ok"}` on `127.0.0.1:8080` in 3.39 s. The project was then removed with its volumes.

**Performance.** No application code changed, so the A10 benchmark still applies and was not rerun.

**Limitations.** Each per-assignment brief was taken as authoritative for its domain, without comparison against the full original document. Base-image findings remain as triaged above. The A09 security report was not written in A11. CSV exports return 503 when two exports are already streaming in the same API process.

## A12.1 — Final corrections

Claude Code (`claude-opus-5-5`) was the sole writer. The run started at `ef28f43`, which matched `origin/main` with a clean tree. It corrects the four A12 acceptance findings, following [D20](../DECISIONS.md#d20--bounded-waiting-instead-of-fail-fast-admission-a121). The A12 probe scripts are kept in the private record.

### Changes

- **C01, password admission.** Requests now wait for a slot instead of failing at once. Up to 256 may queue, for at most 10 s. Hashing parameters, the 2 hashing threads, the admission limit of 32 and the login rate-limit contract are unchanged.
- **C02, CSV export.** Authorization is checked first, so a caller without access never waits. An authorized export then waits for one of the two streaming slots without holding a database connection. Up to 32 may queue, for at most 10 s. Once it has a slot, the export checks authorization again inside the snapshot it streams from. `test_csv_export_uses_the_authorization_snapshot` now pauses on that second check, so it still proves that authorization and rows come from one snapshot.
- **C03, connection pool.** `max_waiting` was raised from 64 to 128. Pool size 12 and the 2 s timeout are unchanged. At 100 clients the old `503`s arrived within 0.34 s, far inside the 2 s timeout. The cause was queue overflow (up to 88 waiting requests), not slow queries.
- **C04, documentation.** `README.md` now has a Known limitations section.

### Probe at 50 and 100 clients

The probe ran from the host against an isolated Compose project, `gatehouse-a121`. It derives from the A12 probe. Pool A is the corrected C01 and C02 code with `max_waiting` still at 64. Pool B adds `max_waiting` 128. Wall times are for the whole burst.

| Workload | A12 (`ef28f43`) | Pool A | Pool B, run 1 | Pool B, run 2 |
| --- | --- | --- | --- | --- |
| 50 concurrent registrations | 32 × 201, 18 × 503 | 50 × 201, 1.73 s | 50 × 201, 2.73 s | 50 × 201, 1.78 s |
| 50 concurrent valid logins | 32 × 200, 18 × 503 | 50 × 200, 2.38 s | 50 × 200, 3.10 s | 50 × 200, 1.91 s |
| 20 concurrent duplicate registrations | — | 20 × 409 `email_taken` | same | same |
| 15 concurrent failed logins on one email | — | 10 × 401, 5 × 429, then a correct password gets 429 | same | same |
| 50 orders, 10 tickets | — | 10 × 201, 40 × 409 `sold_out` | same | same |
| 100 orders, 10 tickets | 23 × 503 | 10 × 201, 66 × 409, 24 × 503 | 10 × 201, 90 × 409 | 10 × 201, 90 × 409 (p95 158 ms) |
| 10 concurrent CSV exports | 3rd gets 503 | 10 × 200 | 10 × 200 | 10 × 200 |
| 300 public list reads at 100 clients | 124 of 300 × 503 | 189 × 200, 111 × 503 | 300 × 200 | 300 × 200 (p95 191 ms) |
| 300 public detail reads at 100 clients | — | 112 × 200, 188 × 503 | 300 × 200 | 300 × 200 (p95 84 ms) |

In every run, remaining inventory was 0, exactly 10 distinct orders were created and nothing was oversold. Paying 5 orders produced a ledger summary of 5,000 gross cents. Every CSV export returned the header and 5 ticket rows. Pool B run 1 was slower across the board, including at 50 clients, where `max_waiting` has no effect. The host load average was about 10 during that run. Run 2 returned to Pool A's 50-client latencies, for example 82 ms p50 for orders against 92 ms.

### Regression

The full Compose suite passed 324 of 324 tests (321 before, plus 3 new; the Z04 test was rewritten in place), with 0 failures and 0 skips, in 261.62 s. A targeted run of the identity and attendee tests for concurrency, admission, CSV export, registration and login passed 20 of 20. In that run, the 50-registration and 50-login test took 2.67 s.

New or changed tests:

- `test_fifty_concurrent_registrations_and_logins_queue_instead_of_rejecting`: checks 50 users and 50 sessions in PostgreSQL, then 50 more sessions after the logins, with no failure rows.
- `test_concurrent_conflicts_and_failed_logins_keep_contract_and_release_capacity`
- `test_password_admission_is_bounded_and_released`: covers an immediate rejection when the queue is full, a rejection after the wait limit and admission as soon as a slot frees. It also checks that the slot is released after a hashing failure.
- `test_csv_export_queue_follows_authorization_and_releases_slots`: the rewritten Z04 test. It checks that 401 and 404 come back before any queueing and that 3 queued exports complete. It also checks release after a timeout and after a failure during streaming.

### Official benchmark

The method follows [D19](../DECISIONS.md#d19--full-scale-benchmark-method-a10), run in the isolated project `gatehouse-bench` on the same Colima VM. Both runs built the same fixture: 1 organization, 251 users, 100 events (90 published, 5 cancelled, 5 draft), 200 ticket types, 5,200 orders, 11,715 tickets (5,000 complimentary) and 5,410 ledger entries (5,000 payments and 410 refunds). Each route had 2,000 timed requests from 50 clients. Run 2 is reported. Run 1 ran under the higher host load noted above.

| Route | p50 | p95 | p99 | Throughput | Unexpected | Run 1 p95 | A10 p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Public event list | 44.50 ms | 198.59 ms | 296.92 ms | 736.3 req/s | 0 | 227.28 ms | 164.67 ms |
| Public event detail | 39.60 ms | 151.70 ms | 225.41 ms | 932.8 req/s | 0 | 349.02 ms | 142.14 ms |
| Order detail | 35.14 ms | 140.48 ms | 221.62 ms | 1,006.0 req/s | 0 | 167.76 ms | 116.78 ms |
| Organization order list | 93.10 ms | 375.09 ms | 578.92 ms | 380.3 req/s | 0 | 405.97 ms | 354.59 ms |
| Attendee list | 78.85 ms | 325.87 ms | 531.97 ms | 414.2 req/s | 0 | 374.57 ms | 321.16 ms |
| Ledger | 86.42 ms | 350.21 ms | 542.13 ms | 406.1 req/s | 0 | 367.28 ms | 309.68 ms |
| Order creation | 58.92 ms | 249.07 ms | 378.31 ms | 578.4 req/s | 0 | 287.36 ms | 277.63 ms |

In both runs every p95 is below 500 ms. Across both runs, 28,000 timed requests produced 0 unexpected responses. After each run, every invariant check returned 0: inventory counters, payments, refunds against the ledger, over-refunds, refunded tickets not void, order and ticket status, live rows for cancelled events and duplicate ticket codes. The ledger API summary matched SQL: gross 21,435,000 cents in both runs, refunded 1,529,500 cents in run 2 and 1,536,000 in run 1. The seed randomizes refunds. At 50 clients none of the changed limits is reached by the benchmark routes, so the A10 differences reflect host load rather than the code change. This explanation was not isolated with a controlled A/B run.

### Docker

A fresh `git clone` of `105750d` was started in the isolated project `gatehouse-a121clone` with `up -d --build --wait`, using cached base layers. It reached health in 6.18 s, including the build. `GET /api/health` returned HTTP 200 `{"status":"ok"}`, both services reported healthy and a registration returned 201. `down -v` then removed the project and its volumes. The probe, test and benchmark projects were removed the same way. The default `gatehouse` project and older assignment resources were not touched.

### Limitations

- The probe ran from the macOS host through Colima port forwarding, so its latencies include that forwarding.
- Results come from one arm64 VM shared with other host activity.
- Under real overload, `503 service_unavailable` remains the bounded answer. That code is outside the spec's published error list.

## A13 — Addendum B

Local and live private `main` started at `ee5a788`. Its parent `105750d` was the A12.1 implementation candidate. The only change between them was the Docker verification note. The preserved A12.1 log recorded 324 passing tests. Codex (`gpt-6.2-sol`, high effort) was the sole writer on the local `a13-addendum-b` branch.

Migrations 0009–0012 add immutable pricing, promo redemption reservations, reserved-seat inventory and transfer counts. Purchases and waitlist promotions share the pricing calculator and existing inventory transaction. Transfers use the event lock and defer outbox recipient capture through the existing webhook trigger. [D21–D23](../DECISIONS.md#d21--addendum-b-pricing-and-refund-history) record the interpretations for prior refunds, zero-total seated waitlists and visibility of rotated codes.

The upgrade used a clean `ee5a788` build and synthetic HTTP records on isolated PostgreSQL volumes. On the candidate and after a database and API restart, a paid order creation replay, free order creation replay and refund replay were byte-identical to their pre-upgrade responses. Order and ticket values backfilled from their originals. Ledger entries and relationships persisted and the updated summary reconciled.

The clean clone at `181d01e` ran exact `docker compose up` using Docker 29.5.2 and Compose 5.8.1 in the arm64 Colima VM. With cached base layers, health on port 8080 returned HTTP 200 in 13.724 seconds. The smoke verified all six added endpoints and persistence of a transferred ticket, sold seat, promo redemption and ledger totals after restarting both services. Runtime inspection counted 56 functional routes plus health. This candidate was verified in the arm64 VM.

The full clean-clone regression passed **342 of 342** PostgreSQL-backed cases in 263.10 seconds. All 18 Addendum B cases passed. Exact-shape assertions for inherited endpoints were updated for Addendum B fields, ticket visibility and the CSV header. The final suite retained all 324 inherited cases.

- Under concurrent promo requests, 4 of 50 different buyers reserved the four available redemptions. In the separate 20-request same-user test, exactly one request reserved the code.
- Under 50 overlapping two-seat requests, exactly one order acquired both seats. The other 49 returned `seat_unavailable` without holding either seat. Expiry returned both seats.
- PostgreSQL lock barriers verified both winners in transfer versus check-in and transfer versus refund, and exactly one winner in two concurrent transfers. A signed transfer webhook reached only the eligible subscription.
- The combined order used a reserved seat, promo, fee and half-up tax rounding. It went through payment, transfer, refund, FIFO seat promotion, payment of the promoted order and event cancellation. The ledger reconciled to 1,562 cents gross, 1,548 refunded and 14 retained fees.

The final benchmark ran the published 50-client workload on `181d01e` after the regression suite finished. The fixture contained 100 events, 11,715 tickets and 5,410 ledger entries. Each route had 250 warm-ups and 2,000 timed requests. All 14,000 timed requests returned the expected status, all persisted invariant checks returned zero violations and the ledger API matched SQL reconciliation.

| Route | p95 (ms) | Unexpected |
| --- | ---: | ---: |
| Public event list | 71.78 | 0 |
| Public event detail | 328.34 | 0 |
| Order detail | 191.35 | 0 |
| Organization order list | 361.91 | 0 |
| Attendee list | 336.10 | 0 |
| Ledger | 333.82 | 0 |
| Order creation | 381.18 | 0 |

## A16 — Final release verification

Codex (`gpt-6.2-sol`, extra-high reasoning effort in session metadata) took over from `8881ea5`, which changed only documentation after the tested A13 application snapshot `181d01e`. The A13 logs were verified against their evidence hashes and the source revision was retained locally. The final application commit is `b697a82cf961d0c938c111218bc62557e4271f45`.

**Scope.** All 43 original endpoints, seven Addendum A endpoints and six Addendum B endpoints matched the registered API methods and paths. The reconciliation used the three organizer documents. The regression suite and independent tests exercised the implementation, including changes to existing routes and response fields.

**H1.** Independent case P01 reproduced `409 sold_out` on `181d01e` for an order with an unknown promo code. The correction checks promo validity before 409 conflicts under the existing event lock. Redemption conflicts and inventory acquisition retain their transaction boundary. P01 and a focused regression passed on the corrected candidate. The regression also covers closed sales and an idempotency-key conflict with invalid input. The full Compose suite passed 343 of 343 tests in 262.81 seconds, with zero failures or skips.

**Independent test corrections.** The first quick and complete runs passed 29 of 32 and 72 of 75 cases. B01-08 and B01-09 failed in fixture setup because `TEN` was shorter than the four-character promo minimum. B03-15 received a valid CSV response but looked up the media-type header in a case-sensitive dictionary. The fixtures now use a valid promo string and retain Python's case-insensitive HTTP header lookup. The original money, status and CSV checks are intact. With those corrections, quick mode passed **32 of 32** in 8.7 seconds and complete mode passed **75 of 75** in 34.7 seconds, with zero failures, interpretation mismatches or skips. The complete run used a local receiver and verified the signed transfer body and absence of ticket codes.

**Independent oracle.** All 13 examples passed. The suite compares its own integer-cent arithmetic with the API, including percent floor and capped amount discounts, per-ticket half-up tax, immutable snapshots, zero-value complimentary tickets, retained fees, returned tax and team-scoped ledger totals. The end-to-end lifecycle exercises payment, transfer, ordinary refund, waitlist promotion and event cancellation. See [the runnable suite](../acceptance/README.md) and [D21–D24](../DECISIONS.md#d21--addendum-b-pricing-and-refund-history).

**Deployment.** A pinned clean clone reached HTTP 200 with `{"status":"ok"}` at `localhost:8080` in 9.571 seconds with cached base images using exact `docker compose up`. The smoke verified all six Addendum B endpoints. A restart preserved the transferred ticket, sold seat, promo use and ledger. The volume reset installed all 12 migrations with zero users, orders, tickets and ledger entries.

**Concurrent correctness.** The regression reproduced four successful reservations for a four-use promo among 50 buyers, one reservation in the 20-request same-user race, and one complete order among 50 overlapping seat requests. The independent suite additionally verified 10 successful acquisitions for 10 units across 30 buyers, one order from 10 same-key calls, one payment from six simultaneous calls, and FIFO promotion ahead of racing buyers. Regression and independent races covered double check-in, transfer versus check-in and refund, concurrent transfers, seat release and refund accounting. The combined regression ledger reconciled 1,562 cents gross, 1,548 cents refunded and 14 cents retained fees.

**Scoring workload.** The clean clone of `b697a82cf961d0c938c111218bc62557e4271f45` ran 50 closed-loop clients with default list limits, 250 warm-ups and 2,000 timed requests per route. The API generated a fixture with one organization, 100 events, 11,715 tickets and 5,410 ledger entries. Docker Engine 29.5.2 and Compose 5.8.1 ran on a Colima Linux arm64 VM with 4 vCPUs and 5.8 GiB RAM on an Apple M3 Pro. Client, one uvicorn process and PostgreSQL 16.16 shared that VM.

| Route | p95 (ms) | Timed requests | Unexpected |
| --- | ---: | ---: | ---: |
| Public event list | 328.88 | 2,000 | 0 |
| Public event detail | 126.95 | 2,000 | 0 |
| Order detail | 172.07 | 2,000 | 0 |
| Organization order list | 376.06 | 2,000 | 0 |
| Attendee list | 354.08 | 2,000 | 0 |
| Ledger | 357.01 | 2,000 | 0 |
| Order creation | 358.70 | 2,000 | 0 |

All 14,000 timed requests returned expected statuses. Persisted inventory, seat, order, payment, refund and ticket checks found zero violations. The five-field ledger API summary matched the independent SQL aggregation. In cents, gross was 21,435,000, refunded was 1,562,000, net was 19,873,000, fees were 0 and tax was 0. The scoring fixture uses general-admission orders without promos and zero fees and tax. The independent suite and Addendum B regression cases cover nonzero pricing and reserved seats.

**Upgrade.** The isolated upgrade applied migrations 0009–0012 to a populated `ee5a788` database. Paid and free order-create replays and the refund replay were byte-identical before and after the upgrade and after restart. Original ledger rows and totals were preserved, and a historical valid ticket transferred with its original price.
