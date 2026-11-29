# Shared dialer preparation — 2026-11-29

**Production release decision for the new shared dialer: NO-GO.**

The domain and PostgreSQL ledger are implemented. The originating worker,
authenticated pool controls, browser auto-accept/media integration, pool VM
observer adapter and CRM/reporting projection are not implemented. No production
route, service, campaign, provider setting, database or customer call was changed.
Do not deploy this branch expecting background calls to become operational.

This is a first development milestone, not completion of the requested calling
workflow or a fresh certification of the entire existing application.

Branch: `feature/server-dialer-pool-20261129`.
Base: `158c23799bf05e07573cf276107242d841eb068c`.
Implemented code: `7db5e82e402051368af4628348545616ce75d817`.
No push, merge or deployment performed.
Design, remaining integration work and real-call acceptance requirements:
[SERVER_DIALER.md](../SERVER_DIALER.md).

## Executed validation

Every evidence JSON below contains the actual command array, cwd, revision,
working diff SHA-256, exit code, timestamps and log hash. Local evidence lives in
the isolated worktree; it has not been published to GitHub.

| Status | Check | Executed command | Exit | Evidence |
| --- | --- | --- | --- | --- |
| PASS | Backend regressions: 381 tests, including 39 new pool-domain tests | `sudo -n docker run ... unlimited-talk-shift:qa python -m unittest discover -s /tests -p 'test_*.py' -v` (full arguments in JSON) | 0 | [command/metadata](evidence/server-pool-final-backend.json), [log](evidence/server-pool-final-backend.log) |
| PASS | Disposable PG18, migrations, concurrency, recovery, privileges and real existing HTTP API | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-shift:qa python3 tests/verify_server_dialer_pool.py` | 0 | [command/metadata](evidence/server-pool-final-ledger-api.json), [log](evidence/server-pool-final-ledger-api.log) |
| PASS | Existing browser/SDK controller unit tests: 177 | `npm run test:phone` (cwd `frontend`) | 0 | [command/metadata](evidence/server-pool-frontend-unit.json), [log](evidence/server-pool-frontend-unit.log) |
| PASS | TypeScript and frontend build | `npm run build` (cwd `frontend`) | 0 | [command/metadata](evidence/server-pool-frontend-build.json), [log](evidence/server-pool-frontend-build.log) |
| PASS | Real Chromium: 44 existing dialer/incoming/history tests, API/SDK mocked | `env UI_TEST_URL=http://127.0.0.1:18501 QA_EVIDENCE_MODE=pool-legacy npx playwright test autodialer.spec.ts incoming.spec.ts incoming-session.spec.ts call-history.spec.ts` (cwd `frontend`) | 0 | [command/metadata](evidence/server-pool-legacy-browser.json), [log](evidence/server-pool-legacy-browser.log), [browser results](evidence/browser-pool-legacy-results.json) |
| PASS | Existing host/deployment regressions: 41 | `python3 -m unittest discover -s tests/host -p 'test_*.py' -v` | 0 | [command/metadata](evidence/server-pool-host-regressions.json), [log](evidence/server-pool-host-regressions.log) |
| PASS | Whitespace validation | `git diff --check` | 0 | [command/metadata](evidence/server-pool-diff-check.json) |

The final backend/PG runs are pinned to clean code `7db5e82`. The frontend/host
checks were executed earlier in this branch; the checked frontend, host tools,
package lock and existing application routes were not changed by the later
pool-lock-order fix. This is source-mounted verification using a local dependency
image, not verification of a newly built/signed production image. GitHub CI was
extended to run the disposable PG proof but has not run for this unpushed branch.

Local dependency image ID: `sha256:8e4f68fdc90d9d06a4672478e3f9b022ca88dfc38d2dad4722b015ebdf8f76f0`.
Unchanged frontend tree: `4f87f98dada63a6b3bb16392b97a631b147533bf`.

## PostgreSQL / API proof scope

The harness creates a uniquely named internal-only Docker network and fresh
tmpfs PostgreSQL database, generates disposable credentials, migrates the real
existing schema and then the optional pool stream. It destroys only its own
project. No managed database or external telephony provider is reachable.

Executed assertions cover:

- Repeatable optional migration; existing business-table snapshots unchanged;
  main schema marker remains `0012_incoming_runtime`.
- Twenty concurrent reducers: exactly one durable originate command; nineteen
  stale revision writes rejected.
- Failed transaction rolls back both state and command; duplicate active target
  and duplicate active agent rejected by real unique indexes.
- Ambiguous create acknowledgement remains uncertain and is not requeued;
  disposing/recreating the database engine preserves recovery state.
- Six simultaneous command takes admit at most five originations in the rolling
  account window, and engine recreation does not reset that window. This tests
  command admission, not the timing of real requests sent to Twilio.
- Hangup priority over new-call work; stale commands cannot start an obsolete
  screen or bridge; actual shared account advisory-lock contention.
- Existing actor-then-account and contact-then-account locking reproduced across
  separate transactions without the pool holding the account while waiting on
  those earlier locks. This is not a complete HTTP manual/incoming/pool race test.
