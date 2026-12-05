---
name: test-planning
description: Design or execute requirement-based HH-001 tests across units, components and end-to-end flows.
---

Use when building a requirement test matrix or strengthening existing evidence. Inputs are the real spec, current code, fixtures and runtime. See TEST-STRATEGY.md.
- For each scoped ID, select observable positive, rejection and boundary cases from the contract. Use unit tests for invariants, real-component tests for integration, and the documented public entry point for end-to-end checks.
- Cover relevant empty, duplicate, malformed, Unicode, numerical and resource boundaries. For functional defects make a deterministic case that can fail before the fix. Use seeded generated tests when a broad invariant justifies them.
- Check assertions and side effects, preserve regressions for retained requirements, and audit mocks and timing. Derive hidden-test readiness strictly from the supplied spec and self-authored cases.
- Execute the selected checks. Record command, revision, status and meaningful outcomes. If setup fails, diagnose the first blocker and report unverified cases instead of claiming success.
