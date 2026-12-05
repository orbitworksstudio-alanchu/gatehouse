# Gatehouse requirement traceability

Source is the founder's December 5, 2026 A01 Foundation brief. The native record is private. The official full build specification and mandatory addendum are separate inputs for later assignments.

| ID | Brief | Observable acceptance | Implementation and evidence |
| --- | --- | --- | --- |
| F01 | §§3, 11 | Fresh `main`, first commit after 10:45 EST, baseline untouched, all skill links resolve, private push when authenticated | Git root record, tracked tree scan, baseline and link checks, remote visibility check |
| F02 | §§4–5 | Root `docker compose up` reaches ready health within 60 seconds without setup | `Dockerfile`, `docker-compose.yml`, clean-clone timed probe |
| F03 | §5 | Ready response is exactly `{"status":"ok"}`; DB outage makes readiness fail and recovery restores it | `gatehouse/main.py`, external HTTP probes and `test_actual_health` |
| F04 | §5 | Restart preserves a committed marker and volume removal resets data | Named volumes and external PostgreSQL marker checks |
| F05 | §§4–5, 8 | Bounded PostgreSQL pool, pinned portable images and dependencies, secure bootstrap, required environment defaults | Compose config, manifests, lockfiles, `test_runtime_database_role_is_not_a_superuser_or_public_schema_owner` |
| F06 | §§5–6 | Opaque random IDs, UTC timestamps, JSON errors and precedence-safe validation | `gatehouse/ids.py`, `gatehouse/api/`, `tests/test_api.py` |
| F07 | §6 | Limits default to 50, cap at 100, reject below 1. Oldest-first stable boundary and tenant/filter-bound cursors | `pagination.py`, `tests/test_pagination.py`, SQL convention in D02 |
| F08 | §7 | Repeatable migrations, rollback of failed writes and event-scoped concurrency | `gatehouse/db/`, `tests/test_database.py`, D03 |
| F09 | §§7–8 | Outbox append commits or rolls back with caller business mutation | First SQL migration, `outbox.py`, database commit and rollback test |
| F10 | §§8–9, 12 | Scope limited to foundation, proportionate docs, native evidence preserved privately | README, HARNESS, DECISIONS, roles, engineering log and private session index |

The acceptance revision and measured results are in [engineering-log.md](engineering-log.md). Domain-specific money, access and oversell behavior will be verified when those domains exist.

## A02 — Identity and tenancy

The supplied A02 assignment governs the routes and rules below. The exact brief is preserved in the private session evidence.

