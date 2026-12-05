---
name: spec-intake
description: Capture a revealed HH-001 specification and turn its exact wording into acceptance checks.
---

Use at kickoff or when the current spec source is disputed. Inputs are the organizer text, source/time and any confirmed clarifications.
- Save a verbatim private snapshot, keeping source and timestamp. Record release permission independently. If text is missing or kickoff has not occurred, stop intake, report what is missing and leave application code untouched.
- Give mandatory clauses stable IDs. Retain their wording or a source locator. Identify dependencies and deduplicate only when wording is equivalent. Track optional clauses and assumptions separately.
- Turn each ID into externally observable given/when/then conditions with expected outcomes, including explicit failure behavior. Ask the contestant targeted questions for conflicts, missing semantics or incompatible clauses. Keep provisional assumptions visible and continue unaffected work.
- Choose the smallest architecture that satisfies the observed contracts, trust boundaries, state, load and deadline. Record the high-risk dependencies and order mandatory work around the shortest testable end-to-end slice.
- Finish with a spec snapshot, matrix and first slice. Verify every mandatory clause has a row or a recorded ambiguity and every inference has a label.
