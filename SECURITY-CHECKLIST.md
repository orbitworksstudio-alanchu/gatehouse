# Defensive security and publication checks

## Application review after reveal

- Identify external inputs, privileged actions, persistence and sensitive data. Record each actual trust boundary and its control. Check authentication and authorization at the resource and action level when applicable.
- Validate inputs server-side, including structure, types, size, path rules and unsupported values. Review query parameterization, escaping at output boundaries, safe filesystem APIs and command invocation that avoids interpolated shell strings.
- Inspect authorization and validation in source. Verify expected rejection with ordinary synthetic validation and unauthorized-access cases through supported entry points. Keep findings focused on affected code, impact, remediation and non-exploit regression checks.
- Check transactions, invariants, retry semantics, request budgets, configured timeouts, resource cleanup and safe failure paths. Check production defaults, logging, CORS, and relevant session/cookie settings.
- Keep dependencies minimal and locked. Run the ecosystem's advisory command against the committed lockfile, record the tool and advisory data date, and prioritize applicable findings. Inspect base image advisories where tooling allows. Record scan failures or unavailable feeds.

## Before staging for public release

- Run `git status --short --ignored`, `git ls-files` and `git for-each-ref --format='%(refname)'`. Inspect staged and committed paths, including hidden harness files, generated output and any binaries.
- Run `gitleaks git --redact --log-opts="--all" .` and `gitleaks dir --redact .` on the release tree. Scan private export staging separately before promotion. An alternate scanner is acceptable if it covers current files and relevant Git history. Record exit status and manually inspect blind spots.
- Review filenames, Git history and staged docs/transcripts for environment files, credential material, debug dumps, personal identifiers, private repository metadata, absolute paths and unrelated project references. Check Git author metadata and use a verified public or GitHub no-reply identity.
- Check each public transcript against the private source and organizer policy. Verify no raw export or readiness note is staged by inspecting the proposed commit.
- If a credential was exposed, stop publication, preserve appropriate evidence privately and have the credential owner rotate it. Remove affected history through a scoped, authorized recovery and rescan the updated release commit.
