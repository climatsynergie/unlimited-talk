# Pilot incident: reception verification and missed shared handoff

Observed live 2026-11-29 around 20:20 UTC. The pilot was paused by the user.
Two provider-bound attempts were already terminal when investigation began;
no call was initiated, terminated or redialled by the diagnostic commands.

## Confirmed cause

`GET /api/inbound/reception` and the outgoing session check failed with SQLSTATE
57014 after approximately 3,050 ms, waiting in the authenticated actor lock.
The shared planner held that same actor lock while discovering campaign
prospects, including while another progressive credit was already outstanding.
A signed human/uncertain-answer handoff uses SKIP LOCKED and could consequently
find no available agent even though the receiver was registered and ready.
The first attempted handoff ended as `abandoned_no_agent`.

The existing individual dialer disables transaction-local PostgreSQL JIT for
its queue selectors. The new shared path omitted that guard. A read-only probe
on the actual 15,843-contact campaign timed out (about 2,336 ms observed, with a
1,000 ms statement budget); the same first-page lookup with local JIT disabled
returned a candidate in approximately 56 ms. These are individual diagnostic
observations, not a general load benchmark. No contacts or call history were
modified by the probes.

The worker's deliberately single-connection pool also produced checkout timeouts
when parallel command/recovery threads queued behind the slow query. Finally,
a successful reception refresh did not clear its previous lookup-error message.

## Implemented repair

- Discover/materialise prospect proposals before acquiring the actor lock.
- Return before prospect discovery when all progressive credits are occupied.
- Retain short actor → campaign/contact → account → attempt admission, and
  recheck live eligibility/policy. Roll back rejected proposal savepoints so
  their actor/contact locks cannot survive into further discovery.
- Apply the existing transaction-local JIT guard to shared eligibility and queue
  discovery. Global/database settings and authorization timeouts are unchanged.
- Queue worker DB jobs before checkout, preserving its one-connection limit.
  Retrieve and log failed task exceptions instead of leaving them unobserved.
- Clear the stale reception lookup warning after a successful check, while
  preserving independent SDK/media errors.

## Executed evidence

| Status | Command/evidence | Exit |
|---|---|---|
| FAIL reproduced | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py server-dialer-runtime-integration.py` — real HTTP authentication during barrier-controlled slow discovery | [1](evidence/pool-live-auth-contention-before.json) |
| PASS repaired | Same command; verifies responsive authentication, no queue read without capacity, local JIT disabled, three-agent admission, handoff, recordings and recovery | [0](evidence/pool-live-auth-contention-final.json) |
| PASS | Backend unit suite, including one-connection worker queue test: 392 tests | [0, exact command](evidence/pool-live-backend-regressions.json) |
| PASS | `npm run test:phone` in frontend, including stale-warning/SDK-error separation: 182 tests | [0](evidence/pool-live-reception-controller.json) |
| PASS | `npm run --prefix frontend build` | [0](evidence/pool-live-web-build.json) |
| PASS | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py --browser` — real Chromium/API/PG shared qualification and appointment | [0](evidence/pool-live-browser-regression.json) |

The refresh test also reproduced a selected campaign whose start button remained
incorrectly disabled: display/action used the restored campaign but the disabled
condition used only the empty browser field. All three now use the same effective
campaign. The browser test reloads, verifies the retained campaign, starts the
receiver and pauses again: [FAIL before](evidence/pool-live-refresh-button-before.json),
[PASS after, exit 0](evidence/pool-live-refresh-button-after.json). An initial
attempt used an unsuitable exact label locator; its failed evidence is retained,
and the actual disabled-button failure was then reproduced with the correct
accessible combobox locator, without weakening the expected campaign or button
assertions.

## Protected deployment and live verification

Deployed revision: `e666b02ada0ed5bc9e1be24b50dcd77aa6b15088`.

- PASS: [Foundation CI](https://github.com/climatsynergie/unlimited-talk/actions/runs/46307455367),
  including browser/API/PostgreSQL incoming and shared journeys, populated-schema
  compatibility/rollback, database outage/recovery and exact-image publication.
- PASS: [VM Hunter Worker CI](https://github.com/climatsynergie/unlimited-talk/actions/runs/46307455372).
- PASS: [protected deployment](https://github.com/climatsynergie/unlimited-talk/actions/runs/46309804241).
  No source mount or manual image replacement was used.

Executed post-release commands (each exit 0):

```sh
python3 qa-reports/tools/verify_pool_release_ci.py e666b02ada0ed5bc9e1be24b50dcd77aa6b15088
python3 qa-reports/tools/verify_pool_deployment.py e666b02ada0ed5bc9e1be24b50dcd77aa6b15088
python3 qa-reports/tools/verify_pool_queue_latency.py e666b02ada0ed5bc9e1be24b50dcd77aa6b15088
```

Exact recorded commands, timestamps, exit codes and logs:
[CI](evidence/pool-live-correction-exact-ci.json),
[live deployment](evidence/pool-live-correction-live.json),
[read-only queue latency](evidence/pool-live-correction-queue-latency.json).

API, observer and shared worker all match the deployed revision and are healthy.
Calling is enabled; the pilot remains stopped until the user starts it. The
two existing attempt records remain intact. Both schemas and role privileges
are preserved; runtime connections were 7 against the unchanged limit of 14.
Unauthenticated reception/shared-session requests return 401 and login returns
200. The stopped monitoring/email services remain stopped.

On the deployed code, transaction-local JIT is off and the real campaign's next
candidate lookup completed in **35.6 ms** (eligibility 500.1 ms). This is a
single read-only diagnostic observation, not a concurrent production benchmark.
No test or verification command initiated a real call.

**NOT TESTED after deployment:** a fresh real human/audio pilot and multiple
real agents. The feature remains limited to the existing one-agent pilot;
automated carrier/SDK tests do not establish real audio quality. The user must
refresh the page, select CHIN LIST 514_REGION in shared mode and start the pilot
to perform that acceptance test.