| ID | Brief | Observable acceptance | Evidence |
| --- | --- | --- | --- |
| I01 | §§4–6 | Register, log in, get the caller and revoke only the active token. Enforce password limits, 24-hour expiry and case-insensitive email uniqueness. | `auth.py`, `models.py`, `test_session_lifecycle_and_password_storage`, password boundary and duplicate-registration tests |
| I02 | §6 | Commit each failure and throttle on the eleventh within 60 seconds, including across case variants and restart. Correct credentials are blocked until enough failures age out. | `test_login_failure_parity_and_rolling_window`, `test_concurrent_failed_logins_remain_persisted`, Compose restart check |
| I03 | §§5, 7 | Create and list tenant organizations, enroll owners atomically, validate slugs and limit member management to owners. | `test_org_membership_workflow_and_visibility`, slug and concurrency tests |
| I04 | §7 | One membership per account per organization, one or more surviving owners and fresh authorization under contention. | `test_concurrent_duplicate_member_creation` and three `test_concurrent_owner_mutations` scenarios with PostgreSQL lock barriers and persisted role assertions |
| I05 | §§4, 8–10 | Scope cursors to a caller, tenant and list type. Apply 401, 404, 403, 400, then 409 precedence. Share event, order and tenant permission rules. | `test_bound_keyset_pagination`, `test_error_precedence_and_malformed_inputs`, `test_shared_permissions` |
| I06 | §§11–12 | Pass A01 and A02 tests. Verify all eleven endpoints on port 8080, fresh bootstrap and A01 upgrade, restart durability and isolated volume reset. | [Engineering log](engineering-log.md#2026-12-05--a02-identity-and-tenancy) and private Docker evidence |

## A03 — Events and inventory

The supplied A03 assignment governs the routes and rules below. The exact brief is preserved in private session evidence.

| ID | Brief | Observable acceptance | Evidence |
| --- | --- | --- | --- |
| E01 | §§5–6, 10 | Create draft events as owner and staff, read private details, publish after adding a ticket type, publish idempotently, reject cancelled writes | `test_lifecycle_visibility_and_tenant_boundaries`, `test_cancelled_fixture`, `test_overlapping_publication_is_idempotent` |
| E02 | §7 | IANA validation, DST gap rejection, earliest fold, UTC `Z`, complete and partial interval validation | `test_event_validation`, `test_partial_event_and_timezone_reinterpretation`, lifecycle test, D07 |
| E03 | §§8–9 | Strict ticket limits, partial updates, sales boundaries, current remaining, quantity constraint and overlapping mutations | `test_ticket_boundaries_and_partial_update`, `test_ticket_validation`, `test_sales_window_edges`, `test_inventory_guard_and_overlapping_hold`, `test_concurrent_ticket_type_patches_preserve_other_fields`, D08 |
| E04 | §§4, 10–12 | JSON errors, visibility and validation precedence, nested tenant scope, current role after lock contention, stable and scoped opaque cursors | `test_precedence_and_malformed_input`, lifecycle test, `test_stale_membership_is_rechecked_after_writer_waits`, `test_pagination_scope_tamper_ties_and_limits`, shared A01/A02 tests |
| E05 | §§11, 13 | Preserved A02 data on upgrade, new schema on fresh Compose, HTTP health, restart durability, bounded public discovery probe | [Engineering log](engineering-log.md#2026-12-05--a03-events-and-inventory) |
| E06 | §§5–6, 9, 14 | Shared locks, inventory and sales interfaces are available. Orders, coordinated cancellation, refunds, expiry, waitlist promotion and cover storage have downstream acceptance tests. | `events/store.py`, D08, D09. Downstream acceptance deferred. |

## A04 — Transaction engine

Source is the founder's December 5 A04 assignment, retained in the private record. A05, A06 and A07 have separate acceptance gates.

| ID | Brief | Observable acceptance | Implementation and evidence |
| --- | --- | --- | --- |
| O01 | §§4–7, 13 | Authenticated all-or-nothing purchase, normalized and priced server-side, published visibility, sales cutoff, typed quantities and per-type limits | `orders/routes.py`, `orders/service.py`, A04 functional tests |
| O02 | §8 | Buyer- and operation-scoped durable replay, identical status and body, no key on failure, concurrent and cross-event isolation | `db/idempotency.py`, A04 tests B, C and J and restart probe |
| O03 | §§9–11, 14 | Mock card outcomes, atomic held-to-sold conversion, exact ticket counts, one payment and one secret-free outbox event, free issuance | Migration 0004, `db/ledger.py`, `orders/store.py`, A04 tests D and E |
| O04 | §§7, 12 | Durable background expiry, database-clock deadline after contention, cancellation and release, stale availability repair, restart recovery | `orders/expiry.py`, `orders/inventory.py`, event detail and quantity integration, A04 tests E, F, H and I |
| O05 | §§4, 13, 15 | All seven endpoints, buyer and member visibility, action precedence, holder-email selection, scoped oldest-first cursors and batched items | `orders/routes.py`, shared pagination, A04 tenant and pagination tests |
| O06 | §§16–18 | Real TCP/PostgreSQL races A–J with persisted counter reconciliation, full regression, upgrade and fresh Compose, continued operation after restarting | `tests/test_orders.py` and [A04 engineering evidence](engineering-log.md#a04--transaction-engine) |
| O07 | §§15, 19–20 | Preliminary 50-client latency measurement, common A05 release and refund affordances, downstream responsibilities defined | D10–D12 and [A04 engineering evidence](engineering-log.md#a04--transaction-engine) |

## A05 — Financial integrity

The source is the founder's December 5 A05 assignment, which is preserved in the private record. Claude implemented it as the sole writer. [D13](../DECISIONS.md#d13--refunds-ledger-waitlist-and-event-cancellation-a05) records the interpretations. The tests are in `tests/test_finance.py` unless noted otherwise.

| ID | Brief | Observable acceptance | Implementation and evidence |
| --- | --- | --- | --- |
| R01 | §§6, 8 | Owner-only ticket refunds use immutable prices and support partial, sequential and full refunds. Wrong-order, void and checked-in tickets are rejected atomically. Owner, staff and outsider access is enforced. | `finance/service.py`, `finance/routes.py`, migration 0005. Tests: `test_partial_sequential_full_refund_with_historical_prices`, `test_refund_validation_is_atomic_and_failed_keys_are_reusable`, `test_refund_and_ledger_authorization_and_tenancy` |
| R02 | §8 | Refund keys use the `order.refund` scope and a canonical ticket set. Exact replay after state changes, conflicts and unconsumed failures work. Concurrent identical keys produce one refund. | `KeyScope` reuse. Tests: `test_b_concurrent_same_refund_key` ×2 and the refund tests above |
| R03 | §9 | Organization summary, isolation, cursor binding, limits, free orders, append-only rows, gross, refunded and net invariants. Unique ledger entry per refund. | `ledger_page`, ledger indexes. Tests: `test_ledger_pagination_isolation_free_orders_and_append_only`, plus `finance_reconcile` after every financial test |
| W01 | §10 | Published, not-started and sold-out rules, duplicate joins, FIFO positions, departures, absent leave and `/me` returning 404, hidden identities and cancelled visibility. | `waitlist/`. Tests: `test_waitlist_rules_fifo_positions_and_visibility`, `test_f_concurrent_joins_and_departures` |
| W02 | §11 | Promotion inside `release_inventory` for buyer cancellation, expiry, refunds and capacity increases. Multi-unit and free-ticket promotion, repeated promotion after expiry, and public exclusion while waiters remain. | `promote_waitlist`. Tests: `test_promotion_on_cancel_expiry_refund_and_public_exclusion`, `test_multi_unit_free_and_capacity_promotions`, `test_e_public_buyers_compete_with_waitlist_promotion`, `test_g_concurrent_expiry_processors_and_promotion` |
| C01 | §12 | Cancellation of draft, published and started events. Checked-in and complimentary tickets are voided (complimentary through a controlled fixture). It avoids double refunds, cancels pending orders, clears waitlists without promotion, balances the ledger, emits the expected events, hides the event from public routes, rejects repeats and enforces owner, staff and outsider access. | `cancel_event`. Tests: `test_event_cancellation_refunds_voids_and_hides`, `test_cancel_draft_and_started_events` |
| X01 | §§7, 15 | Races A–K run as overlapping TCP requests behind PostgreSQL lock barriers. Persisted reconciliation covers inventory, ledger, refunds, statuses, waitlist priority and the outbox. | Concurrency tests A–G and `test_h_i_j_k_cancellation_races`, repeated three additional times |
| X02 | §§13, 17 | Outbox atomicity. The A04→A05 upgrade preserves data. Restart and downtime promotion, Docker startup and a 50-client performance probe complete. | [A05 engineering log](engineering-log.md#a05--financial-integrity) |

## A06 — Attendees and check-in

The source is the founder's December 5 A06 assignment. [D14](../DECISIONS.md#d14--attendees-cover-media-and-a05-alignment-a06) records validation and interpretation choices. The A06 tests exercise the HTTP routes over TCP against PostgreSQL.

| ID | Brief | Observable acceptance | Implementation and evidence |
| --- | --- | --- | --- |
| A06-01 | §§4–5, 13 | Owner and staff check in a valid ticket once. Unknown and wrong-event codes return 404. Repeated and void scans return the specified conflicts. The real UTC time and code-free outbox event commit with the status. | `attendees/routes.py`, `attendees/service.py`, migration 0006 and `test_check_in_authorization_timestamp_and_ticket_states` |
| A06-02 | §§4, 6, 13 | All ticket states and holder details, oldest-first pages, literal case-insensitive name and email search, clamped limits, and tamper-resistant cursors scoped to the authorized event and filter. | `attendee_rows`, shared pagination, `test_attendee_search_pagination_and_isolation` and [performance evidence](engineering-log.md#a06--attendees-and-check-in) |
| A06-03 | §§7–8, 13 | Bounded UTF-8 CSV import issues valid rows, reports logical record numbers, rejects malformed files and limits, handles insufficient stock atomically and honors queued reservations. Complimentary tickets consume sold inventory and have secure codes, no order and zero original price. | `api/multipart.py`, `parse_csv`, `import_attendees`, shared expiry and ticket issuance, and the CSV import and inventory tests in `tests/test_attendees.py` |
| A06-04 | §§9, 13 | CSV streams every event ticket in the exact column order. Serialization preserves Unicode, quoting and line breaks and neutralizes spreadsheet formulas without changing stored values. | `export_csv`, `spreadsheet_text`, and `test_csv_export_all_statuses_quoting_and_formula_escaping` |
| A06-05 | §§10, 13 | Real PNG and JPEG validation, bounded upload and decoding, secure atomic replacement, published-only bytes and correct media headers, restart durability. | `events/covers.py`, migration 0006, cover and multipart tests, and Compose lifecycle verification |
| A06-06 | §11 | One ledger entry for a successful ordinary refund, including zero cents. Replays are exact and totals unchanged by zero entries. Cancelling complimentary tickets is financially neutral. | `finance/service.py`, migration 0006, `test_ordinary_zero_refund_replay_and_unmoved_summary` and the complimentary import accounting test |
| A06-07 | §12 | Existing waiters receive released inventory after start. New joins and public purchases still close at start. Permanent event cancellation does not promote. | `promote_waitlist`, `test_waitlist_releases_after_start_without_new_joins_or_purchases` and cancellation regression tests |
| A06-08 | §§14–16 | Overlapping HTTP tests cover scanners, refund and cancellation, imports, orders, expiry with FIFO and cover replacement. Inventory, states, ledger and logical messages reconcile. | `tests/test_attendees.py` and [engineering log](engineering-log.md#a06--attendees-and-check-in) |
| A06-09 | §§15–16 | A05 upgrades preserve ledger rows and exact saved bytes. Exact Compose startup, restart persistence and project-scoped volume reset work. Five logical topics are defined for A07. | [Engineering log](engineering-log.md#a06--attendees-and-check-in) and [A07 contract](../DECISIONS.md#d15--a07-outbox-contract) |

## A07 — Teams and hierarchical authorization (mandatory Addendum A)

The source is the founder's December 5 A07 assignment, which reproduces the organizer's mandatory Addendum A. The private record preserves it. Claude Code was the sole writer. [D16](../DECISIONS.md#d16--teams-and-hierarchical-authorization-a07-addendum-a) records interpretations and [D17](../DECISIONS.md#d17--a08-webhook-authorization-interface) records the A08 webhook interface. The tests are in `tests/test_teams.py` and exercise the HTTP API over TCP against PostgreSQL.

| ID | Addendum clause | Observable acceptance | Implementation and evidence |
| --- | --- | --- | --- |
| T01 | New endpoints, hierarchy constraints | Seven team endpoints, owner-only roots, PATCH and DELETE, lead-created children, five-level limit across moved subtrees, self and descendant cycles, `team_not_empty` for children or any event, membership cleanup | `teams/routes.py`, `teams/store.py`, migration 0007, `test_team_crud_depth_cycle_and_deletion` |
| T02 | Managing teams, rule 1 | Organization members only, `already_member`, lead subtree limits, owner-only first and last team including self-removal, cascade on organization removal, multiple teams and roles | `test_memberships_first_last_team_and_escalation` |
| T03 | Rules 2–4, 6–8 | Owner, team-less staff, ancestor, child, sibling and multi-team visibility, unassigned events, 404 for hidden detail and every nested route, lists filtered before pagination | `teams/access.py`, `events/access.py`, `test_event_visibility_matrix_lists_and_details`, `test_hidden_mutations_are_404_and_visible_forbidden_are_403` |
| T04 | Events and teams | `team_id` on every event, same-organization 404, create coverage rule, reassignment by owner or lead of both teams, no lead move to null, unchanged value allowed, immediate effect | `test_event_create_and_reassignment_rules`, `test_reparenting_and_cursor_reuse_apply_current_scope` |
| T05 | Rule 5, Leads, rule 9 | Lead refunds only for led events, ledger page and summary limited to led events, members and team-less staff 403, buyers keep their own orders and tickets. Another buyer's order: visible detail 200, pay and cancel 403; hidden detail, pay and cancel 404 | `test_orders_buyers_refunds_and_scoped_ledger` |
| T06 | Tenant isolation | Cross-organization teams, parents, members and assignments are 404, with database composite keys as a backstop | `test_cross_tenant_isolation` |
| T07 | Consistency under concurrency | Races A–I behind the real organization lock, with persisted-state assertions | `test_a_…` through `test_i_…` in `tests/test_teams.py` |
| T08 | Leads manage webhooks | Completed in A08: leads create, list and delete their own webhooks, which receive only events they lead when each event fires (W05–W07) | [D18](../DECISIONS.md#d18--webhook-engine-and-team-scoped-recipients-a08), `tests/test_webhooks.py` |

## A08 — Webhook engine and team scoping

The source is the founder's December 5 A08 assignment, which reproduces the original webhook specification and the mandatory Addendum A webhook clauses. The private record preserves it. Claude Code was the sole writer. [D18](../DECISIONS.md#d18--webhook-engine-and-team-scoped-recipients-a08) records the design and interpretations. Tests are in `tests/test_webhooks.py` and run the HTTP API over TCP against PostgreSQL with loopback receivers and a fake resolver.

| ID | Assignment clause | Observable acceptance | Implementation and evidence |
| --- | --- | --- | --- |
| W01 | §4 endpoints, §6 contracts | Four endpoints. The secret appears only at creation. Events are validated. Error precedence is 401 → 404 → 403 → 404 (webhook) → 400. Lists use bound cursors, default 50 and a maximum of 100. Cross-tenant IDs return 404. No 422 or 500 for malformed input. | `webhooks/routes.py`, `test_endpoint_contracts_pagination_and_precedence` |
| W02 | §4 delivery contract | All five event types deliver `{id, type, created_at, data}` with API objects. The raw body verifies with HMAC over `timestamp + "." + body`. No codes, contact details or secrets. | migration 0008, producers, `test_all_event_types_payloads_signatures_and_secrecy` |
| W03 | §4 retries | Non-2xx, redirects and 5-second timeouts fail. 2xx stops retries. Five attempts at most, with `base × 2^(n−1)` gaps. Event ID and body bytes are identical across retries. Attempts are persisted with a null status when no response arrived. | `webhooks/worker.py`, `webhooks/delivery.py`, `test_retry_backoff_max_attempts_and_stable_bytes`, `test_redirect_timeout_unreachable_and_large_responses` |
| W04 | §4, §8 asynchrony | Business latency does not depend on the receiver. Delivery uses a separate small pool and holds no connection during HTTP. | `test_business_latency_is_independent_of_receivers`, `test_preliminary_fifty_client_workload` |
| W05 | §5 ownership | Owners manage everything. Leads manage only their own webhooks; others are 404. Staff and former leads get 403. Promotion and demotion keep the creation-time scope. | `test_lead_ownership_visibility_and_role_changes` |
| W06 | §5, §7 eligibility | Ancestor leads receive descendant events, but not parent, sibling, unrelated or unassigned events. Owner webhooks receive everything. Membership removal, reinstatement without replay, reparenting, reassignment, organization removal and re-adding take effect for future events only. No retroactive delivery. | `test_event_time_eligibility_matrix_and_permission_changes` |
| W07 | §7 capture and linearization | Capture happens at commit under a shared per-organization fence. Eligibility writers take it in exclusive mode. Deterministic races cover subscription creation and deletion, lead removal against payment, reassignment, and membership or hierarchy changes against expiry promotion. | `test_subscription_creation_and_deletion_race_event_firing`, `test_lead_removal_and_reassignment_race_public_payment`, `test_membership_and_hierarchy_changes_race_expiry_promotion` |
| W08 | §§7, 10E uniqueness | `UNIQUE (outbox_id, subscription_id)`. Concurrent pays, scans and same-key refunds each yield one logical event and one delivery per subscriber. Declined, failed and rolled-back actions yield none. A mixed churn run has no deadlocks, no 5xx and no orphans. | `test_concurrent_payment_check_in_and_refund_produce_single_logical_deliveries`, `test_mixed_storm_has_no_deadlocks_errors_or_orphans`, `test_rollback_and_historical_outbox_rows_create_no_deliveries` |
| W09 | §8 recovery and deletion | Queued, scheduled and interrupted deliveries resume after restart. Deletion cancels scheduled attempts and prevents new capture. An undecryptable secret does not block the queue. | `test_restart_recovers_queued_scheduled_and_interrupted_deliveries`, `test_deletion_cancels_scheduled_attempts_and_prevents_capture`, `test_undecryptable_secret_does_not_block_other_deliveries` |
| W10 | §9 SSRF | Covers schemes, credentials, encoded and ambiguous authorities, trailing dots, numeric forms, IPv4 and IPv6 classes, mapped and translated forms, metadata addresses, mixed answers, an exact allowlist, registration and delivery checks, DNS rebinding, connection pinning, TLS hostname verification, ignored proxies and unfollowed redirects. | `webhooks/destinations.py`, `webhooks/delivery.py`, URL and address tables, `test_registration_ssrf_rules`, `test_delivery_time_rebinding_pinning_and_proxy_bypass`, `test_https_keeps_certificate_and_hostname_verification` |
| W11 | §11 migration and runtime | Migration from a populated schema-7 database preserves data and creates no deliveries for historical outbox rows. The suite covers clean-clone startup, restart persistence and project-scoped reset. | [Engineering log](engineering-log.md#a08--webhook-engine-and-team-scoping) |

## A09 — Security hardening (partial)

The A09 session ended before it wrote a traceability table. The [engineering log](engineering-log.md#a09--security-hardening-partial) records the changes that were committed, their evidence and the outstanding items, including untriaged base-image advisories.

## A10 — Full-scale performance and correctness

The source is the founder's December 5 A10 assignment, which applies the published p95 < 500 ms requirement at 50 concurrent clients and asks for a combined concurrency and Docker recheck. [D19](../DECISIONS.md#d19--full-scale-benchmark-method-a10) records the method. The A10 run measured the application code that was later committed as A09 (see the [engineering log](engineering-log.md#a10--full-scale-performance-and-correctness)).

| ID | Assignment clause | Observable acceptance | Implementation and evidence |
| --- | --- | --- | --- |
| P01 | §5 fixture | At least 1 organization, 100 events, 10,000 tickets and 5,000 ledger entries, built consistently | `tests/benchmark.py` seed. The run had 1 organization, 100 events, 5,200 orders, 11,715 tickets and 5,410 ledger entries |
| P02 | §6 latency | p95 < 500 ms for public list, public detail, order detail, organization orders, attendees, ledger and order creation at 50 clients | 2,000 timed requests per route. The highest p95 was 354.59 ms, with 0 unexpected responses |
| P03 | §7 persisted consistency | After the workload, inventory counters, order states, ticket states, refunds and ledger totals reconcile, and the ledger API summary matches SQL | Benchmark `INVARIANTS`, all zero. The full suite and a repeated run of its concurrency subset passed |
| P04 | §9 Docker | `up` serves `{"status":"ok"}` on 8080 within 60 s. Data survives restart, and the project-scoped `down -v` resets it | Isolated project `gatehouse-a10dock`. Ready in 3.0–3.2 s with prebuilt images |

## A11 — Final functional compliance

The source is the founder's December 5 A11 assignment. The complete original Build spec is not stored locally as one document. Its operative sections are reproduced in the A01–A08 assignment briefs, and Addendum A is reproduced verbatim in the A07 brief. All of these are kept in the private record. This review therefore uses those briefs, the matrices above and the code as the acceptance standard.

| ID | Scope | Status | Evidence |
| --- | --- | --- | --- |
| Z01 | Endpoint inventory: 50 mandatory functional endpoints plus health | VERIFIED | Route decorators map one-to-one to the briefs: identity 11, events 9, orders 7, refunds, ledger and event cancellation 3, waitlist 3, attendees 4, covers 2, teams 7 and webhooks 4. Each has HTTP tests in the full suite. |
| Z02 | Original specification domains (A02–A06, A08) | VERIFIED | Rows I01–I06, E01–E05, O01–O07, R01–X02, A06-01–A06-09 and W01–W11, all passing in the A11 full suite |
| Z03 | Addendum A clauses: endpoints, definitions, rules 1–9, managing teams, events and teams, leads and constraints | VERIFIED | Rows T01–T08. Each clause was cross-checked against `tests/test_teams.py` and `tests/test_webhooks.py`. |
| Z04 | Two-concurrent CSV export limit (superseded by C02 in A12.1) | VERIFIED at A11, internal decision | Not a published rule. The A06 brief requires only reasonable export memory. A09 caps streaming exports at two per API process to protect the connection pool. `test_csv_export_busy_limit_follows_authorization_and_releases_slots` checks that 401 and 404 come before 503, that a third export gets `503 service_unavailable` and that slots are released afterwards. |
| Z05 | Upgrade lifecycle from A08 `6451860` to the A10.1 release candidate `097c6f3` | VERIFIED | The same volumes returned byte-identical session, ledger, webhook list, order, CSV and idempotent replay responses after the upgrade and again after restart. See the [engineering log](engineering-log.md#a11--final-functional-compliance). |
| Z06 | Base-image advisories | Triaged, not changed | See the [engineering log](engineering-log.md#a11--final-functional-compliance) |

## A12.1 — Final corrections

The source is the founder's December 5 A12.1 assignment, which follows from the A12 acceptance findings. [D20](../DECISIONS.md#d20--bounded-waiting-instead-of-fail-fast-admission-a121) records the design.

| ID | Finding | Correction | Evidence |
| --- | --- | --- | --- |
| C01 | 18 of 50 concurrent registrations and 18 of 50 concurrent logins got `503` | Password admission waits, with a bounded queue and timeout | `test_fifty_concurrent_registrations_and_logins_queue_instead_of_rejecting`, `test_concurrent_conflicts_and_failed_logins_keep_contract_and_release_capacity`, `test_password_admission_is_bounded_and_released` and the A12.1 load probe |
| C02 | A third concurrent CSV export got an immediate `503` | Authorized exports wait for a slot without holding a database connection | `test_csv_export_queue_follows_authorization_and_releases_slots` (the updated Z04 test), `test_csv_export_uses_the_authorization_snapshot` and the A12.1 load probe |
| C03 | At 100 clients, 23 of 100 orders and 124 of 300 public reads got `503` | Pool `max_waiting` raised from 64 to 128. Pool size and timeout unchanged | A12.1 load probe before and after the change, plus the repeated official benchmark |
| C04 | `README.md` had no known-limitations section (submission item 3) | Section added | [README](../README.md#known-limitations) |

## A13 — Addendum B

The organizer's December 5 Addendum B is the source for promo codes, fees and tax, reserved seats and transfers. The A13 assignment supplied integration criteria. The 50 pre-B endpoints remain in scope. Addendum B adds six endpoints, for 56 functional routes plus health.

| ID | Brief | Observable acceptance | Implementation and evidence |
| --- | --- | --- | --- |
| B01.1 | §5 | Validate event tax and ticket-type fees. Snapshot per-ticket discount, fee, rounded tax and order totals at creation. Charge fees on zero-priced tickets. Complimentary tickets are zero-value. | Migrations 0009–0012, shared `orders/pricing.py`, `test_combined_pricing_transfer_refund_fifo_and_ledger`, `test_amount_cap_zero_price_fee_and_complimentary` |
| B01.2 | §5 | Ordinary refunds return price paid plus tax. Event cancellation also returns fees on remaining tickets. Ledger totals reconcile for owners and leads. | `finance/service.py`, cancellation and scoped-ledger Addendum B tests, benchmark reconciliation, D21 |
| B02.1 | §6 | Covered organizers create, page and edit codes. Validate code, scope, window, value and limits. | `orders/promo_routes.py`, `test_promo_management_scope_pagination_and_field_validation` |
| B02.2 | §6 | Reject invalid, exhausted or reused codes. Reserve one redemption per order. Release unpaid redemptions. Replay exactly and prevent concurrent oversubscription. | `orders/promos.py`, promo reservation, event cancellation and overlapping promo tests, D22 |
| B03.1 | §7 | Create fixed seat maps and page in creation order. Normalize selected labels and split lines. Apply all-or-nothing reservation and existing per-order limits. | `events/seats.py`, seat validation, cursor, idempotency and 50-client overlap tests |
| B03.2 | §7 | Integrate seats with settlement, expiry, cancellation, refunds, FIFO promotion, check-in and CSV. | `orders/inventory.py`, `waitlist/service.py`, `attendees/service.py`, free seated FIFO and combined lifecycle tests |
| B04.1 | §8 | Current holder reads and transfers. Enforce transfer limit and ticket/event state. Rotate the code, preserve financials and hide the new code from the former holder. | `orders/tickets.py`, transfer claim and closed-event tests, combined lifecycle, D23 |
| B04.2 | §8 | Verify check-in and refund race outcomes, one winner for concurrent transfers and one logical team-scoped webhook event. | Ordered PostgreSQL lock-barrier tests and `test_transfer_webhook_delivers_once_and_uses_led_event_scope` |
| B05 | §§11–14 | Verify full TCP/PostgreSQL regression, 50-client official benchmark, clean Docker startup, upgrade and persistence. | [Engineering log](engineering-log.md#a13--addendum-b) |

## A16 — Final release acceptance

The release crosswalk compared the application route inventory with the actual organizer documents `Build spec.md`, `Addendum A - Teams.md` and `Addendum B - Promo codes, transfers, seats and fees.md`. All 43 base routes, seven team routes and six Addendum B routes matched by verb and path. Health was verified separately on the clean-clone Compose deployment.

| Acceptance area | Final verification |
| --- | --- |
| Retained original and team contracts | Compose regression by domain, including shared errors, UTC serialization, pagination, visibility, conditional writes and team-scoped event operations. [Tests](../tests) |
| Error precedence for orders | H1 was reproduced on A13 and corrected for invalid promos, including under competing inventory, sales and idempotency conflicts. The focused regression and independent P01 exercise the published 400-before-409 rule. |
| Addendum B compatibility | A14 cases Q01, Q02 and B04-09 verify pricing snapshots and buyer ticket visibility. B03-15 and B04-10 verify seat and current holder reporting. B02-07–15 and S2 cover redemptions, expiry and waitlist promotion. |
| Finance and concurrency | Independent oracle plus B01 and S1–S5 cover per-ticket rounding, retained fees, cumulative refunds and team scope. C01–C05, B02-14/15, B03-11 and B04-12–14 verify concurrent outcomes. B04-16 verifies the signed transfer notification. |
| Deployment and performance | Exact clean-clone startup, restart, volume reset, pre-B upgrade evidence and the seven-route workload are tied to their tested revisions. [A16 evidence](engineering-log.md#a16--final-release-verification) |
