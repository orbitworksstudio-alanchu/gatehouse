# December 5 execution plan

All times are EST. Shift earlier phases as needed when organizers announce the actual reveal. Protect the release window and apply the surprise-requirement procedure at the moment of announcement.

| Time | Finish with |
| --- | --- |
| Before reveal | Local CLIs, usage, GitHub, Compose, log path and private workspace checked |
| 10:45–11:05 AM | Verbatim spec, requirement IDs, acceptance cases, focused questions and architecture decision |
| 11:05 AM–12:15 PM | Working vertical slice, first regression tests, basic README and exact Compose startup |
| 12:15–2:30 PM | Remaining mandatory slices in order of dependency and risk, with scoped commits and tests |
| 2:30–4:10 PM | Integration and regression matrix, read-only review if approved, security and concurrency fixes |
| 4:10–5:15 PM | Resolve high-priority findings, finish mandatory change adaptation, run bounded workloads and record actual results |
| 5:15–5:50 PM | Judge README, coverage, known limitations, current log exports and first independent clean-clone run |
| 5:50–6:15 PM | Release candidate freeze, history/log inspection, rerun clean-clone smoke against final commit |
| 6:15–6:30 PM | Founder authorizes publication, verify anonymous access and correct default-branch SHA, submit and save receipt |
| 6:30–7:00 PM | Verify receipt, recover only for confirmed material submission or startup failures |

## When organizers publish changes

Save verbatim wording and time. Commit or identify the last verified base. Mark new, modified and superseded IDs, and assess blast radius across interfaces, persistence, startup, tests and docs. Reproduce the affected normal contract with new acceptance cases, preserve still-required behavior and implement the smallest coherent change. Rerun new tests, old contract regressions and Compose smoke, then update evidence and README. Reallocate optional work before eroding the release window.

## Emergency recovery

- **Agent limit or lost context.** Export the current session first if possible. Write the exact SHA, diff state, spec revision, completed requirements, tests, blocker and next action. Give the next authorized writer the checkpoint in a fresh competition session. If both routes are exhausted, continue manually from the latest verified commit.
- **Network loss.** Keep developing and committing locally with available assets. Record offline checks and exact remaining actions. Confirm any offline submission exception with the organizer. Use the authorized device path when connectivity returns.
- **Broken build.** Stop feature edits. Capture the first useful error and isolate the smallest changed path. Run the last verified commit in a separate temporary clone if helpful. Preserve current work. Correct or revert only the scoped change, then rerun the gate.
- **Local runtime or port conflict.** Inspect Compose service status and logs for the competition project. Identify the conflicting listener. Avoid stopping unrelated services. Use the documented application defaults when testing the candidate in a clean environment.
- **Log loss or secret exposure.** Pause publication. Preserve original evidence privately. Rotate any exposed credentials through their owner and follow the publication procedure in [LOGGING.md](LOGGING.md).
- **Running out of time.** Freeze optional work. Prioritize exact startup, required behavior, inability to score from missing evidence, and honest disclosure of residual gaps.
