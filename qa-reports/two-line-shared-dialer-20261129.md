# Two-line shared dialing, including a cold-start solo agent

User requested two simultaneous background attempts per available agent, including
one agent working alone. Source: `927bf8798c8c102166a5e4fea1aabecc3789366a`.

## Behavior

The production pacing default is now `two_lines`. There is no minimum team size,
sample count or successful-handoff prerequisite. The previous adaptive policy
remains an explicit internal option and its original regression suite still runs.

- One free agent permits two total pending attempts; two free agents permit four.
  Existing pending/uncertain attempts count toward that total, not extra credits.
- The current global account cap remains 20, including manual/incoming usage and
  other campaigns. This release does not authorize forty simultaneous calls.
- An answer still undergoing classification keeps the other line ringing. Once
  a passed answer needs an agent, the second speculative credit is removed.
  A confirmed machine is filtered and its freed slot can refill automatically.
- Assignment still permits only one live conversation per actor. When that actor
  becomes busy, the worker durably cancels remaining unanswered work. Network
  cancellation is not instantaneous and two answers can still arrive together.
- Already answered work is not falsely treated as unanswered by trim. If no
  agent can take an answer, the existing bounded no-agent path records and ends
  it. No recorded hold message or minute-long waiting queue was introduced.
- A late answer arriving during cancellation now retains `answered_at` and
  `answered_after_cancel` evidence without reopening the call or assigning it.
- The requested fixed two-line mode records quality warnings but does not
  silently revert to 1:1 for ten minutes or pause the agent. Actual busy state,
  explicit pause, ten-second wrap-up, personal callback priority and account
  capacity still control admission. A personal callback may use one credit.
- The existing one-agent rollout allowlist is unchanged. Other agents' individual
  calling/reception and campaign memberships are not reconfigured by this code.

The shared panel describes two background attempts and can display recent slow
or incomplete handoff warnings. Caller selection, qualification, booking,
recordings, DNC, retry policy and signed callback authorization are preserved.
No database migration or new secret/provider configuration is required; the
existing main `0012_incoming_runtime` and optional `p0003_pool_pacing` remain.

## Executed local evidence

The following are actual executed checks. Receipts include exact commands,
timestamps, source/diff hashes, exit codes and stdout/stderr digests. Test
containers use isolated PostgreSQL and synthetic credentials/carrier stimuli;
they cannot call real phone numbers.

