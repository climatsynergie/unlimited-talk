# Authorized adaptive shared dialer deployment

User authorization: “okay deploy it”. Deployed source:
`a0a13646ddcd723db51116b48b61dbddce703acd`.

This is the release receipt following the implementation-only report
[adaptive-shared-dialer-20261129.md](adaptive-shared-dialer-20261129.md).
The earlier report's no-deployment statement describes the preceding development
phase. This user-authorized release promotes that exact source to main and uses
the normal protected release; no live code mount or manual image substitution.

## Executed release

- PASS: [Foundation CI on main](https://github.com/climatsynergie/unlimited-talk/actions/runs/46317176302),
  including adaptive concurrency, signed call flows, browser journeys, populated
  schema preservation, rollback compatibility, backup/restore and outage recovery.
- PASS: [VM Hunter Worker CI](https://github.com/climatsynergie/unlimited-talk/actions/runs/46317176310).
- PASS: [protected deployment](https://github.com/climatsynergie/unlimited-talk/actions/runs/46319021787),
  including active-call admission guards and matching immutable artifacts.

| Status | Executed command | Evidence / exit |
|---|---|---|
| PASS | `ssh … root@143.198.41.24 /usr/local/sbin/unlimited-talk-server-dialer preflight a0a13646ddcd723db51116b48b61dbddce703acd` | [Exact command](evidence/adaptive-release-observer-preflight.json), 0 |
| PASS | `python3 qa-reports/tools/verify_pool_release_ci.py a0a13646ddcd723db51116b48b61dbddce703acd` | [Receipt](evidence/adaptive-release-exact-ci.json), 0 |
| PASS | `python3 qa-reports/tools/verify_pool_deployment.py a0a13646ddcd723db51116b48b61dbddce703acd` | [Receipt](evidence/adaptive-release-live-health.json), 0 |
| PASS | `python3 qa-reports/tools/verify_adaptive_pool_live.py a0a13646ddcd723db51116b48b61dbddce703acd` | [Receipt](evidence/adaptive-release-live-pacing.json), 0 |
| PASS | `python3 qa-reports/tools/verify_pool_queue_latency.py a0a13646ddcd723db51116b48b61dbddce703acd` | [Receipt](evidence/adaptive-release-live-queue.json), 0 |

JSON receipts preserve exact commands, source context, exit codes, timestamps
and output digests. Post-release checks completed at approximately 22:48 UTC.

## Observed live state

- API, observer and shared worker healthy, all at the deployed source revision.
- Main schema `0012_incoming_runtime` preserved; optional pool at `p0003_pool_pacing`.
- New campaign-history and answered-quality indexes installed. Telemetry fresh
  across the configured campaigns (about 0.6 seconds old during the probe).
- Calling enabled; global call cap 20, screening budget 1,000 ms. Observer Nano
  quota/capacity preserved: 100,000 monthly, 20 analyses, 5 CPS, 50 channels.
- Pilot remains restricted to the existing one agent; no allowlist expansion.
  Agent mode stopped, zero ready shared agents. No verification originated calls.
- Four historical pool attempts present. Neither verification nor migration
  deletes call/CRM history. No claim is made that these are new post-release calls.
- Database runtime role remains nonprivileged, limit 14; observed 8 connections.
- New public JS asset matches the bytes inside the verified release image.
  Login returns 200; unauthenticated shared/reception requests return 401.
- Queue lookup found a candidate in 61.8 ms, eligibility took 603.9 ms; JIT off.
  History probes took 2.9–21.3 ms. These are individual read-only observations,
  not a sustained concurrent-agent benchmark.
- Existing stopped shift-monitor and mail-alert services remain inactive.

## Remaining acceptance

NOT TESTED after deployment: real two-way audio, real classification accuracy
under the shorter budget, real recordings and multiple human agents. No new
PSTN call was initiated by the deployment or verification tools.

The controlled one-agent pilot is ready for the user to resume after refreshing
the page. A solo agent remains at 1:1; adaptive overdialling still requires its
measured sample/handoff and group gates. The prior NO-GO for unrestricted
production overdialling remains until real acceptance and performance evidence
justify broadening the pilot. This receipt does not certify zero defects or
regulatory compliance.
