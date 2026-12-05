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

Fully cold registry downloads and native amd64 performance were outside the measured passing startup runs. The local classic builder could not select amd64 from the cached multi-platform indexes. The emulated check prebuilt the same sources against the amd64 child digests of those pinned indexes. The health route is the only deployed feature. Identity, tenant enforcement in application routes, ticketing workflows and the persistent delivery worker await their assignments. The original conversation and raw machine evidence remain in private local storage.
