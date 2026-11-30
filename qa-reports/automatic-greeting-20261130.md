# French opening for Automatic calling — 30 November 2026

The user requested the existing Maisonverte Québec waiting message in Automatic
shared calling. Previously, the signed root answer returned silent Pause/Redirect
instructions. Classic screened calling already used the French announcement.

## Behavior and boundaries

The first valid shared answer emits `Say` (fr-CA, Polly.Chantal):
“Bonjour, ici Maisonverte Québec. Un conseiller vous répond dans un instant.”
It then redirects to the existing signed wait/agent bridge. The VM observer
continues callee-only analysis and the worker can reserve an eligible agent while
the announcement plays. Existing confirmed machine and terminal results hang up
without a new message. No REST redirect interrupts an executing agent Dial.

A claim in existing JSONB context, under the canonical attempt/resource lock,
prevents repeated speech on answer retries. `greeting_emitted_at` means the TwiML
was claimed for emission, not that playback or hearing has been proven. A lost
HTTP response can therefore lose the opening rather than replay it. The wait
callback never introduces speech; already emitted bridges and connected calls
are excluded. The snapshot format, schema, migrations, agent authorization,
two-line pacing, four-second analysis bound, ten-second wrap-up and thirty-minute
conversation limit are unchanged.

Twilio executes the announcement before the Redirect/Dial: an early human result
does not interrupt the phrase. Its real duration and answer-to-agent latency
must be measured during authorized live acceptance. Worker machine/no-agent
termination may stop playback earlier. This is not a new one-minute holding queue.

## Reproducible evidence

All commands run through `python3 qa-reports/tools/run_check.py`; each JSON receipt
includes the full command, actual exit code, revision, working diff hash, timing
and SHA-256 of its immutable log. Tests use disposable synthetic data, local
PostgreSQL/HTTPS and fake carrier stimuli. No real calls or media registrations
were created in the operating application.

| Status | Check | Evidence |
| --- | --- | --- |
| FAIL before, exit 1 | New opening/retry assertions against original code: Pause instead of Say, 2 failures out of 6 tests | [Before](evidence/automatic-greeting-before.json) |
| PASS, exit 0 | Initial six focused regressions after implementation | [Focused](evidence/automatic-greeting-focused.json) |
| PASS, exit 0 | 434 backend unit tests, including eight opening regressions and the callee-only inbound-track HTTP contract | [Backend](evidence/automatic-greeting-backend.json) |
| PASS, exit 0 | Real HTTP + PostgreSQL runtime: greeting attributes, signed redirect, concurrent answer retries, no replay on connected call, JSON claim transaction rollback, unchanged snapshot, agent ownership, recording, CRM, machine and INITIALSILENCE handling | [Runtime](evidence/automatic-greeting-runtime.json) |
| PASS, exit 0 | 49 host/operator tests | [Host](evidence/automatic-greeting-host.json) |
| PASS, exit 0 | 188 browser telephone-controller tests | [Controllers](evidence/automatic-greeting-phone.json) |
| PASS, exit 0 | Frontend TypeScript/production build | [Build](evidence/automatic-greeting-build.json) |

| PASS, exit 0 | Two-line integration: delayed machine/human results, spare cancellation, no double assignment, live call preservation, ten-second after-call wait | [Two-line](evidence/automatic-greeting-two-line.json) |
| PASS, exit 0 | Disposable PG compatibility, populated old-source snapshot reading, repeated optional schema upgrades, destructive-downgrade refusal with preserved history and runtime privilege boundaries | [Schema](evidence/automatic-greeting-schema.json) |
| PASS, exit 0 | Pacing concurrency, admission bounds and no-agent failure path | [Pacing](evidence/automatic-greeting-pacing.json) |
| PASS, exit 0 | One real Chromium workflow through HTTPS/API/PG: default Automatic, Classic fallback, auto-answer stimulus, client qualification/booking, pause/resume and mobile | [Browser](evidence/automatic-greeting-browser.json) |

Historical screenshot artifacts are preserved; this run uses an independent
`automatic-greeting` evidence prefix.

## Limits and release gate

NOT TESTED: actual Twilio synthesis/playback, acoustic echo effects on detection,
recipient reaction, real classifier accuracy, real caller-to-agent latency and
multi-agent PSTN audio. The user deferred live-list tests; this work does not
initiate any real calls. Synthetic browser/HTTP success does not prove those
acceptance criteria. No regulatory compliance or recipient consent is inferred.

