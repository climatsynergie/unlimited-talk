# Shared progressive dialer — implementation and pilot release

Date: 2026-11-29. Supersedes the incomplete-runtime status in the earlier
`server-dialer-pool-20261129.md` milestone; its failures/evidence are retained.

Implemented: background PSTN origination, shared progressive capacity, actual
session/registration/campaign eligibility, longest-idle human handoff, approved
French greeting and existing VM Hunter private media protocol, contact context,
qualification/appointments, recording callback/archive integration, shared/manual/
incoming occupancy, 30-minute bound, ten-second after-call wait, explicit
pause/resume/stop/hangup, reporting actions/live modes and durable recovery.

First live admission is scoped to Oumayma agent, with explicit start in the UI.
Other agents retain their existing mode. No real call is created by release or
verification commands. Live carrier media remains a human acceptance test.

## Executed results

Each linked JSON contains the exact command, timestamps, source revision/diff
hash, actual exit code and log SHA256. All commands below exited **0**.

| Status | Executed command (from repository root) | Evidence |
|---|---|---|
| PASS | `sudo -n docker run --rm --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=32m --cap-drop ALL --security-opt no-new-privileges --memory 384m -v "$PWD/backend/app:/app/app:ro" -v "$PWD/tests:/tests:ro" -v "$PWD/scripts:/scripts:ro" unlimited-talk-pool:qa python -m unittest discover -s /tests -p 'test_*.py' -v` — 391 tests | [command/log metadata](evidence/pool-runtime-unit-final.json) |
| PASS | `python3 -m unittest discover -s tests/host -p 'test_*.py' -v` — 45 tests | [metadata](evidence/pool-runtime-host-release.json) |
| PASS | `npm run test:phone` in `frontend/` — 180 tests | [metadata](evidence/pool-runtime-controller-release-corrected.json) |
| PASS | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-shift:qa python3 tests/verify_server_dialer_pool.py` — real PG18 optional schema, 20 reducers, CAS/outbox/rollback/permissions and old HTTP compatibility | [metadata](evidence/pool-runtime-schema-release.json) |
| PASS | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py server-dialer-runtime-integration.py` — real HTTP/PG, three concurrent agents and signed synthetic carrier events | [metadata](evidence/pool-runtime-failure-recovery-http.json) |
| PASS | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py --browser` — one real Chromium → HTTP → PostgreSQL qualification/appointment flow; only SDK/carrier mocked | [metadata](evidence/pool-runtime-browser-release.json), [screenshot](evidence/pool-real-booking.png) |
| PASS | `npm run --prefix frontend build` | [metadata](evidence/pool-runtime-web-release-build.json) |
| PASS | `npm run --prefix frontend format:check` | [metadata](evidence/pool-runtime-web-format.json) |
| PASS | Built independent observer image and ran 391 backend tests inside it | [build](evidence/pool-runtime-build-observer.json), [tests](evidence/pool-observer-unit-release.json) |

The HTTP proof verifies verified voicemail never creates an agent conversation,
INITIALSILENCE passes to an agent, wrong-session/child/unsigned requests fail,
parent-first termination retains the slot, contact/recording context is correct,
pause preserves live media, resumed calls and durable hangup work. Actual worker
exception paths prove refused/preconnect/no-answer outcomes do not pause agents,
ambiguous create is never retried, and expired reservations release their unique
slot while keeping their audit history. Reporting recognises shared readiness.

## Confirmed failures and corrections

- Initial concurrent planner locked the complete free-agent roster, admitting
  only one of three plans. Select/lock one agent with `LIMIT 1 SKIP LOCKED`;
  the reproduced real HTTP concurrency proof now admits exactly three.
- Exact revision matching incorrectly retired a still-valid screen/bridge
  command after a benign callback. Validate effect semantics against live state.
- An expired unconsumed legacy reservation could strand the actor unique slot.
  Expire it under the actor lock, preserving its event and original expiry time.
- Worker recovery awaited up to twenty provider reads serially. It now uses four
  bounded concurrent recovery tasks, independent of new admission.
- Initial browser laboratory origin/bind/internal-network configuration failed;
  the isolated gateway now owns the ingress network. Original failed logs remain.
- A test runner invocation used the wrong cwd (npm package not found). The
  corrected execution records 180 passed tests; the failed run is retained.
- Full-lab startup first lacked synthetic secrets. Missing-only bootstrap was
  executed for this worktree, without replacing any initialized secret.

- Deployment template parser counted nested `depends_on.api` keys as duplicate
  API services. The host dry run caught it before restarting the application.
  Anchored top-level service counting fixes it: [reproduced failure](evidence/pool-runtime-template-nested-before.json),
  [all 45 host tests pass](evidence/pool-runtime-template-nested-after.json).

- A final activation restart could otherwise occur after normal call admission
  was reopened. The shared release now reuses the deployer’s double idle check,
  closes admission throughout media/scheduler/API restarts and rollback, and
  restores calling last. [46 host tests, including successful activation and
  failed-start rollback ordering, pass](evidence/pool-runtime-admission-through-restarts.json).

- The broad local browser run on a reused laboratory recorded **120 PASS, 6
  FAIL, 4 SKIPPED**. Two calendar/callback scenarios selected an empty campaign
  left by the earlier missing-bucket run; these require the clean CI database.
  Four receiver-recovery tests had incomplete SDK doubles without the installed
  SDK’s `AudioHelper.incoming()` method. The real SDK contract was verified,
  the doubles were completed without removing assertions, and all seven focused
  incoming browser scenarios now pass: [focused browser evidence](evidence/pool-runtime-incoming-browser-sound-contract.json).
  [181 controller/installed-SDK tests pass](evidence/pool-runtime-sdk-sound-final.json).
  The broad failed run is retained in [metadata](evidence/pool-runtime-legacy-browser-prepared.json).

- The first real installation correctly refused shared activation when its TLS
  probe failed, then restored normal calling. Linux `iptables -S` expands the
  implicit TCP match to `-m tcp`; the refresh comparison deleted its own HTTPS
  ACCEPT rule. [Regression reproduces the failure](evidence/pool-runtime-egress-normalization-before.json).
  Keeping the canonical explicit match fixes it; [47 host tests pass](evidence/pool-runtime-egress-normalization-after.json).
  [Actual certificate-verified TLS to Twilio from the private scheduler passes](evidence/pool-runtime-real-twilio-tls.json),
  with zero calls created. Only root release tooling changed; the already tested
  API/media application images retain revision `1b4af137ee2abb87b105876e70e95c07fad1ca83`.
- The two reused-laboratory calendar/callback failures are resolved with clean
  fixture isolation: [all eight real identity/import/campaign/calendar/callback/
  export browser scenarios pass](evidence/pool-runtime-clean-identity-browser.json).
- Exact-main application and observer CI/publication both passed: [receipt and
  executed job/step conclusions](evidence/pool-runtime-exact-main-ci.json).

## Release controls

Only immutable attested exact-main images with successful Foundation and observer
CI may be installed. Both artifacts are built on every main push, avoiding a
new API SHA paired with an unavailable observer SHA. Active calls and dialers
block deployment. Optional p0001/p0002 migrations are additive and keep the main
marker `0012_incoming_runtime`; destructive downgrade is intentionally refused.

The runtime role has no DDL/superuser/create-role privileges. The planned pool
allocation is twelve bounded connections, with the role set to fourteen only
after checking managed-server capacity, leaving two operational slots. Scheduler
has a private static container address, no public port, minimal existing secrets,
read-only/nonroot execution and Twilio-only refreshed HTTPS egress. A certificate-
verified TLS handshake checks connectivity without authenticating or calling.

Revision/heartbeat gating withholds the shared button unless matching API,
scheduler and observer are operational. Normal individual/manual/incoming
calling remains available if the optional shared runtime fails. No monitoring or
email job previously stopped by the user is restarted.

## Live acceptance and residual limits

| Status | Required test |
|---|---|
| NOT EXECUTED | Real human answer: no PSTN ringing in agent headset; two-way audio, correct contact and intelligible greeting |
| NOT EXECUTED | Real voicemail/no answer: skipped without changing agent readiness; uncertain/silent human is passed |
| NOT EXECUTED | Two or more real agents: first eligible idle campaign agent, no duplicate assignment/audio |
| NOT EXECUTED | Real microphone/network interruption, reconnection and provider-side hangup |
| NOT EXECUTED | Actual answer-to-agent/first-audio latency and customer-abandonment measurement |
| NOT EXECUTED | New independent dependency/native vulnerability scan (dependencies/base pins unchanged) |
| BLOCKED pending human test | Broad rollout to all agents; controlled pilot first |

An ambiguous REST create without any callback/resource SID deliberately keeps a
capacity credit and needs operator review; a blind retry could call a customer
twice. Automated proofs do not establish live detection accuracy, carrier audio,
maximum real-agent capacity, or regulatory compliance. The 3.5-second analysis
budget and greeting need timing/acceptance review before general activation.

Disposition before deployment: **GO for guarded single-agent acceptance only**
after exact-source CI and host readiness verification; **NO-GO for broad rollout**
until the listed real-call acceptance checks pass. Deployment outcome is recorded
separately after installation; this document does not claim deployment happened.