| Status | Command / scenario | Evidence |
|---|---|---|
| PASS, exit 0 | `python -m unittest discover -s /tests -p 'test_*.py' -v` in a network-disabled dependency container with current source mounted read-only: **420 tests** | [Exact container command](evidence/two-line-backend-acceptance.json) |
| PASS, exit 0 | `npm run test:phone` in frontend: **188 tests** | [Receipt](evidence/two-line-phone-regressions.json) |
| PASS, exit 0 | `npm run --prefix frontend build` | [Receipt](evidence/two-line-web-build.json) |
| PASS, exit 0 | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py server-dialer-two-line-integration.py` | [Receipt](evidence/two-line-solo-acceptance.json) |
| PASS, exit 0 | Same wrapper with `server-dialer-runtime-integration.py`: real HTTP/PG and signed three-agent workflow, now six initial credits; provider refusal, no-answer and ambiguous-create regressions | [Receipt](evidence/two-line-runtime-acceptance.json) |
| PASS, exit 0 | Same wrapper with `server-dialer-pacing-integration.py`: retained adaptive policy, concurrent admission, global occupancy and callback-owner protection | [Receipt](evidence/two-line-adaptive-compatibility.json) |
| PASS, exit 0 | Same wrapper with `--browser`: real Chromium/HTTPS/API/PG, two preparations for a solo agent, start failure/retry, qualification, booking, hangup and reload/resume | [Receipt](evidence/two-line-browser-acceptance.json) |

The solo integration actually registers one actor, creates two distinct attempts
through five concurrent planners and rejects a third. It executes carrier-create
adapters with a synthetic provider, filters a machine without assigning an agent,
refills its slot, cancels a spare ringing leg and retains a late answer. It then
waits the real ten-second wrap-up, verifies two-line resumption despite the
recorded warning, and exercises two human answers without double-assigning the
actor or cutting their main conversation. Explicit pause remains effective.

## Reproduced defects, with preserved before/after evidence

1. A late `in-progress` event during cancellation lost the answer timestamp.
   [FAIL before](evidence/two-line-late-answer-before.json),
   [PASS within the final 420-test suite](evidence/two-line-backend-acceptance.json).
   The reducer now preserves that fact while remaining in `ending`; terminal
   evidence still exclusively releases capacity.
2. The two-line prototype counted an unclassified answer as a confirmed human,
   prematurely cancelling the other ringing line before voicemail detection.
   [FAIL before](evidence/two-line-unknown-answer-before.json),
   [PASS after](evidence/two-line-solo-acceptance.json). Pacing now distinguishes
   raw answered calls from passed human/uncertain handoffs. The retained adaptive
   option keeps its earlier conservative raw-answer accounting.

No failing assertion was removed to produce green results. The previous policy
tests explicitly select that policy; dedicated default-policy tests verify the
new requested behavior. Historical browser images were preserved; new captures
use `pool-two-line-*` filenames. Raw failure output remains unnormalized.

## Release and remaining limitations

The protected deployment of source
`927bf8798c8c102166a5e4fea1aabecc3789366a` completed successfully on
2026-11-29 at approximately 23:34 UTC:

- [Foundation CI, successful exact-source main run](https://github.com/climatsynergie/unlimited-talk/actions/runs/46321387709).
- [VM Hunter Worker CI, successful exact-source main run](https://github.com/climatsynergie/unlimited-talk/actions/runs/46321387667).
- [Protected deployment, successful](https://github.com/climatsynergie/unlimited-talk/actions/runs/46323329013).

| Status | Executed command | Evidence |
|---|---|---|
| PASS, exit 0 | `python3 qa-reports/tools/verify_pool_release_ci.py 927bf8798c8c102166a5e4fea1aabecc3789366a` | [Exact-source CI receipt](evidence/two-line-exact-ci.json) |
| PASS, exit 0 | `python3 qa-reports/tools/verify_pool_deployment.py 927bf8798c8c102166a5e4fea1aabecc3789366a` | [Live health receipt](evidence/two-line-live-health.json) |
| PASS, exit 0 | `python3 qa-reports/tools/verify_adaptive_pool_live.py 927bf8798c8c102166a5e4fea1aabecc3789366a` | [Live pacing and asset receipt](evidence/two-line-live-rule.json) |
| PASS, exit 0 | `python3 qa-reports/tools/verify_pool_queue_latency.py 927bf8798c8c102166a5e4fea1aabecc3789366a` | [Read-only queue receipt](evidence/two-line-live-queue.json) |

Read-only checks between 23:34:01 and 23:34:47 UTC confirmed that API, observer
and shared worker all run the requested revision, the public frontend matches
the release asset, calling is enabled, and shared readiness is true. The live
pacing calculation returns `solo_target_calls: 2` with no prior observations.
The global account cap remains 20. The sole pilot-agent allowlist is unchanged.

No migration was introduced. Main schema compatibility remains
`0012_incoming_runtime` and pool indexes were verified. The runtime database
role retains its 14-connection limit and restricted privileges; seven live
connections were observed. The shared worker remains private, nonroot and
read-only. Nano quota remains 100,000 monthly, with 20 analyses, 5 CPS and 50
provider channels. Stopped monitoring/email units remain inactive.

The queue probe found an eligible contact without reserving it (29.2 ms queue
lookup; 530.9 ms actor eligibility); the pilot remained stopped. Eleven campaign
telemetry entries were fresh (1.8–1.9 seconds). All post-release verifiers
created zero real calls. Starting a real test remains a user action.

- NOT TESTED by these fixtures: real audio, live VM Hunter accuracy, real carrier
  cancellation latency, sustained multi-agent load and resulting abandonment
  rates. Those require authorized real calls and human participants.
- Two-line operation cannot eliminate simultaneous answers. An extra answer can
  arrive before cancellation reaches the carrier. Ledger evidence and warnings
  must be reviewed; this report does not certify regulatory compliance or zero
  call loss. No new commercial waiting announcement was added.
- No PSTN calls, media registrations or dialing starts were initiated on the
  operating server by local QA. Post-release verification is read-only.
