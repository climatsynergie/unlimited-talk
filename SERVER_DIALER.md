# Shared server dialer

Decision date: 2026-11-29. Branch: `feature/server-dialer-pool-20261129`.

**Implementation status: domain and durable journal prepared and tested locally.
This is not an operational dialer. No new production route, worker, campaign,
provider request, browser behaviour or infrastructure has been activated.**

## Decision

Retain the working application, Twilio and the paid VM Hunter subscription.
Implement a shared progressive dialer within the existing modular backend.
Do not introduce Asterisk/VICIdial, migrate the CRM, or buy another calling
platform to obtain this behaviour. Such a migration would still need the same
agent availability, CRM, failure recovery and audio acceptance work.

The server, rather than each browser, will initiate prospects' PSTN calls.
Ready agents will not hear PSTN ringback. A human/uncertain answer will be
assigned to the longest-idle eligible agent for that campaign, and the correct
contact, qualification and appointment context will open for that agent.
Verified voicemail decisions will end only that attempt and advance the queue.
Scheduled callbacks stay with their owner, rather than being assigned arbitrarily.

Progressive means one outstanding capacity credit per eligible free agent,
not a fixed five/ten calls per agent. There is no predictive multiplier.
The initial account ceiling is 20 calls **including existing manual/incoming
calls**, and the originate ceiling is at most the verified Twilio CPS setting,
capped at 5 in the domain. VM Hunter analysis admission remains its own shared
account-wide 20-analysis / 5-starts-per-second budget, including legacy traffic.
These two rate budgets are not interchangeable.

```mermaid
flowchart LR
  A[Contacts et rappels éligibles] --> B[Capacité des agents disponibles]
  B --> C[Appel Twilio lancé par le serveur]
  C --> D[Analyse de la réponse]
  D -->|Répondeur confirmé| E[Fin vérifiée puis contact suivant]
  D -->|Humain ou résultat incertain| F[Attribution atomique à un agent]
  F --> G[Audio + fiche client + qualification]
  G --> H[Fin vérifiée + traitement après appel]
  H --> B
```

## What is implemented

`backend/app/telephony/pool/core.py` is a pure state machine, with no network or
clock side effects. It separates a pre-answer attempt from the later agent
assignment. Explicit effects describe origination, analysis, assignment, bridge,
hangup and reconciliation. It preserves 30-minute conversation and 10-second
after-call defaults. No-answer, busy, failed/invalid-number and voicemail outcomes
do not change an agent's readiness or pause setting.

An agent must have an eligible campaign, current registration, valid session,
media readiness and an unexpired availability lease, with no active call,
booking hold or after-call period. Selection is longest-idle with a deterministic
tie-break. These are domain inputs: the authenticated database/API adapters
that establish them are **not implemented yet**. Passing the policy tests does
not prove real authorization or live browser availability.

`ledger.py` saves each revision, append-only event and pending command in a
single PostgreSQL transaction. Unique active actor and destination indexes plus
compare-and-swap revisions prevent competing pool reducers from assigning or
originating twice. Actor, campaign and contact locks precede the existing
account advisory lock, then the attempt lock; FK checks must not reverse the
manual/incoming order. Hangup and reconciliation work precedes new originations
so new-call rate admission cannot delay cleanup. Its own
locking/indexes do **not** establish coexistence with legacy paths until those
paths also include pool occupancy. Do not attach a real originating worker yet.

Before an external action a worker must commit the command as taken. An
ambiguous REST create is never put back into pending. A fresh provider callback
or bounded GET reconciliation must establish its actual state. A crash in the
commit-to-POST gap can strand an unsent attempt; manual review/reconciliation is
preferable to blindly redialling a potentially active customer call. An agent's
expired heartbeat alone does not prove a call ended.

After an agent handoff is authorized, a terminal parent callback cannot free the
agent until the child leg is also proven terminal, even if the child's CallSid
has not arrived yet. This closes the callback-order race in the new domain.

## Detection and answer latency

Only `MACHINE` with cause `MACHINE` or `MACHINE_BEEP`, received before the local
decision deadline with confirmed stream cleanup, may request hangup.
`INITIALSILENCE`, `MAXWORD`, `CALLGUARD`, provider failure, unknown causes,
unconfirmed cleanup and late results pass to an agent. A hangup request is never
treated as proof of termination. Unresolved media cleanup must still block new
analyses globally in the observer integration.

The **experimental** screening budget in the domain is 1.5 seconds; no live
effect is attached. It is not a claim that VM Hunter routinely finishes within
that interval. VM Hunter describes approximately two seconds of audio and up to
three for a continuing greeting. A short deadline can therefore pass many
voicemails. Increasing it can delay humans. Neither production efficiency nor
answer-to-agent latency is validated by these local tests.

