# Gatehouse development harness

The founder authorizes one writer per assignment and controls acceptance, organizer contact and publication. A01 used one Codex session at the competition root, with `gpt-6.2-sol` at high effort as recorded in native turn metadata. Docker acceptance runs locally against the competition Colima profile. This repository starts with fresh Git history. A02–A04 used single Codex writers. A05 was the first Claude Code writer (`claude-opus-5-5`, selected through `/model`), using the same skills through `.claude/skills/` links.

## Reused material

The permitted generic harness came from snapshot `449c92f`. It includes agent instructions, skill bodies, portable Claude skill links, prompt templates and workflow documentation. Canonical skill bodies live at `.agents/skills/<name>/SKILL.md`. Relative directory symlinks under `.claude/skills/` point to those bodies. [SKILLS-INDEX.md](SKILLS-INDEX.md) maps the procedures and [PROMPTS.md](PROMPTS.md) contains reusable briefs. The [quickstart](QUICKSTART.md) is the generic pre-event checklist. The current assignment governs project scope and timing.

A01 used spec intake (A01–A06), feature implementation (B01, B02, B06), Docker acceptance (G01–G07), test planning (C01, C03, C05) and competition operations (J01, J05, J06).

## Evidence workflow

1. Preserve each supplied assignment or organizer revision verbatim in ignored local storage. Trace active clauses to executable checks.
2. Build in the competition repository. Verify the committed candidate from a separate clean clone with an isolated Compose project and fresh volumes.
3. Keep the native conversation and its private evidence index outside Git. Retain originals and review any proposed submission copy under [LOGGING.md](LOGGING.md) and [SUBMISSION-CHECKLIST.md](SUBMISSION-CHECKLIST.md).
4. Tie test evidence to the checked commit and record outstanding checks. Keep the repository private until the founder authorizes publication.
