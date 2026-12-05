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