- Once assigned, actor/registration/assignment and bound leg cannot be rebound.
- Runtime DDL, migration-marker mutation, call deletion and event updates denied.
- Actual destructive Alembic downgrade refuses and preserves data/version markers.
  A full live-call drain/operational rollback is not yet implemented or tested.
- Real local Uvicorn `/health/ready` returns ready with optional tables installed;
  calling remains disabled; unauthenticated existing voice session returns 401;
  an unimplemented pool API route returns 404.

## Confirmed development defects and before/after evidence

These defects were found in the **new isolated implementation**, not in the
deployed application. Neither reached production.

| Severity | Defect | Root cause / fix | Reproduction evidence | After evidence |
| --- | --- | --- | --- | --- |
| HIGH | Hangup could wait behind new originations and their rate budget | FIFO outbox; prioritize hangup/reconciliation/bridge, retire stale commands and filter them during selection | [FAIL, exit 1](evidence/server-pool-priority-regression-before.json), [assertion](evidence/server-pool-priority-regression-before.log) | [PASS, exit 0](evidence/server-pool-priority-regression-after.json), final PG proof |
| HIGH | New agent assignment could block an existing manual caller through inverted locking | Account lock preceded FK actor/contact validation; acquire actor, campaign and contact locks before account/attempt | [FAIL, exit 1](evidence/server-pool-lock-order-before.json), [SQLSTATE 55P03 / assertion](evidence/server-pool-lock-order-before.log) | [PASS, exit 0](evidence/server-pool-lock-order-after.json), final PG proof adds contact-order check |

The first exploratory priority reproduction was run before new files were
tracked, so its recorder's Git diff hash does not cover those untracked files.
Its executed command/failure log is retained; the final clean-commit proofs are
the authoritative source-bound results. No failed assertion was removed.

## Failures and residual test limitations

- **FAIL, intermittent setup:** the first added real-HTTP readiness probe did not
  become ready within its startup polling window. See [command/exit 1](evidence/server-pool-api-postgres-final.json)
  and [failure log](evidence/server-pool-api-postgres-final.log). Subsequent runs
  passed with the same readiness assertions/window; diagnostic logging was added,
  not a timeout extension or a weakened assertion. Root cause of the first
  startup timing failure is unconfirmed. Keep as a test-reliability residual risk,
  rather than claiming it was fixed by a passing rerun.
- **BLOCKED, recorder invocation only:** options were initially passed after the
  remainder argument and no test process started (exit 127). [Evidence](evidence/server-pool-postgres.json).
  The corrected invocation executed the proof. An initial `npm run preview`
  launcher also failed because no such package script exists; Chromium then used
  the actual Vite binary with a loopback-only preview. These are setup mistakes,
  not application defects or passed tests.
- Line/branch coverage percentage was **NOT TESTED**. The 39 new unit tests cover
  dispatch ambiguity, idempotent/reordered events, terminal leg ordering,
  classification/cleanup/deadline rules, ready/booking/after-call eligibility,
  callback owner selection and account/overlapping-campaign capacity.
- Native dependency scans and a new deployable image build were **NOT TESTED**
  for this milestone. No application dependency or base-image pin changed.

## Remaining activation blockers

| Status | Blocker | Required evidence |
| --- | --- | --- |
| NOT TESTED / not implemented | Real originating worker and authenticated/replay-safe pool hooks | Signed fake-provider API integration, ambiguous create/redirect recovery, wrong-account and duplicate callback denial |
| NOT TESTED / not implemented | Single registered browser receiver, explicit readiness, auto-accept, correct client qualification context | Pool UI → authenticated API → database → mocked provider/SDK → refreshed UI in Chromium |
| NOT TESTED / not implemented | Joint manual/incoming/pool occupancy, campaign/number/retry/DNC rules and owner-specific callback scheduling | Cross-path API concurrency with pause, incoming arrival, no agents and two simultaneous human answers |
| NOT TESTED / not implemented | Pool VM observer and shared legacy/pool analysis quota, rate and cleanup | Account-wide capacity/restart/cleanup regressions and exact callee-only audio contract |
| NOT TESTED / not implemented | Recordings, actual talk-time metrics, conversations and appointment/qualification projection for reversed leg roles | Stereo archive and CRM/reporting integration tests without fabricated users or inbound rows |
| BLOCKED for acceptance | Real greeting detection, silent human, two-way audio, answer-to-agent delay and concurrency | Authorized human/voicemail test destinations and participating agents, after adapters exist |
| NOT TESTED / not implemented | Disable/drain rollback and managed-role connection-budget guard | Simulated interruption/restart and rollback while callbacks/uncertainty remain correctly served |
| NOT TESTED | Signed release artifacts / protected deployment | CI on the final branch and reviewed release procedure after all earlier gates pass |

VM Hunter's advertised analysis timing and the short experimental domain
deadline may conflict: a short fail-open deadline may pass many voicemails; a
long wait may delay humans. No efficiency, classifier-accuracy or regulatory
compliance claim is supported yet. The design records the primary references
and real-call timing acceptance requirement.

**Conclusion:** the first isolated development milestone has executed evidence.
The new shared dialer is not ready to activate. No real PSTN call was initiated,
and the current application has not been deployed or modified by this work.
