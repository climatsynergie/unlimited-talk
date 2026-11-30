# Automatic default, classic fallback and team availability

## Authorized scope

The user explicitly requested default Automatic mode, availability to all agents,
a plainer workstation, and no real calls or tests against real lists now.
Agents will try it tomorrow and must be able to return to Classic. Deployment
makes the feature available; it does not set agents ready, register their media,
start the dialer, or originate any calls.

The last user-initiated pilot was reviewed read-only: one explicit MACHINE was
filtered; one HUMAN-labelled call ended before SDK acceptance; an ambiguous
INITIALSILENCE call connected at about 4.265 seconds after answer. Identity audit
recorded start/stop and no pool.pause in that test. These observations do not
prove real classifier accuracy, human two-way audio or acceptable answer latency.
The user chose team availability with fallback without more live testing now.
The current four-second filtering policy is unchanged in this release.

## Implementation

- The authenticated campaigns response supplies `pool_default` independently of
  `pool_ready`. A new/stopped agent sees Automatic without opening options.
  A fresh running/booking Classic session retains Classic on reload. The query
  is read-only and does not lock the classic session row.
- Explicit agent mode selection survives subsequent status polling during that
  page session. Native Automatic / Classic buttons are always visible. Returning
  to Classic pauses shared admission; starting Classic also pauses it atomically
  on the backend. Merely viewing or choosing a mode never starts a call.
- The workstation uses compact tabs, flat borders, restrained colors and fewer
  decorative badges, icon tiles and uppercase introductions. Existing telephone,
  notes, client qualification, appointments, recording and reception actions stay.
- Root-owned access configuration accepts an explicit version-two document:
  `{"version":2,"scope":"all_campaign_agents"}`. It renders the existing
  runtime `SERVER_DIALER_AGENT_IDS=all` capability consistently into API, observer
  and worker. Version-one UUID pilot files remain supported. Missing, ambiguous,
  malformed, duplicate or implicit wildcard configurations are rejected.
- All current and future active users still need an authorized, active, configured
  campaign and a valid browser/session/media registration. Campaign authorization
  is not widened. A read-only live query found all 16 active agents assigned to
  at least one currently enabled eligible campaign.
- The pacing budget clips free capacity at the existing 20-line limit while
  retaining every actor for assignment. Thus a future 21st available actor does
  not raise an invalid-snapshot exception. Two attempts per free actor remain
  bounded by the same global 20-call cap and provider quota.

No database migration, credential or dependency changes are required.

## Executed evidence

Each receipt records the exact command, exit code, source context and immutable
log digest. All local HTTP/PG/browser tests use disposable data and unreachable
carrier networks; no operating list is called.

| Status | Executed check | Evidence |
| --- | --- | --- |
| FAIL before, exit 1 | New default-mode browser assertion against the preceding compiled frontend bundle: Automatic was not selected/visible without opening options | [Before receipt](evidence/default-mode-before.json) |
| PASS after, exit 0 | `env SERVER_POOL_TEST_IMAGE=unlimited-talk-pool:qa python3 tests/verify_server_dialer_pool.py --browser`: default on first visit/reload, keyboard Classic switch, return to Automatic without calls, qualification/booking, pause/resume and mobile | [After receipt](evidence/default-mode-after.json) |
| FAIL initial fixture, exit 1 | Team fixture tried creating a second browser registration for an already registered actor; the server correctly rejected takeover with 409 | [Preserved failure](evidence/team-rollout-integration.json) |
| PASS, exit 0 | Same wrapper with `server-dialer-team-integration.py`: reuse the actor's existing registration, 17 initial agents, new agent inclusion, unauthorized campaign denial, actual Classic control fallback, 21 ready actors, 5 concurrent planners and 20 unique bounded attempts | [Team receipt](evidence/team-rollout-integration-after.json) |
| PASS, exit 0 | `python3 -m unittest discover -s tests/host -p 'test_*.py' -v`: 49 tests, including all-scope restart/rollback admission closure and private worker boundary | [Host receipt](evidence/team-rollout-host-final.json) |
| PASS, exit 0 | `python -m unittest discover -s /tests -p 'test_*.py' -v`: 426 backend tests in the network-disabled readonly dependency container | [Backend receipt](evidence/team-rollout-backend.json) |
| PASS, exit 0 | `npm --prefix frontend run test:phone`: 188 controller tests | [Phone receipt](evidence/team-rollout-phone.json) |
| PASS, exit 0 | `npm --prefix frontend run build` | [Build receipt](evidence/team-rollout-build.json) |

The team fixture failure was repaired by reusing the existing registration,
not by weakening takeover protection or accepting a failure status as success.
No failure output or assertion was removed.

