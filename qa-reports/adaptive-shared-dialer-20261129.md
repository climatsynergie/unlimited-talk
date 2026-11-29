# Adaptive shared dialer: implementation and acceptance evidence

Date: 2026-11-29. Branch: `feature/adaptive-shared-dialer-20261129`.
Product and acceptance source: `8ab483a4e167ce90a017a6a22ba831cb63f2ca4d`.
No production configuration/data changes, deployment, main merge or real PSTN
calls were performed for this feature. The existing one-agent pilot allowlist
has not been broadened.

## Result and limits

Shared calling now supports conservative, campaign-wide adaptive power pacing.
It does not forecast a busy agent's release or treat a busy agent as available.

- Target: one to two pending attempts per free agent, within the **existing
  global 20-call account limit**, including manual/incoming occupancy and other
  campaigns. Twenty agents do not imply forty available call slots.
- Overdialling requires ten participating agents on the same campaign, at least
  three actually free agents, fifty settled observations and five measured
  human handoffs of at most two seconds. A solo pilot remains at 1:1.
- Rate estimation uses an upper Wilson bound over at most 200 recent attempts.
  The independent-answer overflow heuristic is limited to 0.5% per evaluated
  snapshot. This is **not a guaranteed abandonment rate**: answers can be
  correlated and availability can change after a call starts.
- A slow/unserved human answer disables overdialling for ten minutes. The
  indexed quality lookup covers the full window even after more than 200 newer
  attempts. Active slow handoffs also reduce pacing immediately.
- Due callbacks disable extra speculative credits. Their owner is protected
  from ordinary shared handoffs while their callback is outstanding.
- Final admission rechecks live roster, account occupancy and callback ownership
  under the existing canonical locks. Unknown creates retain capacity and are
  not retried. Pause trims only unassigned, unanswered work; terminal provider
  proof still releases calls. Existing 10-second wrap-up is preserved.
- New counters show actual preparation/ringing, analysis and agent availability.
  Shared presence refreshes every four seconds (the existing browser timer may
  add up to two seconds); ordinary reception keeps its ten-second interval.
  Missing/stale activity is shown as unverified, not fabricated progress.
- Failed/timed-out start requests are visible. The UI reads authoritative state
  after a failure instead of retrying an ambiguous start automatically.

## Answer timing and announcements

The shared path previously unconditionally inserted the existing recorded hold
greeting. The shared path now emits no `Say`/`Play` hold announcement because the
application has no verified, campaign-level express-consent evidence for it.
This change does not edit the separate legacy/individual screening path.

Shared screening is capped at 1,000 ms; uncertain/late results pass to an agent.
Only an early, explicit, cleanup-confirmed machine decision filters an answer.
This may pass more voicemail than the previous 3.5-second screening budget. VM
Hunter accuracy and actual answer-to-agent latency must be measured on real
calls; a one-second software budget does not guarantee a two-second real bridge.

An unassigned passed answer exceeding two seconds is recorded as
`abandoned_no_agent` and ended, without a minute-long queue or recorded ad. Its
history remains in the ledger. Monthly regulatory reporting and real customer
experience are not certified by this implementation or the probability model.

