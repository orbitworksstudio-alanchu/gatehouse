---
name: feature-implementation
description: Deliver an authorized post-kickoff HH-001 feature through its actual entry point.
---

Use for a scoped build or integration failure. Inputs are requirement IDs, spec revision, candidate SHA and writer authority. Before reveal, return the scope boundary without implementing.
- Define the normal interface, validation, outputs, error semantics and compatibility. For UI work cover keyboard operation, labels, loading, empty, error and success states. Give relevant data writes an invariant and transaction or concurrency boundary.
- Reuse repository contracts and require justified dependencies. Implement the smallest end-to-end change, including safe input handling and recoverable failure behavior. Avoid broad defaults that silently hide errors.
- Run a focused check, then its real integration path. For a failure, capture the first error, isolate the relevant state, distinguish causes with a precise check and patch the smallest confirmed cause.
- Finish with changed paths, IDs, command results and observed behavior. Mark missing permissions, missing inputs or unavailable checks as blocked and identify the next testable step.
