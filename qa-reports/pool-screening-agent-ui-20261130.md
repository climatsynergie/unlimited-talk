# Shared screening timing and agent workstation simplification

## Scope and observed cause

The authorized Oumayma/CHIN LIST pilot on 2026-11-29 created two simultaneous
attempts, connected one at a time, cancelled the spare and resumed after call
completion. It also passed two machine results to the agent: a strict MACHINE
result at about 3.727 seconds after answer, and an ambiguous MAXWORD result at
about 2.839 seconds. The runtime deadline was one second. Identity audit recorded
pool.start at 23:38:16 UTC and pool.stop at 23:39:56 UTC; no pool.pause was recorded
in that window. This is evidence for that pilot only, not all agents or shifts.

## Changes

- Shared screening allows up to 4,000 ms. An early human or uncertain result is
  assigned immediately. No result or a late result passes to an agent. Only an
  explicit MACHINE/MACHINE_BEEP verdict with confirmed stream cleanup filters
  a call. INITIALSILENCE, MAXWORD, CALLGUARD and failed/unknown analysis continue
  to pass; increasing the deadline cannot eliminate those voicemails safely.
- The bounded two-second no-agent window begins at the durable ASSIGN event,
  after classification. Previously it was counted from answer and would end a
  slow classified call before an available agent could take it. The existing
  ledger event provides the clock without changing any persisted schema.
- The agent workspace presents a campaign selector, a short status and clear
  Démarrer/Reprendre, Attendre and Arrêter actions. Mode selection is collapsed
  under Options d’appel. Green/blue states and consistent spacing replace the
  explanatory paragraphs and campaign-wide analysis counters. Explicit errors,
  reconnection controls and the ten-second wrap-up stay visible. Quality
  warnings remain in an administrator-only disclosure and in server telemetry.
- The sticky bar displays the campaign and concise controls. Manual dialing
  remains available with a short country-code hint and recording/duration text.
  Qualification, bookings, recordings and reception controls are retained.

No new dependency, provider credential, database migration, phone number or
agent membership is introduced. The global account cap stays at 20, default
shared admission remains two attempts per free actor, and the pilot allowlist
stays restricted to the same one actor. No live PSTN call is initiated by QA.

## Executed evidence

Every JSON receipt links its exact command, exit code and immutable raw log.

| Status | Executed command / check | Evidence |
| --- | --- | --- |
| FAIL before, exit 1 | Six new timing regressions: three expose the short deadline and premature post-classification expiry | [Before receipt](evidence/pool-screen-timing-before.json) |
| PASS after, exit 0 | Same six timing regressions, including the actual 3.727-second machine case | [Focused receipt](evidence/pool-screen-timing-after.json) |
| FAIL intermediate, exit 1 | Full backend suite: preceding test asserted the intentionally replaced 1,000 ms runtime policy | [Preserved intermediate failure](evidence/pool-screen-backend.json) |
| PASS, exit 0 | `python -m unittest discover -s /tests -p 'test_*.py' -v`, network-disabled dependency container, current source mounted read-only: 426 tests | [Full backend receipt](evidence/pool-screen-backend-final.json) |
| PASS, exit 0 | `npm --prefix frontend run test:phone`: 188 tests | [Phone and incoming-controller receipt](evidence/pool-screen-phone-ui.json) |
| PASS, exit 0 | `npm --prefix frontend run build` | [Final build receipt](evidence/pool-screen-web-final.json) |
| PASS, exit 0 | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py server-dialer-two-line-integration.py`: actual isolated PG, HTTP and signed callbacks, delayed MACHINE at 3.5 s and HUMAN at 3.2 s | [Solo integration receipt](evidence/pool-screen-solo-integration.json) |
| PASS, exit 0 | Same wrapper with `server-dialer-runtime-integration.py`: three-agent ownership, signed callbacks, refusal/no-answer/uncertain-create recovery | [Runtime integration receipt](evidence/pool-screen-runtime-integration.json) |
| FAIL then PASS, exits 1 then 0 | Same wrapper with `server-dialer-pacing-integration.py`: retained adaptive policy, 20-call cap, callback ownership and three simultaneous human handoffs; no-agent expiry uses an actual two-second post-decision wait | [Before](evidence/pool-screen-adaptive-before.json), [after](evidence/pool-screen-adaptive-after.json) |
| PASS, exit 0 | Same wrapper with `--browser`: actual Chromium/HTTPS/API/PG, two pending attempts, start failure/retry, auto-accept, qualification, booking, hangup, pause, refresh and resume; 390px and desktop checks | [Final browser receipt](evidence/pool-screen-browser-final.json) |

Deployment receipts and source SHA are added after completion. The obsolete one-second assertion was updated to the requested
four-second contract; its after-deadline fail-open assertion remains. The new
regression explicitly rejects both a result after four seconds and unsafe
MAXWORD/INITIALSILENCE filtering. The retained adaptive fixture had backdated
the fake answer and reducer time without backdating the actual database ASSIGN
event. Its first run failed the no-agent hangup assertion. It now waits a real
2.05 seconds after the event; the same hangup/no-announcement/outcome assertions
pass, without modifying production behavior or weakening the deadline.
No failing test was removed.

## Important acceptance limits

- NOT TESTED by local fixtures: real two-way headset audio, provider delivery
  latency after the new deadline, real classifier accuracy or sustained team
  load. Real test calls require the user's participating test session.
- The longer bounded window may increase silence for a human whose result is
  slow. Software tests do not establish an acceptable abandonment rate or legal
  compliance. Do not treat a successful pilot installation as approval for a
  broad predictive rollout. Preserve answer timestamps and latency reporting.
- The CRTC definition treats a predictive call without a live telemarketer
  available within two seconds of the consumer answering as abandoned. This
  change does not prove compliance or add an unsolicited recorded hold message.
  [CRTC rules, definitions and Part IV](https://web.crtc.gc.ca/eng/trules-reglest.htm).
- The vendor describes analysis of the first 2 seconds, sometimes extending to
  3 seconds; a one-second fail-open limit cannot generally wait for its result.
  [VM Hunter integration documentation](https://vmhunter.com/docs).

React review: hook order is unconditional; the status clock is cleaned up;
controls preserve disabled/busy guards; disclosures are native keyboard-accessible
HTML; the selector and status have accessible names; production network/media
registration is never started by rendering the page.
