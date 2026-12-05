# Docker Compose acceptance

After kickoff, choose a portable image and create the actual Docker and Compose configuration for the revealed application. The judge's starting command from the repository root is exactly `docker compose up`.

1. Build the first vertical slice with versioned dependencies and a lockfile. Keep all required configuration, schema/migration initialization and readiness automated. Use safe working defaults and a port documented by the README.
2. Remove reliance on developer environment files, host paths, preexisting volumes, manual initialization, privileged mounts or a particular CPU architecture. Document required standard Docker capabilities and the actual supported runtime.
3. Commit the exact candidate and make a separate, newly created clone outside the working repository. For a local fast check use `git clone --no-local <source> <new-path>`. In that clone, check `git status --porcelain` and `git rev-parse HEAD`. Use a unique clone basename, freshly scoped Compose project and empty volumes. Inspect inherited environment and working directory for development-only state.
4. Run `docker compose config --quiet` as a diagnostic. From the clean clone root run `docker compose up` in a terminal with no extra flags, environment file, prior build command or manual setup. In another terminal run `docker compose ps` and the README smoke procedure. Require the actual ready response and a meaningful expected result. When feasible repeat with a fresh image cache or another architecture. Record what was actually tested.
5. Capture SHA, architecture, Compose and engine versions, exact startup, startup timing where measured, runtime logs without secret values and the smoke observations. Exercise restart or persistence only when it follows from the spec.
6. Shut down only the disposable clone's resources. Use `docker compose down --volumes` after verifying project identity and confirming its volumes are throwaway. Preserve the candidate clone evidence privately.

If startup fails, read the first relevant build or service error and inspect build context, image platform, port conflicts, dependency readiness, permissions and migration startup. Correct the cause and repeat the exact clean-clone check. A host fixture smoke supports tooling readiness only. Final application acceptance requires the actual repository.
