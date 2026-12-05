---
name: independent-acceptance
description: Review HH-001 architecture, scoped diffs and requirement correctness with a supported verdict.
---

Use for read-only review of a pinned revision. Inputs are exact SHA, spec versions, scope, requirement matrix and executed evidence.
- Compare actual contracts and runtime checks with the mandatory clauses. Review the base-to-candidate diff for behavior loss, architectural coupling, concurrency faults and complexity that has a concrete cost.
- Inspect tests for weak assertions and missing failure or retained-contract coverage. Rank confirmed defects by scoring impact, severity and time. Include source location, observable impact and minimal fix.
- Give a PASS, FAIL or BLOCKED verdict per major criterion. PASS requires actual evidence. Identify missing runtime or source access separately and leave the worktree unchanged.
- Finish when each scoped acceptance criterion has a justified verdict and all material findings can be handed to the writer.