Provider contract references: [Say](https://www.twilio.com/docs/voice/twiml/say),
[TwiML execution](https://www.twilio.com/docs/voice/twiml),
[callee-only stream track](https://www.twilio.com/docs/voice/twiml/stream).
The inbound track excludes Twilio-generated Say audio, but this does not rule out
acoustic echo through a recipient's device.

Deployment requires exact-main CI and immutable signed images and the existing
idle-call guard. Do not stop active conversations, change agent modes, bypass
the guard or modify contact data to release this change.

## Release preparation

Source pushed to main: `77508e35ebceb6cee8f023cc6c0d5b034e23441e`.
[Foundation CI](https://github.com/climatsynergie/unlimited-talk/actions/runs/46457176579)
and [VM Hunter Worker CI](https://github.com/climatsynergie/unlimited-talk/actions/runs/46457176677)
run on that exact push. The helper deployment request is prepared locally at
`879c315` and is not pushed while validation/activity prevents deployment.

PASS, exit 0: read-only baseline verification of currently deployed source
`ae0beb8d09fdae972d5b9edaf44ea1240dc3790b`, all-agent scope, matched three image
revisions, healthy application/worker/observer, schema preservation, public
login/anonymous API boundaries and stopped monitoring/email services.
See [baseline command](evidence/automatic-greeting-baseline-live.json).

PASS for measurement only, not deployment readiness: the read-only activity
probe at 16:04 UTC found 6 outgoing active intents, 3 running Classic dialers,
10 ready shared agents and 9 shared attempts. Counts can overlap; they are not
a unique-call total. Deployment was consequently not attempted.
See [activity command](evidence/automatic-greeting-idle-before.json).
The exact temporary command sources are preserved as
[CI watcher](evidence/automatic-greeting-ci-watch.py) and
[read-only activity probe](evidence/automatic-greeting-idle.py).

The live-source/XML verifier uses only in-memory synthetic fixtures inside a new
deployed-container Python process. It makes no production database queries or
provider requests and does not prove that real audio was played or heard.

PASS, exit 0: the installed root operator's `preflight 77508e35…` verified
the exact-successful-main VM worker workflow, immutable image revision labels
and signed GitHub attestation. It prepared the image/provenance cache without
restarting services or changing call admission. The worker image digest is
`sha256:a85f4abed77f07ae76190c32a184f15c0ae09af0bd0418a5fb4b12e49a5373f9`.
See [preflight command](evidence/automatic-greeting-worker-preflight.json).

## Deferred live acceptance, only when explicitly authorized

Use an assigned agent in Automatic mode and a consenting controlled destination,
not an operating contact list. The human should hear the French opening once,
then exchange speech in both directions with the agent. Measure answer, greeting
end and agent connection times; test recipient speech over the opening. Replay
the controlled voicemail case and verify both the provider verdict and the
agent outcome. Check a no-answer attempt continues normally, pause prevents
new attempts while preserving a connected call, and Classic remains selectable.
Do not interpret an emitted marker, successful XML fetch or HUMAN label as proof
of two-way audio, audible playback or a correct classification.

## Final publication / deployment status

PASS, exit 0: both exact-main push workflows, including Foundation test and
immutable image publication/signature jobs, completed successfully.
See [recorded workflow watch](evidence/automatic-greeting-ci-watch.json).

FAIL, exit 1: the independent exact-main release gate was executed four times.
It refused publication readiness because GitHub's workflow-specific query with
`head_sha=77508e35…&branch=main&status=success` returned no matching Foundation run.
The unfiltered query and direct run detail reported that same run completed
successfully. Adding `status=completed` also returned zero. Main remained the
expected source. This is a confirmed metadata inconsistency; its underlying
GitHub-side cause/duration is not established. No assertions were weakened or
release guard bypassed. Preserved failures:

- [16:22 gate](evidence/automatic-greeting-ci-ready.json)
- [16:23 retry](evidence/automatic-greeting-ci-ready-retry-20261130T162326300180.json)
- [16:24 retry](evidence/automatic-greeting-ci-ready-retry-20261130T162444873580.json)
- [16:26 retry](evidence/automatic-greeting-ci-ready-retry-20261130T162620812553.json)

PASS for measurement only, exit 0: the final read-only activity probe found
9 active outgoing intents, 1 incoming call, 4 running Classic dialers,
7 ready shared agents and 9 shared attempts (overlapping categories).
See [activity before requested deployment](evidence/automatic-greeting-idle-ready.json).

BLOCKED: controlled deployment, by unresolved release-status verification and
active call/dialer activity. NOT EXECUTED: pushing the prepared deployment helper,
restarting/updating application services, and the new deployed-greeting verifier.
The request to pause agents was withdrawn while the publication gate remains
unresolved. The installed application remains on the preceding release; the
French Automatic opening is not active in production yet. A final read-only
symlink check at 16:26 UTC confirmed installed source `ae0beb8d09fdae972d5b9edaf44ea1240dc3790b`:
[installed-release command](evidence/automatic-greeting-current-release.json).

NOT TESTED: real speech/audio/latency/classifier acceptance as detailed above.
No real calls were initiated and no contacts, campaign assignments, agent modes
or telephony credentials were modified. Additional local changes after the
published source are reporting/evidence and the read-only deployment verifier.
