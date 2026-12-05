# Gatehouse development harness

The contestant directed OpenAI Codex and Claude Code through a reusable harness prepared before the December 5, 2026 reveal. That preparation supplied agent instructions, skills, prompts and checklists. Gatehouse-specific work began after the reveal. The first commit in this repository is `c15ac25` at 11:05:46 EST.

## Harness files

| Files | Purpose |
| --- | --- |
| [AGENTS.md](AGENTS.md) and [CLAUDE.md](CLAUDE.md) | Agent entry points and the single-writer rule |
| [Canonical skill directories](.agents/skills) and [Claude skill links](.claude/skills) | Skill bodies at `.agents/skills/<name>/SKILL.md` and relative symlinks used by Claude Code |
| [SKILLS-INDEX.md](SKILLS-INDEX.md) and [PROMPTS.md](PROMPTS.md) | Skill selection and reusable assignment briefs |
| [QUICKSTART.md](QUICKSTART.md) and [PLAYBOOK.md](PLAYBOOK.md) | Kickoff, implementation, organizer changes and recovery |
| [CHECKPOINT-TEMPLATE.md](CHECKPOINT-TEMPLATE.md), [LOGGING.md](LOGGING.md) and [USAGE-POLICY.md](USAGE-POLICY.md) | Handoffs, evidence capture and session continuity |
| [TEST-STRATEGY.md](TEST-STRATEGY.md), [DOCKER-ACCEPTANCE.md](DOCKER-ACCEPTANCE.md) and [SECURITY-CHECKLIST.md](SECURITY-CHECKLIST.md) | Functional, runtime and defensive review procedures |
| [README-TEMPLATE.md](README-TEMPLATE.md) and [SUBMISSION-CHECKLIST.md](SUBMISSION-CHECKLIST.md) | Judge documentation and release verification |

The ten skill families map 72 procedure capabilities. They cover spec intake, feature implementation, test planning, security review, load testing, requirement changes, Docker acceptance, independent acceptance, judge documentation and competition operations.

## How the contestant used it

The contestant used three human-directed strategic conversations. **MASTERBLUEPRINT** coordinated the implementation sequence and assignment briefs. **MODELREASONING** helped select agents and effort levels as work and usage limits changed. **ACCEPTANCE** reviewed checkpoints and evidence before subsequent assignments. The contestant carried instructions, checkpoints and decisions between conversations, assigned the single writer and controlled publication.

The first-pass protocol was to inspect the current revision and active requirement, implement the slice, challenge it with boundary and concurrency checks, resolve defects, run the regression suite, verify a pinned clean clone, then record and integrate the result. The [requirements matrix](docs/REQUIREMENTS.md) links those requirements to code and tests. The [engineering log](docs/engineering-log.md) records executed checks, tested commits and remaining gaps. The [development roles](roles.md#development-responsibilities) identify the writer and verification roles.

## Adaptation during the event

- **Original specification.** A01–A06 built the shared runtime and the identity, event, ordering, finance and attendee workflows in slices. A08 completed webhook delivery. Changes were verified through Compose and kept the runtime contract intact. The A12 review found admission failures during bursts. A12.1 introduced bounded queues and measured the corrected behavior. [A12.1 evidence](docs/engineering-log.md#a121--final-corrections)
- **Addendum A.** A07 consolidated nested-team access in one shared scope layer. A08 used that layer for team-scoped webhooks. The requirements review covered existing event, order and finance routes as well as the new team endpoints. [Team authorization decision](DECISIONS.md#d16--teams-and-hierarchical-authorization-a07-addendum-a)
- **Addendum B.** A13 kept the verified pre-addendum runtime at `105750d` with its documentation at `ee5a788`, then integrated additive migrations and tested pricing, promos, seats and transfers on a separate branch. The A13 application snapshot was `181d01e`. [A13 evidence](docs/engineering-log.md#a13--addendum-b)
- **Independent preparation and final integration.** In parallel, Claude Code prepared the A14 black-box suite and independent financial oracle, and the A15 architecture, judge guide and release proposals, outside the application checkout. Codex took the A16 writer role, reproduced and corrected the promo validation precedence finding, executed the prepared suite on the pinned release candidate, reran regression and performance measurements, and integrated the reviewed release documentation. [A16 evidence](docs/engineering-log.md#a16--final-release-verification)

Private session records follow the capture and review process in [LOGGING.md](LOGGING.md). The public repository contains the harness, reproducible tests, decisions and measured engineering evidence.