References checked during design:
[Genesys dialing modes](https://help.genesys.cloud/articles/dialing-modes/),
[NiCE pacing and shared agent distribution](https://help.nice-incontact.com/content/ACD/channels/personalconnection/proactivevoice/setupagentdialing.htm),
[CRTC definitions and Part IV section 2](https://crtc.gc.ca/eng/trules-reglest.htm).

## Executed checks

Every linked JSON receipt contains the exact executed command, timestamps,
source revision/diff digest, exit code and SHA-256 of its stdout/stderr log.
Some preceding receipts use earlier commits; the final changed areas were
re-executed after the callback-owner correction. No earlier failure was deleted.
Raw test output is retained byte-for-byte, including generated trailing
whitespace; source-format checks exclude these immutable evidence logs.

| Status | Executed command / scenario | Result and evidence |
|---|---|---|
| PASS | `python -m unittest discover -s /tests -p 'test_*.py' -v` in the network-disabled, read-only dependency container, with current source/tests/scripts mounted read-only | 407 tests, exit 0: [receipt](evidence/adaptive-pacing-unit-acceptance.json) |
| PASS | `npm run test:phone` in `frontend` | 188 tests, exit 0: [receipt](evidence/adaptive-pacing-phone-release.json) |
| PASS | `python3 -m unittest discover -s tests/host -p 'test_*.py' -v` | 47 tests, exit 0: [receipt](evidence/adaptive-pacing-host-boundaries.json) |
| PASS | `npm run --prefix frontend build` | TypeScript and Vite, exit 0: [receipt](evidence/adaptive-pacing-build-release.json) |
| PASS | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py server-dialer-runtime-integration.py` | Real HTTP/PG, signed handoff, three-agent baseline, no announcement, voicemail/INITIALSILENCE, recording, CRM, recovery and no-answer regression; exit 0: [receipt](evidence/adaptive-pacing-runtime-release.json) |
| PASS | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py server-dialer-pacing-integration.py` | Five concurrent planners, twenty unique attempts, dispatch recheck, manual occupancy, pause, quality cooldown including sample overflow, distinct recipients, callback owner, bounded unserved answer and telemetry authorization; exit 0: [receipt](evidence/adaptive-pacing-acceptance.json) |
| PASS | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py server-dialer-pool-integration.py` | PG18 expansion p0002→p0003 twice, business/journal checksums preserved, runtime privileges, destructive downgrade refused, frozen preceding e666b02 API started against expanded schema; exit 0: [receipt](evidence/adaptive-pacing-schema-release.json) |
| PASS | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py --browser` | Real Chromium/HTTPS/API/PG; visible start failure and recovery, live preparation counter, automatic media acceptance, qualification, appointment, pipeline update, hangup, reload/resume/pause; exit 0: [receipt](evidence/adaptive-pacing-browser-acceptance.json) |

The browser substitutes carrier signalling/media only. Auth, CSRF, business APIs
and PostgreSQL are real. The intentional 503 during the negative start test is
retained in browser observations. There were no uncaught JavaScript exceptions
or external media/network requests in the successful journey.

## Confirmed failures preserved and repaired

1. Prototype telemetry writes between candidates introduced a planner deadlock.
   Publication is now the final lock-taking operation; rejected savepoints
   release resources before another proposal. [FAIL](evidence/adaptive-pacing-runtime-initial.json),
   [PASS](evidence/adaptive-pacing-runtime-lock-order.json).
2. Unconditional shared hold greeting contradicted the new consent/timing
   requirement. Removed from shared hooks. [FAIL](evidence/adaptive-pacing-unconsented-announcement-before.json),
   [PASS](evidence/adaptive-pacing-runtime-release.json).
3. Shared counters initially waited on the ordinary ten-second heartbeat.
   A four-second shared-only heartbeat and regression test correct this.
   [FAIL](evidence/adaptive-pacing-browser-final.json),
   [PASS](evidence/adaptive-pacing-browser-acceptance.json).
4. An ordinary answer could take the agent intended for an outstanding due
   callback. Assignment now excludes those owners except for their own callback.
   [FAIL](evidence/adaptive-pacing-callback-owner-before.json),
   [PASS](evidence/adaptive-pacing-callback-owner-after.json).

The first frozen-runtime compatibility attempt failed because its relocated
static web directory was missing. The harness now copies immutable frontend
assets beside the unmodified preceding source before starting that API.
[Harness FAIL](evidence/adaptive-pacing-schema-final.json),
[PASS](evidence/adaptive-pacing-schema-release.json). This was not a database
compatibility defect.

## Migration and rollback

`p0003_pool_pacing` adds private telemetry plus campaign-history and answered-call
time indexes. It does not alter the main `0012_incoming_runtime` marker, rewrite
contacts/calls or delete history. An old runtime can ignore the new table. New
runtime without it falls back to progressive admission. Runtime role cannot
perform DDL or delete the telemetry evidence. Rollback means reverting code and
draining/pausing the shared worker, never downgrading away call history.

## Remaining acceptance and release decision

**NO-GO for unrestricted production overdialling; ready for a controlled release
and real acceptance pilot after protected CI/deployment.** No known failing
automated scenario remains in the checks listed above. This is not a claim of
zero defects, full compliance or guaranteed improvement in talk time.

| Status | Outstanding verification |
|---|---|
| BLOCKED — human/provider participation required | Real two-way audio, greeting-to-agent latency, VM Hunter accuracy under the shorter budget, recording playback and provider-side terminal cleanup |
| BLOCKED — explicit real-call authorization/setup required | Multiple real agents and authorized test destinations, including near-simultaneous answers and an agent going unavailable mid-ring |
| NOT TESTED | Sustained live 17–20-agent carrier load, costs per connected human, regional carrier variation, long-run waiting/abandonment rates |
| NOT TESTED | A fresh image vulnerability scan and the entire unrelated application suite for this unpublished branch; no dependency/base-image versions changed |
| NOT EXECUTED | Production migration, broadening the one-agent allowlist, merge to main, deployment or real calls |

Controlled acceptance sequence:

1. Use the protected same-revision release with idle-call guards. Keep the
   existing pilot scope until a real agent verifies headset, two-way audio,
   qualification, booking, recording and clean hangup on an authorized number.
2. Exercise several real agents in an isolated campaign with authorized targets.
   Confirm distinct recipients, callback ownership and pause without cutting
   existing conversations. Do not fabricate registered agents to satisfy pacing
   gates or replay/retry ambiguous creates.
3. Broaden only to the authorized real campaign group. Observe genuine 1:1
   calibration; permit the automatic multiplier only when its measured gates
   pass. Record median/P95 agent wait, answer-to-agent delay, human/unserved
   counts, machine errors and cost per human conversation.
4. Pause arrivals, disconnect a test receiver and simulate provider failure in
   isolation. Verify reduced admission, retained outcomes and no duplicate calls.
   Keep 1:1 if real handoff/quality evidence does not justify overdialling.