Measure provider answer, analysis start/verdict, agent selection, SDK acceptance,
first two-way audio and customer hangup. The CRTC's consolidated rules define an
abandoned predictive call by the absence of an available live telemarketer within
two seconds, and define predictive dialling broadly. A progressive label alone
does not resolve this. Do not use an unapproved recorded hold/marketing message
as a substitute for verified timing or consent requirements. A delay/detection
tradeoff that fails real acceptance is a **release blocker**, not an assertion
to weaken or a reason to classify silence as voicemail.

Sources checked 2026-11-29:

- [Twilio Call resource: outbound REST calls, CPS and callback contracts](https://www.twilio.com/docs/voice/api/call-resource).
- [Twilio Client dialling](https://www.twilio.com/docs/voice/twiml/client).
- [VM Hunter audio, decisions and timing](https://vmhunter.com/docs).
- [CRTC consolidated Unsolicited Telecommunications Rules](https://crtc.gc.ca/eng/trules-reglest.htm).

## Schema and operational rollback

The optional `pool-alembic.ini` migration stream owns only `pool_*` tables and
`staging.pool_alembic_version`. It requires existing schema `0012_incoming_runtime`
and the migration role. It does not modify legacy tables, app version markers,
users, contacts, existing calls, recordings or campaign configuration. Runtime
cannot create tables, alter migration metadata, delete call history, or update
the append-only pool journal. Deployment currently does not run this stream.

Commands in an isolated database:

```sh
alembic upgrade head
alembic -c pool-alembic.ini upgrade head
```

Repeated upgrade is supported. Destructive downgrade refuses execution to
preserve uncertain calls and history, matching the application's existing
telephony migration policy. **Operational rollback must stop new launches,
retain the compatible callbacks/worker until all live/uncertain attempts and
media streams drain, and then disable the new path.** An old image that ignores
pool occupancy cannot safely serve concurrent calls while the pool has active
attempts. Keeping the old marker unchanged does not by itself establish safe
active-call rollback. Test and enforce this deployment guard before activation.

## Required integration before activation

1. Authenticated agent ready/pause/stop/booking controls, a single registered SDK
   receiver, auto-accept only for explicit pool readiness, fresh session and
   campaign membership checks; stable behaviour on refresh, disconnect,
   multi-tab, token renewal, microphone denial and browser sleep.
2. Authoritative queue selection with existing DNC, language, appointment,
   callback, prospecting retry/day rules and regional caller ID. Recheck just
   before dispatch; preserve manual calling flexibility. Account for both
   legacy and pool attempts in the shared destination, capacity and retry guards.
3. Fair campaign scheduling and shared actor admission with manual and incoming
   calls, including pause during ringing, incoming arrival during screening,
   disappearing agents, and multiple humans answering together. Zero ready
   agents means zero new calls. Expired media readiness is not terminal proof.
4. Bounded REST origination and authenticated, replay-safe answer/status/agent
   hooks, exact account/root/child/assignment identity checks, ambiguous create
   and bridge reconciliation. The outbox must commit before network IO.
5. Extend the VM observer with actorless pool attempts, global legacy+pool quota,
   cleanup and rate accounting, while retaining the exact callee-only audio
   contract. Do not fake a system agent or insert outbound calls as inbound rows.
6. Adapt existing CRM/reporting after assignment: explicit PSTN-parent / agent-
   child leg mapping, correct recording ownership and archival, actual agent
   talk time, pre-agent attempts separated from conversations, callback ownership,
   appointment/qualification context, 10-second wait and explicit hold/resume.
7. Joint deployment/capability guard and tested disable/drain rollback. Fit the
   existing managed runtime-role connection budget (12); no unbounded new pool.
8. Synthetic API/provider/browser end-to-end tests first; then an explicitly
   authorized real-call acceptance with one agent and then three concurrent
   agents. Expand after the audio, detection, latency and race evidence passes.

## Acceptance evidence required

Real tests must cover human hello, silence before hello, long greeting,
voicemail/beep, screening service, no-answer, busy, invalid number and provider
errors; incoming priority; a manual callback; owner-specific callback; two humans
answering together; pause/stop/booking/after-call; reload/offline/multi-tab;
duplicate/missing/reordered callbacks; interrupted create and bridge requests;
worker/observer restart; quota/cleanup failure; stereo recording and conversation
history; contact/appointment ownership; and drain rollback.

Automation can verify state, SQL transactions, fake signed webhooks/provider
responses, SDK mocks and browser/UI workflows. It cannot prove real carrier
audio, remote greeting classification, microphone quality or actual end-to-end
answer-to-speech delay. Those require credentials, authorized destinations and
human agents. No real call has been placed for this work.
