# Shared dialer: installed pilot release

Verified 2026-11-29 at 19:34 UTC. **GO for the controlled Oumayma agent pilot.**
General shared-mode rollout remains **NO-GO until real audio/latency and multi-agent
acceptance are completed**. This is not a claim of perfect production coverage.

Application/API, private VM Hunter observer and scheduler all run the tested
revision `1b4af137ee2abb87b105876e70e95c07fad1ca83`.
The root-only release-tool correction is committed separately as
`8415b35beb2e381da39ad0af64eccf51d6de7df0` and installed. That commit does not
change backend application code, frontend application code or the runtime images.
Its follow-up full CI is separate from the passed CI of the deployed application;
no new application deployment is needed for this already installed host fix.

## Executed release evidence

| Status | Execution / evidence | Actual exit or conclusion |
|---|---|---|
| PASS | `python3 qa-reports/tools/verify_pool_release_ci.py 1b4af137ee2abb87b105876e70e95c07fad1ca83` — [exact commands/steps](evidence/pool-runtime-exact-main-ci.json) | 0; both publication workflows successful |
| PASS | [Application CI, including browser/API/PG, security boundaries, concurrency, recovery and migration/rollback gates](https://github.com/climatsynergie/unlimited-talk/actions/runs/46298224025) | success |
| PASS | [Independent observer CI/publication](https://github.com/climatsynergie/unlimited-talk/actions/runs/46298224028) | success |
| FAIL, preserved | [First protected deployment](https://github.com/climatsynergie/unlimited-talk/actions/runs/46300241499) — new mode refused on failed TLS probe; normal calling restored | failure |
| PASS | [Protected deployment after the host-rule correction](https://github.com/climatsynergie/unlimited-talk/actions/runs/46301170979) | success |
| PASS | `python3 qa-reports/tools/verify_pool_deployment.py 1b4af137ee2abb87b105876e70e95c07fad1ca83` — [command/exit/log](evidence/pool-runtime-live-release.json) | 0 |
| PASS | Real certificate-verified TLS from private scheduler to Twilio, without API authentication or a call — [command/log](evidence/pool-runtime-real-twilio-tls.json) | 0 |
| PASS | `python3 -m unittest discover -s tests/host -p 'test_*.py' -v` after host correction — [47 tests](evidence/pool-runtime-egress-normalization-after.json) | 0 |

The live read-only check verified:

- API ready; normal calling enabled; shared runtime ready.
- All three services healthy and on the same application revision.
- Only Oumayma agent allowlisted; no pool agent started and zero pool attempts.
- Scheduler private, nonroot, read-only, with no exposed port.
- Actual managed PostgreSQL main schema still `0012_incoming_runtime`, optional
  pool schema `p0002_pool_runtime`; runtime limit 14 without elevated privileges.
  Seven runtime connections were observed at verification.
- VM Hunter Nano quota remains 100,000/month; analysis ceiling 20 concurrent,
  five starts/second, 50 provider channels; no cleanup pending; accepting work.
- Public login returns 200; unauthenticated pool and reception APIs return 401.
- Previously stopped shift-monitor and email services remain inactive.
- No real call was created by verification or deployment commands.

## Defects corrected and test scope

See [implementation report](server-dialer-runtime-release-20261129.md) for
reproduction commands, preserved failures, fixes and complete test evidence.
Confirmed fixes include concurrent roster locking, durable effect validity after
benign callbacks, expired reservation recovery, bounded concurrent recovery,
root-template key counting, admission closure through success/rollback and
canonical Linux TCP firewall rules. Incomplete SDK doubles were corrected while
preserving their assertions; actual SDK sound switching was executed as a test.

Executed local results include 391 backend tests, 181 controller/installed-SDK
tests, 47 host tests, a three-agent real HTTP/PostgreSQL signed-provider proof,
20 concurrent ledger reducers, one real shared browser/API/PG booking journey,
seven incoming recovery browser cases and eight clean real CRM browser journeys.
Counts describe separate suites and must not be added as unique coverage.
No new line/branch coverage percentage was collected.

The failed broad local run (120 pass, six fail, four skipped) remains preserved.
Four SDK-double failures passed after contract correction; two dirty-laboratory
calendar/callback failures passed in the new isolated database. The exact-source
clean GitHub suite subsequently passed. Real media tests were not passed by
substituting these synthetic tests.

## Real acceptance: not executed by the assistant

1. Refresh the app, sign in as **Oumayma agent**, open **Poste d’appel**.
2. Select **Partagé · appels en arrière-plan**, then **CHIN LIST 514_REGION**.
3. Click **Démarrer les appels partagés**, allow microphone access and wear the headset.
4. Verify human transfer, two-way audio, correct client sheet and saved booking.
5. Verify voicemail/no-answer progression, red **Attendre**, ten-second wrap-up,
   resume and hangup. Test another real available agent before widening access.

**NOT EXECUTED:** real PSTN calls, human/voicemail classification accuracy,
first-audio timing/customer abandonment, real transfers and maximum simultaneous
real agents, real network interruption/reconnection and actual new recordings'
audio playback. Credentials exist, but these require explicit agent participation.

**NOT EXECUTED:** a fresh independent native/dependency security scan for this
feature; dependency/base pins were preserved. Large-queue exhaustion and every
possible cross-path race are not certified by the three-agent HTTP proof.
Ambiguous creates without a resource SID intentionally retain capacity until
callback/reconciliation or operator review proves their state; do not blindly redial.

No remaining critical/high defect is confirmed in the exercised pilot paths.
Unverified real telephony and broader-load scenarios remain release blockers for
expanding the new mode to the whole team. Existing individual/manual/incoming
calling remains available to the other agents.
