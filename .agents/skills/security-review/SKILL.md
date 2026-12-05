---
name: security-review
description: Inspect HH-001 code and configuration for defensive controls, unsafe defaults and release exposure.
---

Use before a release or on risky changes. Inputs are a candidate SHA, scoped requirements, trust boundaries and existing test evidence. Read SECURITY-CHECKLIST.md.
- Identify real entry points, data and privileged actions. Trace parsing, authorization, query construction, encoding, filesystem handling, error responses and logging at each boundary.
- Inspect validation, resource limits and fail-closed behavior. Verify legitimate rejection with ordinary synthetic wrong-type, oversize or unauthorized cases within normal supported interfaces. Keep the review defensive and focused on remediation.
- Check locked dependencies and supported advisory output. Inspect secret locations by metadata or redacted results, then review public filenames, Git history and transcripts for private material.
- Report findings with severity, exact source, risk, suggested correction and safe verification. Mark unavailable checks and advisory coverage explicitly. Finish when reviewed surfaces and residual risks are traceable.
