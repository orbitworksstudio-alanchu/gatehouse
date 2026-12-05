---
name: load-testing
description: Verify HH-001 concurrency invariants and bounded local performance after reveal.
---

Use when a real workload is specified or representative operations are known. Inputs are a running local competition instance, revision, synthetic fixtures and defined success and stop conditions.
- Define representative mixes and a serial baseline, then a justified bounded concurrent workload. Set a rate ceiling, timeouts and duration. Capture environment, seed and expectations before measuring.
- Simultaneously exercise relevant operations and compare final persisted state to invariants such as uniqueness and no lost updates. Measure errors, throughput, observed latency and resource use. Stop on the predefined safety limit or sustained fault.
- Distinguish client saturation and server bottlenecks before profiling the measured hot path. Re-run the same workload after an optimization, including correctness assertions.
- Finish with workload, commands, raw outcome summary, observed comparison and limitations. An unavailable target, unknown invariant or failed harness means blocked or inconclusive, with the cause recorded.
