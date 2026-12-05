# Independent acceptance

This standard-library Python 3.9+ suite runs 75 black-box HTTP cases against a disposable Gatehouse instance. It was written independently from the organizer specifications. The [financial oracle](oracle.py) uses integer arithmetic and includes 13 worked examples.

From the repository root, use Docker Compose with `!override` support (2.24.4 or later). The dedicated project binds to `127.0.0.1:18080` and uses a five-second order hold. Use a project name reserved for this run.

```sh
docker compose -p gatehouse-a14 -f docker-compose.yml -f acceptance/a14-compose.override.yml up -d --build --wait
curl -fsS http://127.0.0.1:18080/api/health
python3 -I acceptance/oracle.py
A14_HOLD_SECONDS=5 python3 -I acceptance/a14_acceptance.py --base http://127.0.0.1:18080 --mode quick --json /tmp/gatehouse-a14-quick.json
A14_HOLD_SECONDS=5 python3 -I acceptance/a14_acceptance.py --base http://127.0.0.1:18080 --mode full --json /tmp/gatehouse-a14-full.json
docker compose -p gatehouse-a14 -f docker-compose.yml -f acceptance/a14-compose.override.yml down -v
```

Quick mode runs 32 cases. Complete mode runs 75. To include the signed transfer-webhook body case (B04-16), also set `A14_RECEIVER_BIND=0.0.0.0:9099` and `A14_RECEIVER_URL=http://host.lima.internal:9099/hook` on the complete command when using Colima. On other runtimes use a host address reachable from the API container and set that exact host in the acceptance override's `WEBHOOK_ALLOWED_HOSTS`. The receiver uses synthetic tickets and exists only during the test.

Each case reports PASS, FAIL, INTERP (review the failure against an interpretation in [DECISIONS.md](../DECISIONS.md)), or SKIP (missing runtime precondition). The runner exits with 1 for a FAIL and 2 for an unreachable or unhealthy API. Review the JSON case counts as well as the exit code. Use `--list` to list cases, `--case P01` to run a specific case or `--only B03` to select a group. Cases create their own synthetic users, organizations and events. The fixtures use a future event date in September 2027. The final command removes the project's disposable volumes.

[A16 engineering results](../docs/engineering-log.md#a16--final-release-verification)
