# Team workspace updates — 1 December 2026

## Scope and access boundaries

User requested shared conversations/recordings for all agents, campaign contact search, and daily booked appointments with client/booker details and recording links on the admin dashboard.

- Authenticated active users can read the team's outgoing history, agent filter, incoming history and private audio. Anonymous access stays denied. Queue reception, assignment, booking and live call control retain their existing authorization.
- Campaign search filters all active memberships, not just the visible first page. Name/profile/telephone search uses escaped SQL parameters; formatted telephone queries normalize spaces and punctuation. Existing campaign access and per-stage pagination remain.
- Admin daily bookings default to today's date in the selected timezone and select by **booking creation day**, independently of the scheduled visit day. Twenty-item keyset pages, agent filtering, qualifications in the existing appointment dialog, client details, booking agent, campaign and private audio links are provided. No audio preloading.
- New call-origin appointments save an optional validated outgoing call reference in the append-only creation event. Old client idempotency hashes stay compatible. Older bookings use an explicitly labelled latest preceding call match (same booking agent/contact, maximum seven days; outbound across campaigns or answered incoming). This is a history association, not proof that a booking resulted from that call. Missing/unarchived recordings remain explicit; no public bucket URLs.
- No migrations, new dependencies, carrier changes, call starts or production test records.

## Release-gate defect and repair

The GitHub `status=success` workflow list filter still returned an empty result for yesterday's completed successful exact-main run, reproduced by `workspace-baseline-release-gate` (FAIL). Unfiltered exact-SHA/branch workflow requests returned the correct completed run. API/worker host operators, the deployment workflow, verification tool and one-time request now filter locally, requiring exact SHA, main branch, repository, workflow path, push event, completed status and success conclusion. Immutable images, attestations, main-head and active-call guards remain. Host negative controls reject incorrect provenance/status. Legacy deployment test fixtures were expanded with the now explicitly checked metadata; assertions were preserved.

## Executed local evidence

Each JSON receipt gives the complete command, actual exit code, source context, timestamps and log hash. Logs preserve both stdout/stderr. All PostgreSQL/browser fixtures are disposable and deny real carrier traffic. Browser tests exercise actual React → HTTPS → API → PostgreSQL and authenticated synthetic WAV audio, including Range 206.

| Check | Status / exit | Evidence |
| --- | --- | --- |
| workspace-ci-filter-regression | PASS / 0 | [receipt](evidence/workspace-ci-filter-regression.json), [log](evidence/workspace-ci-filter-regression.log) |
| workspace-release-gate-after | PASS / 0 | [receipt](evidence/workspace-release-gate-after.json), [log](evidence/workspace-release-gate-after.log) |
| workspace-backend-release-gate-fixtures | PASS / 0 | [receipt](evidence/workspace-backend-release-gate-fixtures.json), [log](evidence/workspace-backend-release-gate-fixtures.log) |
| workspace-host-final | PASS / 0 | [receipt](evidence/workspace-host-final.json), [log](evidence/workspace-host-final.log) |
| workspace-features-phone | PASS / 0 | [receipt](evidence/workspace-features-phone.json), [log](evidence/workspace-features-phone.log) |
| workspace-build-final | PASS / 0 | [receipt](evidence/workspace-build-final.json), [log](evidence/workspace-build-final.log) |
| workspace-format-final | PASS / 0 | [receipt](evidence/workspace-format-final.json), [log](evidence/workspace-format-final.log) |
| workspace-http-pg-final | PASS / 0 | [receipt](evidence/workspace-http-pg-final.json), [log](evidence/workspace-http-pg-final.log) |
| workspace-pool-browser-regression | PASS / 0 | [receipt](evidence/workspace-pool-browser-regression.json), [log](evidence/workspace-pool-browser-regression.log) |
| workspace-browser-final | PASS / 0 | [receipt](evidence/workspace-browser-final.json), [log](evidence/workspace-browser-final.log) |

Backend: 434 executed tests; host: 52; phone/controller: 188. Focused real API integration additionally verifies foreign-agent private audio, owner-only call controls, unassigned queue/campaign denial, search 26 contacts with 20+6 pagination, escaped `%`, formatted phone lookup, source-contact mismatch denial, idempotent booking, old booking payload, admin-only reports and 23 bookings across 20+3 pages with an out-of-day negative control.

Browser: synthetic agent reads a colleague's calls and authenticated WAV, shared incoming history, campaign search beyond first page and clearing; synthetic admin sees daily client/booker/address/audio, opens full appointment details, mobile 390px no horizontal overflow, scoped Axe zero violations, no page exceptions/external requests. Existing real pool browser exercises auto-answer, qualification, appointment creation and preserved call flow. Screenshots: `evidence/workspace-final-*.png` (synthetic records only).

Initial fixture failures are retained: missing `assigned_by` in the synthetic campaign membership; incorrect browser close-button selector (`Fermer` instead of actual `Fermer la fenêtre`); legacy CI mocks omitted status/branch/path metadata checked by the strengthened gate. They were corrected without dropping assertions. Original failing receipts/logs are preserved, followed by passing executions.

## Review and limits

React checklist: stable row keys; top-level hooks; independent report requests; abortable effect cleanup; lazy agent roster; no hidden audio preloading; semantic labels/buttons; responsive layout checked visually and with Chromium; no new dependencies. Existing global phone context stays mounted when changing conversations direction.

PASS here is scoped to the executed checks. Public main CI, tested-image publication, host tooling installation, protected deployment and post-release verification remain pending until appended evidence. No live PSTN/audio quality acceptance was executed for this change. Existing booking history associations are labelled estimates and recordings can be unavailable while archiving. No claim that the entire application is defect-free.

## Full CI contract correction

The first main CI [46650079307](https://github.com/climatsynergie/unlimited-talk/actions/runs/46650079307) stopped at the existing appointment-context integration. Local reproduction `workspace-context-before` failed exactly one of five tests: its old `assertNotIn` required another agent's call to be hidden, contrary to the explicitly requested shared-read contract. No application code was changed to satisfy this failure. The assertion now verifies that shared history includes the correct appointment context; unassigned-queue/follow-up and revoked-membership 403 checks remain. The same five-test suite now also runs inside the disposable workspace integration and passes in `workspace-context-after` (exit 0). Both before/after logs and CI metadata are retained. Full CI must rerun for the corrected test source before publication.

Read-only candidate SQL against the installed database schema also passed for today (empty result, about 46ms) and yesterday (21 bookings, 20 rows of recording metadata, about 371ms), without returning customer data, changing records or installing routes. See `workspace-live-schema-compatibility` and `workspace-populated-schema-readonly` receipts. These checks prove query compatibility, not live authenticated UI acceptance.

The second full CI [46651778233](https://github.com/climatsynergie/unlimited-talk/actions/runs/46651778233) passed the corrected context suite and stopped at the directory-scale test's same old per-agent history contract. `workspace-directory-before` reproduced the exact assertion on an isolated 300,001-contact / 36,000-call database. `workspace-directory-after` passes (exit 0), now checking shared history contains both actors, an unknown actor returns no results, an explicit peer filter returns exactly that peer's call and the self filter contains only self rows. All literal-search, SQL-injection negative, keyset pagination, concurrent-index permission/idempotency and no-full-directory-scan assertions remain. Recorded route query plan times: browse 0.108ms, rare search 1.149ms, call history 0.416ms (synthetic host measurements, not production latency guarantees). A bounded local runner for this existing suite was added; no application code changed. All Python references to the conversation list/read authorization were reviewed before restarting full CI.
