# [Application name]

[Two sentences explaining the problem and the mandatory workflow a judge can try.]

## Start and try it

From the repository root, with Docker and Compose available:

```sh
docker compose up
```

[Give the actual URL or entry command, readiness indicator, and a short example that works from fresh state. Document a scoped stop command.]

## Architecture

[Show the implemented request/data path in a small Mermaid or text diagram. Explain component ownership, trust boundaries, persistence and the two or three design decisions that matter.]

## Interfaces and examples

[Include applicable API or UI contracts, accepted inputs, response/error behavior and runnable examples with synthetic data. Link to detailed contracts only if needed.]

## Verify the implementation

[Exact commands for executed unit, integration and end-to-end tests. Include required prerequisites for optional development checks.]

| Requirement | Where implemented | Executed proof |
| --- | --- | --- |
| [ID] | [source] | [test or observed run] |

## Security and correctness under load

[Explain controls and the checks that exercised them. Give revision, environment, workload, duration, concurrency, throughput, latency, errors and invariant results where measured. Disclose gaps and limits.]

## Specification changes and trade-offs

[State what changed during the event, what stayed compatible, and what remains limited. Link to change evidence.]

## Agent harness and session logs

[Describe the actual roles and handoffs, link the harness files and the approved coding-session log index. Include relevant tools and verification chronology.]
