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
| PASS, exit 0 | Disposable PG compatibility, populated old-source snapshot reading, optional schema upgrade/downgrade/re-upgrade and runtime privilege boundaries | [Schema](evidence/automatic-greeting-schema.json) |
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
