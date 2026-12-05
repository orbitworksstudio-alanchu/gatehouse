---
name: docker-acceptance
description: Build or verify HH-001's exact clean-clone Docker Compose startup after kickoff.
---

Use to design containers, diagnose startup or accept a release. Inputs are actual architecture, candidate SHA and Docker runtime. Before kickoff use only disposable generic tool checks. Read DOCKER-ACCEPTANCE.md.
- Select portable images and deterministic dependency installation. Automate service readiness, state initialization and any migrations. Review resource limits and avoid machine-specific bindings or preexisting state.
- Clone the committed candidate separately with fresh project resources. Run exactly docker compose up from the clone root and verify a mandatory workflow after service readiness. Compare SHA with the intended candidate.
- Diagnose the first relevant error from build/service evidence, confirm its cause and repeat the same clean-start procedure after a fix. Scope teardown to disposable resources.
- Return startup command, runtime/architecture, observed result and PASS, FAIL or BLOCKED. Disclose same-machine, warm-cache or other portability limits.
