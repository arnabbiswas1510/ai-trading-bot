# Persistent manual-page control of the IBKR trading login

Date: 2026-12-30
Status: Accepted

## Context

The operator cannot trade through a personal IBKR login while the automated
Gateway holds the competing trading session. Disconnecting one API client is
insufficient: the Gateway itself remains logged in and the executor reconnects.
The operator explicitly approved stopping the Gateway and its connected bot
services, accepting paused monitoring and automatic exits. Before implementation
was delivered, the operator clarified that disconnect is temporary: the scheduled
6 a.m. New York restart must reconnect automatically if they forget. Broker-held
orders must not be cancelled.

Read-only production inspection found the installed user cron calls
`restart_6am.sh`, and Watchtower includes stopped containers but does not revive
them. Both scheduled startup and image replacement must respect intentional
disconnection. No production service was stopped while authoring this change.

## Decision

Persist desired connection state, monotonic revision, durable request IDs,
controller observation and safe-idle acknowledgment in the existing shared
control SQLite database. This is independent of `live_entries_enabled`, the
saved purchase default, ownership and strategy parameters. Never toggle those
properties as a side effect of reconnecting.

Expose confirmed Connect/Disconnect commands under the existing protected
manual-site boundary, with same-origin/versioned-header checks, strict typed
payloads, explicit acknowledgements and revision checks. Duplicate request IDs
cannot replay or reverse a later choice. Unknown/incomplete manual orders and
accounting/recovery must be resolved before disconnect; protected operations
holding the shared lock can reject a competing request.

On Disconnect, fence new manual and automatic entries immediately. The executor
finishes its current execution operation, reaches an explicit safe boundary,
disconnects its API, marks itself unready and acknowledges the revision.
Acknowledgments are tied to a unique executor-process identity, registered under
the operation lock before any broker connection. A restarted process cannot
inherit an older process's permission to be stopped.
It parks rather than automatically reconnecting. The controller stops the
executor, observer, then Gateway, and confirms all three stopped. An unresponsive
executor that has not acknowledged safe idle is an error, not permission to
force-kill an order operation.

On Connect, start the Gateway and connected services. A running container or
open socket is not proof of an authenticated account: Connected also requires
fresh post-start broker-connected and manual-worker readiness evidence. A login
approval may still be necessary. The operator must log out of the personal IBKR
trading session before reconnecting. After reconnect, normal startup
reconciliation precedes normal trading; a previously enabled entry permission
may resume and the confirmation explicitly says so.

Only a dedicated, network-isolated gateway controller receives the host Docker
socket. Its implementation accepts fixed inspect/start/stop/restart-policy
operations for the named Gateway, executor and observer, validates Compose
identity, and never runs arbitrary container commands or broker order methods.
The web container has neither Docker access nor brokerage access. **The Docker
socket is still host-root-equivalent authority**, not made unprivileged by an
application allowlist: protect the controller image and deployment access.

The three controlled services do not autonomously restart after host reboot.
The controller is their recovery supervisor and only starts them when persisted
intent permits. First-use bootstrap adopts an already-running Gateway; a stopped
Gateway is not logged in merely because a new control database was created.
Ordinary deployment serializes with controller actions and preserves OFF.
The scheduled morning `--restart` is the deliberate exception: under maintenance
it records a new ON revision, journals the request, invalidates old readiness and
restarts the services. It does not grant entry permission or change management.
Watchtower/autoheal exclusions prevent competing lifecycle authorities.
Do not remove the persistent control volume.

## Status and limits

Requested intent, pending transition, confirmed local connection state, controller
failure and stale observations remain distinct. A controller report older than
30 seconds is unavailable. Controller liveness and accepted lifecycle observations
have separate timestamps: a heartbeat cannot refresh an old Connected or
Disconnected observation. Connected evidence must be at most 90 seconds old and
newer than the current request/process startup. A stopped local Gateway does not
prove that IBKR has already released its remote session; allow the broker time to
settle the logout.

Disconnect pauses bot monitoring, bot-managed exits, manual-site execution and
broker observation. The toggle does not cancel broker-held stops or other orders;
they may still fill under broker rules. Research services and the web page can
remain up, but missing observations are real gaps, not healthy calibration data.
The main dashboard's entry-permission switch remains a different control:
entry OFF is protect-only while connected; gateway OFF intentionally removes
that monitoring.

No Supabase migration or new secret is required. New local tables initialize
idempotently. Missing/unreadable state or failed lifecycle actions surface an
error rather than silently reconnecting. Do not use raw Compose startup or an
uncoordinated external restart job to override the controller.

This is operational control, not a parameter selected from trading returns; no
provisional trading-parameter entry is needed. Current operation and deployment
are documented in `docs/manual_trading.md`, `docs/ibkr_totp_setup.md`,
`docs/configuration.md`, `docs/trading_control.md` and `README.md`.
