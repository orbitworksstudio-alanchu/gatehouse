# Competition prompts

Replace bracketed fields with real competition inputs. Start the session at the repository root with the applicable role and [HARNESS.md](HARNESS.md).

## 1. Kickoff specification analysis

> The reveal is complete. Read [verbatim source and timestamp]. Preserve original wording, map mandatory requirements to stable IDs and observable acceptance, and list assumptions and targeted organizer questions separately. Identify the first end-to-end workflow and top risks. Report gaps in the source before relying on inferred behavior.

## 2. Architecture selection

> Use [spec revision, matrix, deadline and constraints]. Compare only viable architectures briefly. Select the simplest that satisfies persistence, concurrency, security and exact Compose startup where applicable. State the contracts, ownership and invariants, the first vertical slice, and the assumptions that might change the choice.

## 3. Initial implementation

> You are the sole writer. At [base SHA] deliver [first mandatory workflow] from [spec revision]. Write the minimal implementation and actual Compose configuration now that kickoff has passed. Exercise the public entry point from Compose against fresh state, run targeted checks, and report exact results and the next required slice.

## 4. Feature implementation

> You are the sole writer. Implement [requirement IDs] against [spec and SHA] within [scope/time]. Preserve still-required contracts. Add targeted positive, boundary and rejection checks as relevant. Execute them plus the impacted integration check. Report changed files, observed outcomes and remaining gaps.

## 5. Integration testing

> At [SHA] verify [requirements/workflows] against the real relevant components and fresh fixture state. Include normal behavior, relevant failures and state effects. Run exact commands, record outcomes and isolate the smallest confirmed failing behavior. Keep changes within the assigned writer role.

## 6. Independent correctness review

> Read only [spec, matrix, SHA and evidence]. Compare observable behavior and tests with each scoped explicit requirement. Identify gaps, weak or nondeterministic checks, and fragile assumptions. Return severity, requirement, file/line, evidence, expected behavior and actionable fix. Give PASS, FAIL or BLOCKED for the scope and identify unrun checks.

## 7. Defensive security review

> Review [SHA and intended trust boundaries] read-only. Inspect controls, validation, authorization, secrets, logging, unsafe APIs and dependency evidence. Use ordinary expected-rejection verification only. Report severity, source, contract, impact and concrete remediation with a safe regression assertion. Distinguish confirmed findings from risks awaiting evidence.

## 8. Concurrency and load testing

> At [SHA] design and execute a bounded local workload for [specified operations]. Define rate and concurrency ceilings, deadlines, synthetic data and stop conditions. Measure serial baseline and selected concurrent levels. Check durable invariants and final state, and record environment, observed counts, timing, errors and limitations.

## 9. Surprise requirement

> Capture [organizer announcement and time] verbatim and pin [last verified SHA]. Map new, changed and superseded requirements and identify affected contracts. Preserve other verified behavior. As sole writer, add acceptance and regression checks, make the smallest correct change, run the new and impacted old tests and Compose smoke, and update documentation.

## 10. Defect correction

> As sole writer at [SHA], verify [fact and requirement] with a focused ordinary assertion. Fix the underlying cause in scope. Run the failing case again and relevant adjacent checks. Record before/after observed behavior and report unresolved impact.

## 11. Documentation generation

> Write at [SHA] for a judge using only the repository. Show exact startup and an exercised example first, then the actual architecture, interfaces, verification, security/load outcomes, specification changes, known limitations and harness plus log index. Validate commands, links and claims against evidence. Keep unsupported metrics out.

## 12. Clean-clone Docker verification

> Verify [candidate SHA] in a separate clone with fresh project resources using [DOCKER-ACCEPTANCE.md](DOCKER-ACCEPTANCE.md). Run exactly `docker compose up` from its root and observe the specified smoke workflow. Record version, SHA, expected/observed behavior, exit/failure evidence and scoped cleanup.

## 13. Final acceptance

> At [release SHA] audit [SUBMISSION-CHECKLIST.md](SUBMISSION-CHECKLIST.md) against evidence. Give PASS, FAIL or BLOCKED with exact gaps. Inspect log completeness and publication safety. Prepare the exact link/commit handoff for the contestant. Publication requires contestant authorization.

## 14. Emergency recovery

> Given [symptom, time left, exact worktree and last verified SHA], preserve changes and session history. Diagnose the smallest plausible cause from evidence and restore the fastest verified path. Keep working on independent tasks where possible. Give commands/results, remaining blocker, and the first next action.

## 15. Context checkpoint and successor

> Fill [CHECKPOINT-TEMPLATE.md](CHECKPOINT-TEMPLATE.md) with the exact SHA/status, spec revision, evidence and outstanding work. Export this session and record its location privately. The successor should inspect the actual tree and spec, reproduce the narrow check that matters, and take the writer role only after explicit handoff.
