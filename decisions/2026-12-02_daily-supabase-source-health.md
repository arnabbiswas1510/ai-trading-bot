# Daily independent Supabase source-health monitoring

Date: 2026-12-02
Status: Accepted

## Context

Moving research into local PostgreSQL does not remove its dependence on live
source tables in Supabase. The cloud research watchdog deliberately skips local
research storage, so it cannot be the availability check for the remaining cloud
source. A paused source can block research even with live buying disabled.

The operator chose to retain the Free plan and add a daily authenticated health
check with failure alerts. Supabase may pause low-activity Free projects; only
upgrading to Pro guarantees no **inactivity** pause, not universal availability.
See the provider's [availability guidance](https://supabase.com/docs/guides/deployment/going-into-prod#availability).

## Decision

Add `Daily Supabase Source Health`, scheduled every day at 11:17 UTC including
weekends, with manual dispatch and source checkout from `main`. It is independent
of research backend, runtime mode, market calendar, shadow runs, screeners and
tests. It is an availability monitor, not an instruction to trade.

`scripts/check_supabase_health.py` makes an authenticated HTTPS GET to the existing
`portfolio_positions` table, selecting only `ticker`, at most one row. An empty
array is valid. Other shapes fail. Certificate verification remains enabled;
redirects are disabled. Three attempts maximum, 5-second connect / 15-second read
timeouts and 2/4-second retry delays bound ordinary transient failures. Authentication,
TLS and malformed-response failures fail immediately. There are no writes, new
tables, trading changes, provider auto-resume calls or database delivery receipts.

Reuse the existing Bitwarden project loader, its no-cache profile and GitHub
secret masking. Load only `SUPABASE_URL` and `SUPABASE_KEY` for the read; on failure
load existing `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_IDS` separately. The existing
`BWS_ACCESS_TOKEN` is the only repository secret needed; GitHub's built-in token
has issue-write permission. Local use can instead read the external environment.

Reuse the sanitized `Issues` and `Telegram` transports. Issue creation and every
Telegram recipient are attempted independently; failed reads retain exit code 1
even when alerts succeed. The fixed allowlisted `live-source-database` incident
contains no account data, provider endpoint, keys, headers or raw errors. Its
existing open issue is reused; Telegram can repeat on each failed run.

A separate GitHub-only failure job uses the same incident marker, with no checkout,
Python, package install, Bitwarden or database dependency. It covers check-job
setup, bootstrap and timeout failures and retries issue creation when the Python
transport failed. A failed alert is itself visible as failure; GitHub outages or
disabled Actions cannot be diagnosed by a workflow that never runs.

Recovery is deliberately human-closed: a subsequent successful run logs success,
does not send recovery messages, and does not close the incident. The operator
reruns the check after repair and closes the issue once the read succeeds.

## Consequences and limits

This is legitimate minimal source-health traffic, **not a guarantee against
Free-plan pauses**. GitHub schedules can be delayed; scheduled workflows in
public repositories can be disabled after 60 days without repository activity.
It cannot monitor its own absence, prove other tables or write access healthy,
verify production credentials/networking, or prove collection/calibration progress.
The existing dashboard health check remains necessary. No paid-plan change or
production deployment is implied by authoring this feature.

Operational commands and recovery steps live in
[`docs/filesystem_research.md`](../docs/filesystem_research.md#daily-supabase-source-health).
The dashboard distinction is documented in
[`docs/interactive_calibration.md`](../docs/interactive_calibration.md#daily-health-check).
