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

Repair is not considered live until the protected release and post-deployment
verification are recorded. A real human/audio pilot test remains required.
