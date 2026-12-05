# Gatehouse

Gatehouse is the backend API for a multi-tenant event ticketing system. Assignment A01 delivers the runtime and shared infrastructure. The only live endpoint is `GET /api/health`.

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

The suite covers the HTTP contract, request validation order, cursor integrity, timestamp formatting, real PostgreSQL startup and migrations, event locks and transaction rollback. Run it against a disposable Gatehouse project. Docker build inputs include only application source, test source and the pinned dependency files.

## Architecture

| Path | Responsibility |
| --- | --- |
| `gatehouse/main.py` | API assembly, lifespan and database-backed readiness |
| `gatehouse/api/` | Public error envelope, request parsing, keyset pagination and serialization |
| `gatehouse/db/` | Connection pool, transactions, SQL migration runner and outbox |
| `docker/` | Automatic random credentials and application database role |
| `tests/` | Contract and PostgreSQL integration tests |

Gatehouse is a modular monolith. Future domain services own their business invariants and share the PostgreSQL transaction conventions in [DECISIONS.md](DECISIONS.md). [Requirements](docs/REQUIREMENTS.md) links A01 requirements to implementation and checks. [Engineering log](docs/engineering-log.md) records observed acceptance results.

A01 has no authentication, organizations, events, inventory, orders, payments, refunds, attendees, waitlist or webhook delivery. The outbox supports transactional enqueue only. Frontend functionality is outside the competition scope.
