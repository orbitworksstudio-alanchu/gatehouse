---
name: judge-documentation
description: Write and verify HH-001 judge-facing documentation from observed application evidence.
---

Use after a working slice or before release. Inputs are current SHA, contracts, coverage, observed security/performance results, logs and requirement changes. Start from README-TEMPLATE.md.
- Lead with the exact startup command and a verified workflow. Explain boundaries with a compact diagram or prose. Include actual API or UI examples, design rationale and testing commands.
- Map requirements to evidence, describe applied security controls, performance workload and actual numbers, and state limitations. Summarize surprise change and preserved behavior. Link harness and approved session logs.
- Prepare a short judge demo from a tested sequence that includes one key architectural decision and the relevant evidence.
- Check links, literal commands, sample outputs and claims against the exact candidate. Label unrun checks or unavailable measurements explicitly. Finish when a judge can start, use and verify it.
