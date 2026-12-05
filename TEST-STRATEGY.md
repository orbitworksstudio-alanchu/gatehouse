# Requirement-based testing

Start a matrix after reveal. Give each requirement a stable ID and preserve its wording or organizer-approved reference. Track source revision, observable acceptance, implementation, executed evidence and status. Separate explicitly required behavior from assumptions pending clarification.

| ID | Source / revision | Observable acceptance | Code and test | Result |
| --- | --- | --- | --- | --- |
| [ID] | [timestamp or locator] | [given/when/then] | [paths or commands] | [observed or pending] |

- **Unit.** Check business rules and invariants with precise assertions on outcomes and side effects. Add deterministic generated cases when a useful invariant spans many inputs. Record the seed and retained failing case.
- **Integration.** Exercise real storage, protocol and transaction boundaries. Isolate fixture state and clean it up. Exercise persistence across restart if required. Use mocks at genuinely uncontrollable edges.
- **End-to-end.** Start via the judge's command. Exercise a normal workflow from its public entry point and verify the persisted or visible result. Include rejection paths and failure recovery when relevant.
- **Boundary and regression.** Choose relevant empty, malformed, wrong-type, duplicate, max-size, numerical and Unicode cases from the actual contract. Reproduce ordinary functional defects with a minimal deterministic case. Preserve prior cases unless an organizer update supersedes the requirement.
- **Review test quality.** Check that assertions would catch the claimed failure. Isolate state and avoid reliance on wall-clock timing. Keep retries bounded and do not let a rerun hide nondeterminism.
- **Hidden-test readiness.** Trace directly to organizer-specified behaviors, including defaults, status/error contracts and ordering where specified. Check uncovered acceptance paths and unstated choices. Use only self-authored cases derived from the spec.

## Bounded correctness under load

Define the workload after reveal. Target the local competition Compose instance only. Use synthetic data, explicit rate/concurrency ceilings, request deadlines and a stop condition. Record revision, machine, runtime, seed, request mix, warm-up, run length and client setup. Step from a serial baseline to a small concurrent level and then a justified upper level. Record counts, error classes, throughput and latency distribution. Set outcomes or invariants before each run, including duplicates, counts, lost updates, and final persisted state where relevant. Synchronize simultaneous writes deliberately when testing a race. Capture resource use and distinguish server saturation from a load-generator bottleneck. Rerun the same workload after a fix. Report actual measurements, flakiness and untested conditions.