React review: selection is derived from a server preference until an explicit
user choice, polling cannot overwrite that choice, hook order stays unconditional,
timers/requests have cleanup, controls keep busy guards and keyboard semantics.
No mount effect starts calls or persists session/media tokens in browser storage.

## Release and remaining acceptance

Exact-source CI, protected release, root access configuration and read-only live
verification are recorded after completion. The previous host operator digest
matched committed source before replacement. Deployment must preserve a private
rollback copy and require idle calls; changing availability must not mark anyone
ready or modify production contacts.

NOT TESTED: additional live audio, classifier accuracy and real team concurrency.
No such tests or real calls are authorized for this work. The pilot's observed
human-labelled early disconnect and roughly four-second handoff remain acceptance
risks for tomorrow. Classic remains available. This report does not certify
regulatory compliance, zero abandoned calls or production-wide perfection.

## Completed controlled release

Installed source: `ae0beb8d09fdae972d5b9edaf44ea1240dc3790b`.

- [Foundation CI — PASS](https://github.com/climatsynergie/unlimited-talk/actions/runs/46332569839).
- [VM Hunter Worker CI — PASS](https://github.com/climatsynergie/unlimited-talk/actions/runs/46332569840).
- [Protected deployment — SUCCESS](https://github.com/climatsynergie/unlimited-talk/actions/runs/46334817274).

Both exact-source main CI runs passed before host preparation. Root preparation
verified the preceding operator digest
`89c4ceaf2bc892b3740700e9a736099d4b3944c1d96df1672adc2270a07a2492`,
installed the tested operator digest
`0084430f6852a969e4db5d8bff664bf6726887d77c8032d908d6d9bcfcbd6577`,
and stored the previous operator/access document privately at
`/etc/unlimited-talk-staging/server-dialer-runtime/access-backups/team-20261130T012450324798Z-ae0beb8d09fd`.

Preparation held the existing deployment lock and checked idle calls, validated
the old access document, wrote version-two all-campaign-agent scope atomically,
and verified the signed worker. Preparation restarted no container and changed
no running container environment. The normal protected release then consumed
the explicit all scope, preserving its idle guards and admission closure.

| Status | Executed command | Evidence |
| --- | --- | --- |
| PASS, exit 0 | `python3 qa-reports/tools/prepare_team_scope.py ae0beb8d09fdae972d5b9edaf44ea1240dc3790b` (includes exact-main CI validation) | [Preparation receipt](evidence/team-rollout-scope-preparation.json) |
| PASS, exit 0 | `python3 qa-reports/tools/verify_pool_deployment.py ae0beb8d09fdae972d5b9edaf44ea1240dc3790b all` | [Health and all-component scope receipt](evidence/team-rollout-live-health.json) |
| PASS, exit 0 | `python3 qa-reports/tools/verify_adaptive_pool_live.py ae0beb8d09fdae972d5b9edaf44ea1240dc3790b` | [Live code/policy/public asset receipt](evidence/team-rollout-live-policy.json) |
| PASS, exit 0 | `python3 qa-reports/tools/verify_team_access.py ae0beb8d09fdae972d5b9edaf44ea1240dc3790b` | [Actual agent availability receipt](evidence/team-rollout-live-access.json) |

Read-only checks from 01:34:33 to 01:34:58 UTC on 2026-11-30 confirmed:

- API, observer and shared worker run the same installed revision, are healthy,
  and all have explicit all-agent scope. Calling is enabled and shared readiness
  is true. The public frontend bytes match the installed release asset.
- All **16 active agents** have shared mode available through the actual service
  membership function. Their returned availability exactly matches the independent
  active-campaign/assignment/settings query. No assignment was changed.
- **Zero agents ready; zero calls or registrations created by verification.**
  Twenty-three existing shared attempts remain in the ledger, including the
  user's preceding real tests. No live contact queue was reserved or real-list
  calling acceptance initiated after the user's instruction to defer it.
- Main schema `0012_incoming_runtime`, optional schema `p0003_pool_pacing`, role
  privileges and 14-connection limit are preserved. Eight runtime connections
  were observed. No migration was introduced by this release.
- The screening deadline remains 4,000 ms, a solo free actor still targets two
  pending attempts and the global call cap remains 20. Existing Nano quota and
  private nonroot/read-only worker boundaries remain verified.
- The stopped shift-monitor and mail-alert units remain inactive.

Desktop/mobile captures: [initial default](evidence/workstation-default-stopped.png),
[after booking and fallback](evidence/workstation-default-booking.png),
[mobile](evidence/workstation-default-mobile.png).

**Release result:** deployment and feature availability PASS. Real audio,
post-change classifier accuracy and real team throughput remain NOT TESTED for
this rollout, intentionally deferred to tomorrow by the user. Existing Classic
mode is retained and directly accessible. The prior handoff/accuracy risks above
remain documented; this is not a claim of perfect real-call performance or
regulatory certification.
