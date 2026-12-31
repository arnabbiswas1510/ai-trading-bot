# Configuration Reference

Every tunable parameter, its default, and what changing it does to trading behaviour.

All configuration is environment-driven (`.env` or Docker environment). **No strategy
parameter requires a code change.**

> **Shared constants.** `MAX_POSITIONS`, `STOP_LOSS_PCT` and `COOLING_OFF_DAYS` are defined
> once in `config.py` and imported by every module that trades — including the manual
> `force_buy.py`, `force_sell.py` and `rotate_positions.py` tools. They previously carried
> divergent defaults per file, which meant a manual buy attached a different stop than the
> agent would have. A regression test enforces agreement; see
> `tests/test_max_positions_config.py`.

---

## Credentials

| Variable | Required | Notes |
|---|---|---|
| `SUPABASE_URL` / `SUPABASE_KEY` | yes | Cloud state store |
| `FMP_API_KEY` | yes | Fundamental data, screening/research prices, and the **fallback** live price for held positions when IBKR has no mark (exit logic and dashboard price positions from IBKR first — see `decisions/2026-09-04_ibkr-first-live-pricing.md`) |
| `OPENAI_API_KEY` | yes | Trigger evaluation; without it every trigger is rejected `NO_AI_SCORE` |
| `IBKR_LIVE_USER` / `IBKR_LIVE_PASS` / `IBKR_TOTP_SECRET` | yes | Gateway login — see [IBKR TOTP setup](ibkr_totp_setup.md) |
| `IBKR_ACCOUNT` | conditional | **Required if more than one account is visible under the login** — both live (`U…`) and paper (`DU…`), *or* two live accounts. The agent trades and prices this account only and ignores all others; with multiple accounts it refuses to guess. Setting it is also what lets pricing fall back to `reqPnLSingle` for the right account (see [sell logic](sell_logic.md)) |
| `IBKR_FLEX_TOKEN` / `IBKR_FLEX_QUERY_ID` | optional | Cash-flow reconciliation. Token expires annually |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_IDS` | optional | Alerts. Optional to the *bot*, but this is the only channel that tells you a trade happened — see [Alert-channel health](#alert-channel-health) |

TradingView requires no credentials.

**Broker inventory safety is not optional.** Order safeguards and reconciliation
request completed positions for the selected `IBKR_ACCOUNT`, with a fixed
10-second request timeout (the connection's previous timeout is restored
afterward). No environment variable disables the signed-inventory check.
Open-order requests and cancellation acknowledgements also use fixed 10-second
bounds. These are execution-safety deadlines, not trading thresholds or
environment-overridable options. Unknown inventory or an unexpected short blocks
new orders; reconciliation stops further balance/ledger writes rather than
hiding the discrepancy. See
`decisions/2026-09-30_broker-confirmed-sell-safety.md` and
[sell logic](sell_logic.md).

## IBKR login connection control

The manual page's gateway intent is persisted in `gateway_control` and its
request journal `gateway_requests` inside `TRADING_CONTROL_PATH`, not in `.env`.
It is independent of the saved entry permission. Existing running installations
are adopted; a stopped Gateway on first controller use does not log in
automatically. Preserve the `trading-control` volume across deployment.

A manual Disconnect lasts until Connect or the scheduled **6 a.m. New York**
restart. `restart_6am.sh` invokes the shared helper with `--restart`, which
atomically records connected intent inside its maintenance fence before restarting
services. Ordinary deployment does not do this. The morning reconnect never
changes entry permission or purchase management, and login approval can still
delay actual readiness.

Only the isolated gateway controller receives the Docker socket. The web and
execution containers do not. The controller validates the expected Compose
project using `GATEWAY_COMPOSE_PROJECT` (the deployment's project identity;
default `ai-trading-bot`) and fixed service names. This is non-secret deployment
identity, not a trading parameter or permission to control arbitrary containers.

Controller observations older than **30 seconds** are unavailable. Connected
status requires broker-connected and manual-worker evidence at most **90 seconds**
old and newer than the current request/executor start. These are fixed safety
checks, not environment-overridable strategy thresholds. No new Supabase
migration, password or broker credential is introduced. See
`decisions/2026-12-30_manual-ibkr-connection-control.md` and
[manual trading](manual_trading.md) for the confirmation and downtime contract.

The controller polls every **2 seconds** and publishes an independent heartbeat
every **3 seconds**. It waits at most **120 seconds** for a safe executor boundary
before reporting an error rather than force-killing writes, and **300 seconds**
for login/readiness before reporting a timeout. Connection-retry backoff checks
intent at least every **5 seconds** at safe retry boundaries, never inside an
order's broker sleep. Docker stop grace is **30 seconds** for Gateway/executor
and **90 seconds** for the observer; the controller itself has a **200-second**
shutdown grace so an in-flight lifecycle action can complete.

## Intraday research recording

These settings govern recording/research only, never live buy/sell thresholds.
See [Recorded intraday research](intraday_research.md) and
`decisions/2026-09-30_intraday-capture-and-approved-research.md`.

### Filesystem-backed research storage

Select `RESEARCH_STORAGE_BACKEND=local` only after completing the
[export/import runbook](filesystem_research.md). `supabase` is the compatibility
default so deploying code alone cannot strand existing research.
See `decisions/2026-10-26_filesystem-research-storage.md`.

| Variable | Purpose |
|---|---|
| `RESEARCH_STORAGE_BACKEND` | `supabase` or `local`; unknown values fail. Also set the matching GitHub Actions variable to disable cloud research reporting after cutover. |
| `RESEARCH_DATABASE_URL` | Local PostgREST origin, normally `http://research-api:3000`; required in local mode, no `/rest/v1` suffix. |
| `RESEARCH_DATABASE_KEY` | Private local service-role JWT; never the Supabase key or a browser credential. |
| `RESEARCH_POSTGRES_PASSWORD` | Local PostgreSQL administrator password, generated and held outside Git. |
| `RESEARCH_API_PASSWORD` | Separate local PostgREST authenticator password. |
| `RESEARCH_JWT_SECRET` | Local JWT signing secret shared by bootstrap and PostgREST; keep private. |
| `RESEARCH_DATA_DIR` | Host research storage root; default `/home/pom/docker/ai-trading-bot/research-data`. Archive copies on another device remain necessary. |
| `SOURCE_RESEARCH_PG_DSN` | Operator-only native PostgreSQL connection to the source during export/cleanup; not a REST URL or service-role API key. |
| `LOCAL_RESEARCH_PG_DSN` | Operator-only native PostgreSQL connection to the local import target. |

No local database or API port is published by Compose. Missing local credentials
or a database outage produces an explicit research failure, never a cloud
fallback. Live-source reads still use Supabase. Local mode retains raw research
without automatic age-based purging; watch disk usage and maintain archives.

`TRADING_RUNTIME_MODE` remains a validated **GitHub repository Actions variable**
accepting `observe` (default) or `live`. Both permit real protective execution and
the observer when the saved gateway connection intent is ON. An intentional
gateway OFF keeps those broker clients stopped; shadow, calibration and dashboard
services can remain running. Neither runtime value enables new real buys.
The local helper accepts the same compatibility setting:
`TRADING_RUNTIME_MODE=observe sh scripts/deploy_runtime.sh`.

The dashboard instead owns persistent `live_entries_enabled`, initially false.
It is not a strategy environment override or a calibration parameter.
`TRADING_CONTROL_PATH` defaults to `/app/control/trading-control.sqlite3`;
Compose pins the identical path in the web, execution and gateway-controller containers on the
dedicated `trading-control` volume. `TRADING_CONTROL_TOKEN` defaults blank,
locking API writes until a private token of at least 32 characters is configured.
Removing the token does not revoke an already saved permission. The UI polls
every 10 seconds and treats agent reports older than 90 seconds as unconfirmed.
OFF blocks automated/legacy CLI buys and replacement rotations, not bot-owned
protective exits. The separately confirmed `/manual` path works with ON or OFF;
its fixed purchase-time authority and cash reservation fence are described below.
Research results never modify the switch. See [trading control](trading_control.md)
and `decisions/2026-10-01_dashboard-live-entry-control.md`.

The production operator token is managed in Bitwarden. Normal deployment
preserves the configured `.env`, including its quoted token. When deliberately
re-rendering that file, preserve the token securely: the blank template default
would remove API access, and arbitrary vault values need valid dotenv quoting.
Never copy the token into a committed template or an approval artifact.

### Interactive calibration settings

The manual **Run daily health check** button requires the web container's existing
research database access and outbound HTTPS to `api.github.com` for this public
repository's screener workflow metadata. It introduces no new environment
variable, secret, operator token or trading permission. The optional
`session_date` query selects a NYSE trading day; the default is the latest
completed session. The browser allows 60 seconds per manually requested report
and does not poll this endpoint. Missing evidence is UNKNOWN, never a successful
fallback. These are diagnostic settings, not financial approval requirements.
See [daily health checks](interactive_calibration.md#daily-health-check) and
`decisions/2026-10-20_daily-calibration-health-check.md`.

The server uses fixed diagnostic bounds rather than new environment overrides:

| Daily-health bound | Value and purpose |
|---|---|
| Shared network budget | 45 seconds across sources; remaining reads become UNKNOWN when exhausted |
| Per-request timeout | 3 seconds to connect, 8 seconds to read; redirects are refused and TLS remains verified |
| Response size | 4 MiB per response; oversized or truncated responses are not assessed as complete |
| Projected session events | At most 2,000 rows; no full replay or price-history export |
| Proposal scan | At most 200 proposals; overflow is UNKNOWN, not a truncated approval summary |
| GitHub workflow runs/jobs | At most 100 per response for this repository's daily screener |
| Observer/shadow heartbeat | 10 minutes; calibration heartbeat 30 minutes |
| Persisted output during market hours | Within 10 minutes after the opening grace period |
| Simulation decision coverage | Paired buy/monitor inputs every 15 minutes from NYSE open, within the existing 120-second acquisition window; only elapsed windows are required |
| Closing simulation mark | Within 120 seconds of the tick scheduled one minute before actual NYSE close |
| Saved daily report grace | 30 minutes after the selected session closes |
| Reserved evaluation progress | Must reach each reserved trading session after its close +30 minutes, not merely finish by the final date |
| Missing/incomplete screener grace | Scheduled 21:00 UTC plus 3 hours, capped at the next NYSE open |
| Trigger freshness | Existing `TRIGGER_LOOKBACK_DAYS` calendar-day window, normally 3; freshness is not proof of screening success |

An already-blocked read can outlast the shared budget by up to its read timeout;
DNS resolution is not strictly bounded by Requests. The browser's 60-second limit
is the final safeguard, so an unavailable source does not guarantee that a partial
report always returns. GitHub's run-creation windows cannot certify reruns of older
runs created outside those windows; the report discloses that limitation.

The private `intraday_calibration_settings` singleton, edited through the
authenticated research inbox, controls research scheduling rather than live
trading. Defaults: `enabled=true`, `training_sessions=5`,
`evaluation_sessions=5`, `max_candidates=16`, `risk_policy=null`.
Each window accepts 1-40 sessions, their sum cannot exceed 60, and candidate
budget accepts 1-32. The worker polls every 300 seconds, uses a 900-second cycle
deadline and an 1800-second exclusive lease. These limits do not measure how
much financial evidence is sufficient.
Automatic trials change one supported numeric field at a time, initially by
5% of its current value in either direction (a zero value uses 1% of its
allowed range). Scores move by at least one integer point. A deterministic
rotation based on the training input chooses the bounded subset so the same
directions are not permanently omitted. Explicit approved requests take priority.

`disable_market_gate: true` is an explicit **research experiment field**, not an
environment variable or live configuration override. It defaults to absent
(recorded gate retained), requires investigation approval in the inbox, and
runs one isolated, non-deployable comparison without numeric neighbors. The
configured session counts and risk policy are unchanged; a zero-trade reference
still fails the minimum-position requirement. Relaxed market thresholds are not
supported. No change to `.env` or `MARKET_DIRECTION_FILTER_ENABLED` is required.
See [activation and limits](interactive_calibration.md#research-only-market-gate-comparison)
and `decisions/2026-12-10_research-only-market-gate-comparison.md`.

Reviewed research leads in `research/calibration_hypotheses.py` are inserted once
into the durable inbox. The November +3% Phase 2 arming request carries its
historical provenance into its campaign; old observations do not count as future
evaluation. Restarting does not reset a rejected, deferred or consumed request.

Candidate net profit must be **strictly greater than $0 after modeled costs**,
in addition to the frozen policy's relative-improvement and risk requirements.
This is a mandatory eligibility rule, not an optional environment override.
An incomplete final window becomes inconclusive at the next exchange session's
open; the publication grace never adds evaluation sessions. A ready recommendation
pauses new selection for operator review (`awaiting_approval`).

Research and approved artifacts support `exit_config.prove_it_p2_arm_gain_pct`
in the inclusive range `0.005` to `0.10` (fractions). Its environment name is
`PROVE_IT_P2_ARM_GAIN_PCT`; the default remains `0.02`. The seeded `0.03`
experiment does not change live settings. Other Prove-It bands/floors and the
trailing ladder remain outside the calibration allowlist.
See `decisions/2026-12-04_evidence-led-profitable-calibration.md` for why.

`risk_policy` must be explicitly provided and frozen before evaluation to permit
a deployment recommendation. See [the policy fields and workflow](interactive_calibration.md).
The existing `INTRADAY_SUPABASE_KEY`, `TRADING_CONTROL_TOKEN`,
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_IDS` are reused; no additional trading
permission or financial threshold is inferred. Approved numeric settings are
packaged separately from secrets and applied only through the operator workflow.
`approved_strategy.env` loads after `.env` for the execution, observer, shadow,
calibration and web services. Its committed inactive version contains no
assignments. `approved_strategy.json` binds an approved artifact; neither file
contains credentials. A host-local `.approved_strategy_activated.json` marker
prevents accidentally removing an active overlay. The position dashboard uses
the backend's deployed scale-out settings and armed-exit deadline.
See `decisions/2026-10-03_interactive-self-calibration.md`.

Production has an explicit operator-approved override, saved on 2026-10-04:
five training sessions, ten future evaluation sessions, sixteen candidates;
at least ten fully completed positions in **each** strategy and ten distinct
evaluation sessions; at least $1,000 modeled after-cost improvement; at most
one percentage point additional maximum drawdown and $100 additional worst
completed-position loss; at least three positively contributing tickers, with
no ticker exceeding 50% of total **positive** ticker improvement. Defaults above
remain unchanged. These exploratory limits do not establish statistical
confidence or authorize a live change. See
`decisions/2026-10-04_calibration-readiness-and-exploratory-policy.md`.

Calibration risk diagnostics use fixed, versioned calculation conventions, not
live environment settings: 252 return periods per year; historical three-month
Treasury yields with a strictly-prior-session date and maximum seven-calendar-day
age; simple ACT/365 accrual; two daily returns for dispersion and twenty for
empirical 95% tail metrics. Short-sample warnings at 30 and 252 daily returns are
not approval gates. There is no 0% risk-free fallback. Treasury access requires
outbound HTTPS from the calibration worker but no new API secret. Frozen source
data and methodology are retained in the existing proposal artifact. These
diagnostics do not change any research-policy or live-trading thresholds.
The reference source is explicitly FRED `DGS3MO` (Federal Reserve H.15 Treasury
three-month constant-maturity yield), from `fred.stlouisfed.org`. Requests use
normal TLS verification, an eight-second timeout, a 2 MiB response cap, at most
three calendar years and a 31-day lookback. There is no automatic alternative
series or certificate-verification bypass.
Enable diagnostic retries by applying
`migrations/20261003_refresh_calibration_risk_diagnostics.sql` before deployment.
One pending unapproved campaign is retried per enabled research cycle; there is
no separate retry toggle and no automatic rewrite of approved artifacts.
See [risk metric definitions](interactive_calibration.md#risk-adjusted-benchmark-metrics)
and `decisions/2026-10-03_calibration-risk-metrics.md`.

The independent observer has CLI-only connection controls: `--client-id 71`,
`--interval 300` seconds for broker snapshots, `--request-timeout 10`,
`--persist-timeout 45` for `--once`, `--max-reconnects 3` and
`--reconnect-delay 5`. It reads `IB_GATEWAY_HOST`, `IB_GATEWAY_PORT` and
`IBKR_ACCOUNT`; ambiguous accounts fail rather than being guessed.
Its default `--spool /app/logs/intraday_observer.sqlite3` is separate from
the execution recorder, and its health ID is `intraday-observer`.
`INTRADAY_SAMPLE_SECONDS` still controls the shared worker's candidate quotes.
The observer is explicitly launched independently of `INTRADAY_CAPTURE_ENABLED`,
which controls the recorder embedded in the execution agent.

| Variable | Default | Purpose |
|---|---|---|
| `INTRADAY_CAPTURE_ENABLED` | `true` | Enable passive recording; failures do not disable risk monitoring |
| `INTRADAY_SAMPLE_SECONDS` | `300` | Candidate price sampling interval, in seconds |
| `INTRADAY_RETENTION_DAYS` | `365` | Legacy cloud raw-event/candidate-membership horizon; automatic purge is bypassed for local research |
| `INTRADAY_MAX_SYMBOLS` | `250` | Sampling budget; exceeding it is a visible coverage gap |
| `INTRADAY_MAX_QUOTE_AGE_SECONDS` | `600` | Maximum age for an observation reused at a replay event |
| `INTRADAY_CAPTURE_SPOOL` | `/app/logs/intraday_capture.sqlite3` | Durable upload spool in the existing logs volume |
| `INTRADAY_AUTO_COMPARE` | `true` | Weekly actual-decision comparisons when recorded decision frames exist, independent of entry permission; cloud shadow reports are separate |
| `INTRADAY_REPLAY_MAX_DAYS` | `93` | Maximum calendar days per dashboard comparison |
| `INTRADAY_SUPABASE_KEY` | secret, `@bws` in template | Same-project service-role credential for legacy cloud research and the executor's private manual-trading tables. Compose maps it to `SUPABASE_KEY` only in execution-agent, even with local research. Never a fallback for a missing local research key. |

Apply `migrations/20260930_add_intraday_research.sql`,
`migrations/20260930_add_intraday_shadow.sql` and
`migrations/20260930_add_intraday_reporting.sql` before deployment and add
the new key to Bitwarden. The watchdog retrieves it using the
Actions bootstrap secret `BWS_ACCESS_TOKEN`; the weekly trading-state backup
does not require or use the private research key. Never
put a real key in the template. An unavailable capture database is surfaced to
the operator; it must not block protective trading actions.

Quote sampling starts with FMP `stable/batch-quote`. HTTP 402 selects
`stable/quote` for the remainder of that consumer instance; authentication and
network errors do not trigger this fallback. Each cycle has at most one request
per tracked symbol plus one entitlement probe and a cooperative fetch budget
of `min(30 seconds, INTRADAY_SAMPLE_SECONDS / 2, INTRADAY_MAX_QUOTE_AGE_SECONDS / 2)`.
Requests timeouts cannot impose a hard deadline on DNS or a trickling response.
Missing, stale or unrequested quotes and budget exhaustion remain explicit
incomplete coverage, never synthetic prices. No additional environment setting
is needed.
The shadow input reader uses the same transport, but rejects incomplete frames
rather than treating partial recorder coverage as a usable decision input.
FMP requests translate dotted A/B share classes (for example `MOG.A` to `MOG-A`)
and resolve quotes back to the unchanged internal ticker with explicit provider
provenance. Shadow histories use the same translation. No environment override
is needed. Candidate pagination uses both real `daily_triggers` key columns,
`triggered_at` and `ticker`, not a nonexistent `id`.
Shadow initialization parses only the required numeric `NetLiquidation` tag;
textual USD account tags remain preserved raw, not coerced into money.

The independent watchdog and weekly backup use the GitHub Actions repository secret
`BWS_ACCESS_TOKEN`, not duplicated application secrets. This bootstrap
token must grant read access to Bitwarden project `ai-trading-bot`; it belongs
in Actions, not `.env.template`. The workflow installs checksum-pinned `bws`
2.1.0. Both jobs resolve `SUPABASE_URL`, `INTRADAY_SUPABASE_KEY`, `TELEGRAM_BOT_TOKEN`
and `TELEGRAM_CHAT_IDS` by exact name. The watchdog also requires ordinary
`SUPABASE_KEY`. The backup maps the private key to `SUPABASE_KEY` only inside its
exporter child so private manual-trading tables are included; it does not forward
the `INTRADAY_SUPABASE_KEY` alias or fall back to the ordinary key. Missing, duplicate, empty, multiline
and `@bws` values for a job's required secrets fail before that workload starts.
Secrets remain in memory and the CI
Bitwarden profile disables authentication-state caching. Host rendering and
the backup's SSH transport secrets remain separate. See
`decisions/2026-10-04_watchdog-bitwarden-bootstrap.md` and
`decisions/2026-12-31_calibration-pipeline-recovery.md`.

The shadow worker requires explicit `IBKR_ACCOUNT` (or `--account`) for
actual-account initialization, but does not connect to IBKR. CLI defaults are
`--poll 30` seconds and `--spool /app/shadow/shadow.sqlite3`; `--once` is a
diagnostic and `--new-run` explicitly supersedes a previous hypothetical run
only after its replacement's first complete input cycle validates.
The worker may prepare an in-memory account seed in the 120 seconds before the
open, retaining the existing freshness limit. It never persists an overnight
seed or treats a post-open seed as complete opening evidence.
`--queue-new-run` records one durable replacement request for the current blocked
run and exits without network access; stop the normal worker before invoking it,
then restore the normal worker to consume the request during regular market
hours. Startup input gaps wait/retry. Recoverable established-run acquisitions
retry within the existing 120-second observation window; after a genuine gap,
automatic recovery preserves the failed experiment and creates a distinct run.
There is no automatic recovery from integrity or semantic-configuration errors.
See `decisions/2026-10-05_resilient-research-recovery.md`.
`SHADOW_SOURCE_SUPABASE_KEY` is an optional separate read key for source tables;
blank falls back to the ordinary `SUPABASE_KEY`, never the local research key. No new live strategy defaults
are introduced. See
`decisions/2026-09-30_shadow-decisions-and-supervised-research.md`.

In legacy Supabase mode, the independent cloud watchdog imports `SUPABASE_URL`,
`INTRADAY_SUPABASE_KEY`, `SUPABASE_KEY` (independent operational diagnostics),
`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_IDS` from Bitwarden using the Actions
bootstrap secret `BWS_ACCESS_TOKEN`. It also uses its
built-in GitHub token with issue-write permission. It runs every five minutes
Monday-Friday during 13:00-20:59 UTC and every fifteen minutes otherwise,
checks 10-minute freshness/coverage gaps, and schedules daily reporting at
exchange close plus 30 minutes. Paired buy/monitor decisions have a separate
20-minute freshness bound because they run every 15 minutes; quote frames run
every five minutes. Weekly reports become due Monday at 08:00 New York.
`PREOPEN_CHECK` is a fixed 30-minute lead time: worker heartbeats and observer
spool readiness are checked from 09:00 New York on exchange days, through the
existing 10-minute opening grace period. This is not a premarket price-quality
certification. Explicit blocked/error shadow health is actionable even overnight.
Automatic replacement notifications use immutable run provenance and the existing
per-recipient delivery receipts; a recovery between sweeps is not missed.
Local mode uses the host-side reporter and its local research credential plus
operator-provisioned GitHub issue token. The cadence and evidence requirements
are identical; independence from a host outage is not.
The UTC window covers pre-open and regular trading in both New York DST regimes;
holiday/early-close checks remain exchange-calendar aware. Scheduling is
best-effort, not a five-minute alert guarantee. See
`decisions/2026-10-06_faster-research-watchdog.md`.
Full setup, delay/catch-up limitations and
hypothetical portfolio recovery are in [intraday research](intraday_research.md).

Integer research settings must be positive. Invalid values are logged and
disable recording/automatic comparisons instead of crashing the trading
configuration import; the dashboard exposes that configuration error.

### Where secrets come from — the `@bws` sentinel

Real credential values are **not** stored in the repo. In `.env.template` every
secret line reads `KEY=@bws`, a sentinel meaning "resolve this from the Bitwarden
Secrets Manager project `ai-trading-bot` by this key name at deploy time." Only
non-secret config (thresholds, `MAX_POSITIONS`, etc.) is a literal value in the
template.

On the production host the real `.env` is produced by `scripts/render_env.sh`,
which reads the machine-account token from `~/.config/bws/bws.env` (outside the
repo, chmod 600), pulls the vault via `bws secret list "$BWS_PROJECT_ID" -o json`,
and substitutes each `@bws` line with its value.

That token file is **shared with the other applications on this host**, so it
holds only `BWS_ACCESS_TOKEN`. An app-specific `~/.config/ai-trading-bot/bws.env`
is still checked first if you need to give this app a different token.

The listing is **scoped to a single Bitwarden project**, whose id is resolved
from the project *name* (`BWS_PROJECT_NAME`, default `ai-trading-bot`) rather
than read from the shared token file — a project id in a shared file would
belong to whichever app wrote it, and honouring it would render that app's
secrets into this `.env`. Export `BWS_PROJECT_ID` to override. This
scoping is **mandatory and fail-closed**: the machine account can have read
access to more than one Secrets Manager project, and because secrets are matched
by env-var name, an unscoped listing could resolve a same-named key from the
wrong project into `.env`; if `BWS_PROJECT_ID` is unset the resolver writes
nothing and exits non-zero. The resolver is likewise **fail-closed** on secrets: if
any secret is missing or empty it writes nothing and exits non-zero, leaving the
existing `.env` untouched. `OPENAI_API_KEY` is left blank in the template (it is
optional and not stored in Bitwarden).

This exists because live IBKR Flex and Telegram tokens were once committed to the
public repo and one was hijacked; `tests/test_no_secrets_committed.py` now fails
if any secret line is a literal or if a known-leaked token reappears in a tracked
file. See `decisions/2026-09-27_bitwarden-secret-resolution.md` for why.

### Alert-channel health

Telegram is the only alerting channel, so its own failures are made visible
rather than swallowed. Delivery failures never raise and never affect trading.

The agent runs a `getMe` self-test at startup, before connecting to IB Gateway,
and sends a boot message on success. A failure is logged loudly but is **not**
fatal: a bot trading without alerts is bad, one refusing to guard open positions
is worse.

Every failed delivery — including a completely unconfigured channel, which used
to produce no output at all — emits a `[TELEGRAM-FAIL]` marker on **stderr** and
increments a counter. After **3** consecutive failures the log escalates to
`ALARM` and states that trades are executing unannounced.

```bash
# Is the alert channel alive? (requires access to the production host)
docker logs execution-agent 2>&1 | grep TELEGRAM-FAIL
```

The same `[TELEGRAM-FAIL]` lines are also shipped to Supabase, so this question
can be answered without reaching the host at all — see
[Remote log access](#remote-log-access):

```sql
SELECT logged_at, message FROM agent_logs
WHERE level = 'ALERT_CHANNEL' ORDER BY logged_at DESC LIMIT 20;
```

Health is also persisted to `account_balances` every reconcile cycle (~15 min),
so a dead channel is visible without container access:

| Column | Meaning |
|---|---|
| `telegram_consecutive_failures` | `0` = healthy. `>0` = alerts are being dropped right now |
| `telegram_last_success` | UTC time of the last confirmed delivery; staleness = how long it has been down |

Both are advisory (`schema_guard.ADVISORY_COLUMNS`) and written as a separate
best-effort update, so a missing column degrades visibility but never blocks
trading or fails the balance sync. Apply
`migrations/20260918_add_telegram_health.sql`.

See `decisions/2026-09-18_telegram-delivery-health.md` for why.

---

### Remote log access

The execution agent writes every `print()` to a daily rotating file at
`/app/logs/execution_YYYY-MM-DD.log` (bind-mounted to the host, kept 7 days).
That file is the complete, durable record — but it is readable only from the
production host's LAN, which is frequently not where the question is being
asked.

So the **full, redacted** log is also shipped to the Supabase `agent_logs`
table, at the end of every cycle (~15 min during market hours, ~30 min
off-hours) and again on shutdown:

```sql
-- What has gone wrong recently?
SELECT logged_at, level, repeat_count, message FROM agent_logs
WHERE level NOT IN ('INFO', 'TRADE')
ORDER BY logged_at DESC LIMIT 50;

-- Replay one container run in exact emission order — the usual starting point
-- when reconstructing what the agent was doing.
SELECT seq, level, message FROM agent_logs
WHERE session_id = '20260918T093012' ORDER BY seq;

-- Which runs exist, and how noisy was each?
SELECT session_id, min(logged_at) AS started, count(*) AS lines
FROM agent_logs GROUP BY session_id ORDER BY started DESC LIMIT 10;
```

| Column | Meaning |
|---|---|
| `logged_at` | America/New_York time the line was *emitted* on the host, not when it was shipped |
| `session_id` | One container run, stamped at start. Distinguishes a restart loop from one long session |
| `seq` | Monotonic line number within the session — restores ordering when lines share a timestamp |
| `level` | `ALERT_CHANNEL` · `CRITICAL` · `ERROR` · `WARN` · `TRADE` · `INFO` |
| `repeat_count` | Consecutive identical lines collapsed into this row. `1` = not repeated |
| `message` | The redacted log line, truncated to 4000 characters |

Every line is redacted on the host before transmission: IBKR account numbers,
Telegram bot tokens, Supabase JWTs and generic `key=value` secrets are stripped.
Blank and separator-only lines are dropped, and consecutive identical lines are
collapsed so one stuck retry loop cannot fill the retention window.

#### Startup crashes

Cycle-time shipping only covers what happens *after* `TeeLogger` is installed. A
crash during **import or startup** — a bad config, a missing dependency, an
import error — happens before that pipeline exists, so it would otherwise appear
only in `docker logs` (an SSH session on the home-network host). To close that
blind spot the container runs `agent_entrypoint.py` inside
`research_entrypoint.py execution-agent`. The inner wrapper
runs the agent inside a `try/except` and, on any startup failure, writes a
single `CRITICAL` row prefixed `[STARTUP-CRASH]` — carrying the full traceback —
straight to `agent_logs` before exiting non-zero. It depends only on the standard
library and `supabase`, never on the agent code that may have failed to load, and
reads `SUPABASE_URL`/`SUPABASE_KEY` from the environment. A deliberate exit (e.g.
missing `FMP_API_KEY`) is not treated as a crash.

```sql
-- Did the last boot fail, and why?
SELECT logged_at, message FROM agent_logs
WHERE message LIKE '[STARTUP-CRASH]%' ORDER BY logged_at DESC LIMIT 5;
```

See `decisions/2026-09-27_startup-crash-shipping.md` for why.

#### Independent research diagnostics

`research_entrypoint.py` starts a separate, broker-independent diagnostic
shipper before importing each deployed Python service. It uses `SUPABASE_URL`
and the ordinary `SUPABASE_KEY` for `agent_logs`; only if that key is absent
does it use `INTRADAY_SUPABASE_KEY`. Private capture, shadow and report access
continues to require the private key. No private-table grants are relaxed.
The research-watchdog Actions workflow also imports the ordinary `SUPABASE_KEY`
from Bitwarden for this independent path.

Messages prefixed `[RESEARCH-DIAGNOSTIC]` contain only allowlisted operational
metadata, not raw exceptions or research payloads. Startup credential
presence/key family, database error codes, HTTP status, failing source locations,
blocking states and upload progress can therefore be read with the existing
operational credential. A fresh logging heartbeat is not a successful research
cycle. Delivery retries use separate bounded local spools on existing volumes;
Supabase outages delay operational-log visibility. Legacy cloud reporting has an
independent watchdog; local-mode reporting cannot detect a total host outage.
These diagnostics do not depend on `AGENT_LOG_SHIP_ALL`; cloud rows share the
existing `agent_logs` retention managed by the execution agent.

The diagnostic shipper has fixed safety bounds, not new environment settings:
512 queued rows, 4,096 outbox rows, 16,384 SQLite pages (about 64 MiB at 4 KiB per
page), and 32-row upload batches. HTTP connect/read timeouts are 3/5 seconds;
retry delays grow from 1 to at most 30 seconds. Heartbeats and repeated-error
summaries run every 60 seconds, with at most 256 tracked error signatures.
Shutdown waits at most 10 seconds and attempts a final upload, retaining
unacknowledged disk rows. A crash can lose the in-memory queue/repetition tail.
Exception inspection is bounded to six linked exceptions and 12 locations each.
If diagnostic storage fails, a worker-only direct cloud notification is attempted
at most every 30 seconds; if both disk and cloud fail, complete recovery cannot
be promised.

See [the SSH-free diagnostic procedure](intraday_research.md#diagnose-research-failures-without-production-ssh)
and `decisions/2026-10-03_independent-research-diagnostics.md`.

#### Keeping the table small

| Variable | Default | Effect |
|---|---|---|
| `AGENT_LOG_SHIP_ALL` | `true` | Ship every line. Set `false` to ship only `[TELEGRAM-FAIL]`, `CRITICAL`, `Traceback`, `❌`, `⚠️` — much smaller, much less useful |
| `AGENT_LOG_RETENTION_DAYS` | `14` | Window for `WARN` and above — what a post-mortem needs |
| `AGENT_LOG_INFO_RETENTION_DAYS` | `3` | Window for `INFO` and `TRADE` — the bulk of the volume, and the first to lose its value |
| `AGENT_LOG_MAX_ROWS` | `250000` | Hard ceiling enforced regardless of age. Age retention alone cannot bound a burst between two sweeps |
| `AGENT_LOG_BUFFER_MAX` | `20000` | In-memory lines held between flushes |

The sweep runs at most hourly. At roughly 4–5k lines/day the table settles
around 16–20k rows (~5 MB); the row ceiling caps the worst case near 60 MB.

If shipping breaks or a failure storm overflows the buffer, the oldest lines are
dropped and the drop count is itself shipped as a `WARN` row naming the local
file — a truncated view never reads as a complete one. A container restart loses
at most one cycle's buffer from Supabase; the local file keeps everything
regardless.

Apply `migrations/20260918_add_agent_logs.sql`, then
`migrations/20260918_expand_agent_logs.sql` (idempotent, works even if the first
was never applied), then `migrations/20260918_relax_agent_logs_rls.sql`. **All
three are required.** Without the third, `agent_logs` carries a policy scoped
`FOR ALL TO service_role`, and the agent authenticates with an anon-class
publishable key (`sb_publishable_…`), so every insert is rejected `42501` and the
table stays empty. Every other table in the project uses a policy with no `TO`
clause, which applies to PUBLIC; `agent_logs` now matches them. The consequence
is that shipped log lines are readable by anyone holding the publishable key, so
`TeeLogger._REDACTIONS` — which strips API keys, tokens and account numbers
before a line is ever buffered — is the primary control on their contents, not a
second line of defence. See `decisions/2026-09-18_agent-logs-rls-blocked-writes.md`.

The table is advisory in `schema_guard`: if the migration is missing, shipping
fails quietly and trading is unaffected. Because a denied `SELECT` under RLS
returns 200 with zero rows rather than an error, the guard also **probes
writability** with a sentinel insert (`ADVISORY_WRITABLE`), so a table that reads
fine but rejects writes is reported instead of passing as healthy. That finding
never blocks buys — losing logs is a visibility problem, not a risk-rule failure.

`agent_logs` is deliberately **excluded from backups**
(`supabase_backup.NOT_BACKED_UP`) — backing it up would preserve forever the rows
the retention window exists to delete.

See `decisions/2026-09-18_comprehensive-log-shipping.md` for why the full log
ships rather than a filtered subset, and
`decisions/2026-09-18_supabase-log-shipping.md` for why this is not a
tunnel or an exposed port.

---

## Portfolio and risk

| Variable | Default | Effect |
|---|---|---|
| `MAX_POSITIONS` | `5` | Concurrent positions. Also the technical screener's candidate-quota target |
| `MIN_POSITION_SIZE` | `5000` | Cash floor; below this no buy is attempted |
| `PRICE_SAFETY_RESERVE` | `1000` | Withheld per order to absorb IBKR's 15–20 min quote lag |
| `STOP_LOSS_PCT` | `0.10` | Base trailing stop from peak — the **floor** of the ATR band |
| `ATR_STOP_MAX_PCT` | `0.12` | Ceiling of the ATR band |
| `MAX_LOSS_PCT` | `0.07` | Static broker-side hard stop (entry − 7%) — the disconnect-proof max loss, in an OCA group with the trailing stop |
| `BUY_PRICE_DRIFT_TOLERANCE` | `0.01` | Reconcile overwrites the stored `buy_price` when it drifts more than this (1%) from what the lot actually cost, then resets the derived peak/proven flags and alerts. The basis comes from the **BOT fills that opened the lot**; IBKR's `averageCost` is only a fallback, and is refused outright when the symbol has been round-tripped (it then folds earlier realised losses into the open lot). Guards against a wrong fill price silently corrupting both the dashboard P&L and every `buy_price`-anchored exit rule. See [sell logic](sell_logic.md) and `decisions/2026-09-10_lot-basis-and-broker-aware-cooling-off.md` |
| `COOLING_OFF_DAYS` | `3` | Re-entry block after a sale. 3 is a measured optimum, not a default: 7 blocks 7 of the bot's 9 genuine re-entries (+$1,736.67 net, including NTRA's +$575.44 on a 4-day gap), while 0 readmits names that are still falling — 62% of blocked re-entries break the Prove-It day-0 band on their first session. See `decisions/2026-09-15_cooling-off-three-days.md` |
| `EARNINGS_BLACKOUT_TRADING_DAYS` | `3` | Defer opening a new position when its next scheduled earnings report is within this many NYSE trading days. A fresh position sits under the Prove-It stop's tight −1%/−3% floor, so an earnings gap is close to a guaranteed stop-out plus a cooling-off lockout. It is a **deferral** (the breakout re-triggers post-report), and it **fails open** on a missing/unparseable/past date so a per-name data gap never blocks every buy. `next_earnings_date` is fetched per trigger by `ai_evaluator.py` from FMP `/stable/earnings` and stored on `daily_triggers`; the local buy loop enforces the gate. Provisional on a tiny sample — see the `earnings-blackout-window` register entry and `decisions/2026-09-28_earnings-blackout-and-news-veto.md` |

**Sizing** is `min(available_cash / remaining_slots, NetLiquidation / MAX_POSITIONS)`,
recomputed before each buy. The first term spreads free cash across open slots; the second is
a **hard ceiling** — no single position may exceed one equal-weight share of account equity
(e.g. a $111,530 account with 5 slots caps each position at $22,306). The ceiling exists
because the first term alone oversizes a replacement bought into a nearly-full book: with one
slot open it pours all free cash into that name (on 2026-09-21 that sized MPC and PSX at ~$36k
vs a $22k equal-weight share, doubling two −2% stop-outs). If `NetLiquidation` is momentarily
unavailable, equity is reconstructed from cash + held market value so the cap still binds. See
`decisions/2026-09-21_equity-capped-position-size.md`. The per-position stop is
`max(STOP_LOSS_PCT, min(ATR_STOP_MAX_PCT, 2.5 × entry_atr_pct))` — so in practice 10–12%,
scaled to the name's own volatility.

Raising `MAX_POSITIONS` with a fully-invested book does **not** free capital. New slots fill
only as existing positions exit, and the book carries uneven weights until it fully turns
over.

No exit rule derives a threshold from the slot count any more. `EFFECTIVE_POSITION_SLOTS`
existed solely for the Early Dollar Stop's arithmetic and was deleted with it (FU-007 is
closed as a result) — see `docs/retired_code.md`.

---

## Buy gating

| Variable | Default | Effect |
|---|---|---|
| `TRIGGER_LOOKBACK_DAYS` | `3` | Trigger freshness window (covers weekends/holidays) |
| `MAX_PIVOT_EXTENSION` | `0.05` | Buy-zone ceiling above pivot |
| `MAX_PIVOT_BREAKDOWN` | `0.02` | Buy-zone floor below pivot |
| `MIN_VOL_SURGE_GATE` | `0.75` | Hard AI-independent volume surge floor. **Applies to `BREAKOUT` triggers only** — on `PRE_BREAKOUT*` rows the same `volume_surge` column holds a volume *contraction* ratio where lower is better, so a floor would invert selection. See `decisions/2026-08-19_volume-gate-inversion.md` |
| `MAX_PRE_BREAKOUT_PIVOT_DIST` | `0.05` | Max distance below 52W high for PRE_BREAKOUT entries; rejects speculative setups more than 5% away |
| `MIN_TRIGGER_SCORE` | `60` | Score floor, `BREAKOUT` |
| `MIN_PRE_BREAKOUT_SCORE` | `65` | Score floor, `PRE_BREAKOUT` |
| `MIN_RELAXED_TRIGGER_SCORE` | `58` | Score floor, `PRE_BREAKOUT_RELAXED` |
| `MARKET_DIRECTION_FILTER_ENABLED` | `true` | Master switch for the CANSLIM "M" buy gate. `false` is the only bypass |
| `MARKET_DIRECTION_TICKERS` | `SPY` | Comma-separated benchmarks. **Every** one must clear the buffer for a bull verdict. SPY-only since 2026-09-28 (QQQ dropped). Replaces the singular `MARKET_DIRECTION_TICKER`, which is no longer read |
| `MARKET_DIRECTION_SMA_WINDOW` | `200` | Regime lookback |
| `MARKET_DIRECTION_BUFFER_PCT` | `0.005` | Dead-band: price must exceed `SMA-200 × (1 + buffer)`. Prevents regime flapping on marginal crosses |
| `MARKET_DIRECTION_SLOPE_DAYS` | `20` | Sessions used for the SMA-200 slope test. **At least one** benchmark's SMA-200 must be non-falling |
| `MARKET_DIRECTION_MAX_STALE_DAYS` | `5` | Price data older than this is unusable → bearish |

The market filter gates **buying only** — it never forces an exit — and fails **closed** on
every error path: HTTP failure, malformed payload, insufficient history, stale data,
unhandled exception, or an empty benchmark list all yield bearish.
See `decisions/2026-08-22_market-direction-gate-spy-qqq.md`.

`backend/screener.py::get_market_direction()` (dashboard) reads the same three tuning
variables so its `execution_gate` field cannot drift from the agent's verdict.

---

## Exits

### The Prove-It Stop

The single loss-cutting rule. One question decides everything: has the position ever CLOSED
above what we paid? See `docs/sell_logic.md` for the full behaviour and
`decisions/2026-09-04_prove-it-stop.md` for the evidence.

| Variable | Default | Effect |
|---|---|---|
| `PROVE_IT_ENABLED` | `true` | Master switch |
| `PROVE_IT_P1_DAY0_PCT` | `0.01` | Phase 1 band below entry on the entry day |
| `PROVE_IT_P1_LATER_PCT` | `0.03` | Phase 1 band below entry from day 1 onward |
| `PROVE_IT_P1_DAY0_LAST_DAY` | `0` | Last day the tighter Phase 1 band applies |
| `PROVE_IT_P2_ARM_GAIN_PCT` | `0.02` | Peak gain that arms the Phase 2 give-back floor |
| `PROVE_IT_P2_FLOOR_PCT` | `-0.01` | Floor relative to entry; **negative = below entry** |
| `PROVE_IT_BACKSTOP_SLACK_PCT` | `0.01` | How far *wider* the **Phase 2 armed** resting order sits (Phase 1 no longer uses it — see below) |

Two of these are counter-intuitive and were measured, not guessed:

- **`PROVE_IT_P1_LATER_PCT` is wider than `PROVE_IT_P1_DAY0_PCT`.** Holding the tight day-0
  band through day 1 costs roughly $1,500–2,000 in clipped winners across the 30-trade
  sample. Day 0 is the only day on which the failing and working populations separate.
- **`PROVE_IT_P2_FLOOR_PCT` must stay negative.** An exact-breakeven floor flushes any
  position that pokes green and immediately retests entry, forfeiting +$1,189 on CPAY alone.

`PROVE_IT_BACKSTOP_SLACK_PCT` applies **only to the Phase 2 armed floor** now, where
the resting order sits one slack below the give-back floor. **It no longer applies in
Phase 1.** Until 2026-09-26 it also parked the Phase 1 resting order 1% *below* the band
so the bot-side armed exit fired first; that page then read *"Reducing it to 0 lets the
broker fire first, which loses the ~$600 the armed exit is worth across the sample."*
That claim is **superseded**: re-measured on 66 closed trades (up from the earlier
sample), resting the Phase 1 stop **at** the band — IBKR firing first — is worth
**+$1,526** and cuts the worst single loss from −$1,418 to −$1,150, because the resting
order fills at the band on an overnight gap or intraday touch that the 15-minute poll
missed (ECO/TNK, 2026-09-22). Phase 1 is now broker-primary. See
`decisions/2026-09-26_phase1-broker-primary-stop.md`.

**In Phase 1 that resting order is a static `STP`, not a trailing order.** Expressed
as a trailing percentage it becomes an IBKR `TRAIL` whose anchor ratchets up with
the high-water mark, so the level drifts above entry and the loss cap fires as a
profit-taker — SMTC was sold at entry +0.76% by an order intended to rest at
entry −2.0%. Phase 1 is carried by `hard_stop_price()`; `prove_it_trail_pct()`
returns `None` for it. See `decisions/2026-09-18_phase1-static-backstop.md`.

### Partial scale-out

| Variable | Default | Effect |
|---|---|---|
| `SCALE_OUT_ENABLED` | `true` | Master switch for the partial scale-out rule |
| `SCALE_OUT_TRIGGER_PCT` | `0.04` | Peak gain that triggers the one-time partial sell (+4%) |
| `SCALE_OUT_FRACTION` | `0.33` | Fraction of shares sold at the trigger (33%) |

The first time a position's **peak** gain reaches `SCALE_OUT_TRIGGER_PCT`, the agent sells
`SCALE_OUT_FRACTION` of the shares at market and lets the remainder ride the unchanged
Prove-It stop. Fires once per position; suppressed for power-held leaders. **PROVISIONAL**
— +4%/33% was tuned on a 33-trade replay (net-free, lowest harmed count) and is logged in
`decisions/provisional_decisions.json` for revisit at ≥50 trades. See
`decisions/2026-09-08_partial-scale-out.md`.

### Exit-rule shadow logger

| Variable | Default | Effect |
|---|---|---|
| `EXIT_SHADOW_LOG_ENABLED` | `true` | Master switch for the side-effect-free exit-rule shadow log |

**Measurement only — this never places, cancels or modifies an order, and no
live rule reads its output.** Every monitor cycle, the agent records to the
selected research store's `exit_shadow_log` table what the live Prove-It rule and two candidates
*would* do to each open position: **Q1** = Phase 2 arms at **+3%** instead of the
live +2% (`PROVE_IT_P2_ARM_GAIN_PCT`); **Q2** = a **5%** give-back trail from the
high-water mark instead of the live 1.5% profit-lock. It exists to feed the
`exit-parameters-proveit` and `ladder-width-runon` scheduled reviews with live,
out-of-regime evidence the 5-minute single-regime backtest cannot produce. The
writer uses an isolated private client requiring `INTRADAY_SUPABASE_KEY`, with a
five-second PostgREST request timeout. It never upgrades the global trading
client's privileges. Missing credentials, permissions or
`migrations/20260927_add_exit_shadow_log.sql` generate sanitized warnings and
independent diagnostics; research failure does not abort trading.
A live shadow only observes divergence up to
the real exit, so it captures the wick/timing side of these rules but not the
run-on upside of holding a winner past the live exit — that stays harness-only
(`--runon`). See `decisions/2026-09-27_exit-shadow-log.md` and
`decisions/2026-10-04_backup-vault-and-private-exit-shadow.md`.

### Armed exit

| Variable | Default | Effect |
|---|---|---|
| `ARMED_EXIT_TRAIL_PCT` | `0.006` | Trail distance once armed |
| `ARMED_EXIT_DEADLINE_HOURS` | `3.25` | Forced market sell if unfilled |

### Smart OCA managed exit

Drives `process_exit_requests()` — the queue-driven OCA exit fed by
`request_exit.py`. Requires `migrations/20260818_add_exit_requests.sql`.

| Variable | Default | Effect |
|---|---|---|
| `OCA_EXIT_ENABLED` | `true` | Master switch. When false the queue is ignored and the automated ladder governs every position |
| `OCA_EXIT_SETTLE_MINUTE` | `45` | Earliest minute past 09:00 ET to place legs. Avoids computing a limit off opening-auction noise |
| `OCA_EXIT_ATR_FRACTION` | `0.33` | Trail as a fraction of `entry_atr_pct` when `stop_mode='ATR_AUTO'` |
| `OCA_EXIT_MIN_TRAIL_PCT` | `0.015` | Lower clamp. Below this the trail sits inside ordinary noise and fires instantly, cancelling the upper leg |
| `OCA_EXIT_MAX_TRAIL_PCT` | `0.040` | Upper clamp |
| `OCA_EXIT_UPPER_ATR_FRACTION` | `0.50` | Upper leg as a fraction of `entry_atr_pct` above the placement price when `limit_mode='ATR_AUTO'` (the default). Larger than the trail fraction so the optimistic leg always sits further out than the protective one |
| `OCA_EXIT_MIN_UPPER_PCT` | `0.0075` | Lower clamp — keeps a quiet stock's target outside the bid/ask spread |
| `OCA_EXIT_MAX_UPPER_PCT` | `0.050` | Upper clamp — keeps a volatile stock's target reachable by a realistic bounce |
| `SMART_EXIT_FOR_RULES` | `true` | Retained switch. No automated rule uses the Smart OCA queue any more — the three discretionary Day 7+ rules that did are retired. The queue remains fully supported for manual requests via `request_exit.py`. Deliberately does **not** apply to the Prove-It Stop, Rank & Replace, or the backstops — see `docs/sell_logic.md` |
| `OCA_EXIT_DEFAULT_ATR_PCT` | `3.0` | Used when the position has no ATR on record |
| `OCA_EXIT_DEFAULT_FLOOR_PCT` | `0.05` | Hard floor below the placement price when the request sets none. **Not optional in effect** — the automated ladder is suspended for managed tickers, so this is the protection |
| `OCA_EXIT_DEFAULT_EXPIRY_DAYS` | `3` | Trading days before an unfilled OCA is closed at market |

Raising `OCA_EXIT_DEFAULT_FLOOR_PCT` widens the worst case on every managed
position, because no other stop is active while the OCA is placed. See
`decisions/2026-08-18_smart-oca-managed-exit.md`.

### Retired exit variables

`EARLY_LOSS_STOP_*`, `EARLY_DOLLAR_STOP_*`, `EFFECTIVE_POSITION_SLOTS`, `THESIS_STOP_*`,
`EXIT_MA_*`, `INTRADAY_*`, `STALE_EXIT_ENABLED` and `TRAIL_TIME_TIERS_*` **no longer exist**.
Setting them has no effect. The rules they configured are all folded into the Prove-It Stop
or into the staleness discount below. See `docs/retired_code.md` for each rule's code
footprint and the conditions under which it would be restored.

### Staleness and rotation

Staleness no longer sells to cash. It discounts the Rank & Replace margin to
`RANK_REPLACE_FAIL_THRESHOLD`, so a position that has stopped advancing is released when
somewhere better to put the money exists — not merely because it stopped moving.

| Variable | Default | Effect |
|---|---|---|
| `STALE_EXIT_DAYS` | `10` | Trading days without a new HWM before a position counts as stale |
| `STALE_EXIT_MIN_DAYS_HELD` | `7` | Earliest day a position may count as stale |
| `RANK_REPLACE_THRESHOLD` | `15` | Rotation margin, verdict `PASS` |
| `RANK_REPLACE_FAIL_THRESHOLD` | `5` | Rotation margin, verdict `FAIL` |
| `MOMENTUM_HEALTH_RS_WEIGHT` | `0.40` | Mₜ weight — relative strength |
| `MOMENTUM_HEALTH_VOL_WEIGHT` | `0.35` | Mₜ weight — volume |
| `MOMENTUM_HEALTH_SENT_WEIGHT` | `0.25` | Mₜ weight — sentiment |

### Power Hold

| Variable | Default | Effect |
|---|---|---|
| `POWER_HOLD_ENABLED` | `true` | Master switch |
| `POWER_HOLD_GAIN_PCT` | `10.0` | Gain required to arm |
| `POWER_HOLD_TRIGGER_DAYS` | `21` | Arming window (**calendar** days) |
| `POWER_HOLD_DURATION_DAYS` | `56` | Protection length (**calendar** days) |
| `POWER_HOLD_TRAIL_PCT` | `0.30` | Trail while power-held |

Disabling Power Hold re-imposes the profit ladder on winners, which caps them near +5%. The
strategy's returns are outlier-dependent; this switch has more effect on total return than
almost any other.

`POWER_HOLD_GAIN_PCT` was lowered from `20.0` to `10.0` alongside the Prove-It Stop: at 20%
the rule was unreachable, because the realised trade distribution contains no +20% runners.
At 10% it is **provably inert as shipped**. A run-on replay on 2026-09-18 found that 13 of 50
closed trades reached +10% within 21 days of entry, but the bot was still holding exactly one
of them — the `+5% → 1.5%` ladder rung sells at roughly half the trigger. Power hold at +10%
replays byte-identically to shipped at every trail width. Lowering the number alone will not
fix this; the ladder and the trigger must be retuned together, and not before slot
opportunity cost can be modelled. See `decisions/2026-09-18_runon-window-winners-run.md`.

### Trailing-stop ladder

| Variable | Default | Effect |
|---|---|---|
| `BREAKOUT_VERDICT_MIN_GAIN` | `0.01` | Day-3 PASS gain requirement |
| `BREAKOUT_VERDICT_MIN_VOL_PCT` | `0.75` | Day-3 PASS volume requirement |

Profit tiers are code constants (`TRAIL_PROFIT_TIERS`): +5% → 1.5%.

This is a deliberate first-leg profit lock rather than a late-stage winner ladder. See
`decisions/2026-08-22_hwm-profit-lock-arm-5pct.md` for why.

The ladder has a second input: the Prove-It Stop feeds it a percentage that pins the resting
broker order onto the current Prove-It level. Because the ladder only ever tightens, that
turns a percentage trail into a fixed price floor.

---

## Fundamental screener

| Variable | Default | Effect |
|---|---|---|
| `MIN_QUARTERLY_EPS_GROWTH` | `20` | Diluted EPS QoQ % — the strongest CAN SLIM signal |
| `MIN_ANNUAL_EPS_GROWTH` | `25` | Diluted EPS YoY TTM % |
| `MIN_REVENUE_GROWTH` | `15` | Revenue YoY TTM % — blocks cost-cutting posing as growth |
| `EXCLUDED_SECTORS` | `Finance,Real Estate,Utilities` | Set empty to disable |

Hard-coded floors: price > $15, 30-day average volume > 250,000, market cap > $300M,
`is_primary` listings only.

---

## Technical screener

| Variable | Default | Effect |
|---|---|---|
| `SMA_WINDOW` | `50` | Trend filter period |
| `VOLUME_AVG_WINDOW` | `50` | Volume baseline period |
| `VOLUME_SURGE_MIN` | `1.50` | Breakout-bar volume multiple |
| `ROLLING_HIGH_WINDOW` | `252` | Pivot lookback (~52 weeks) |
| `PIVOT_PROXIMITY` | `0.95` | Close ≥ rolling high × this |
| `RS_MIN_GATE` | `50` | Minimum `rs_score` vs SPY. **Not a percentile** — `rs_score` is a clipped 0–100 transform of 12-week excess return, so 50 means "matched SPY" and 100 means "beat it by ≥ 10%". See [technical_triggers.md](technical_triggers.md#relative-strength). |
| `MIN_PRICE_HISTORY` | `50` | Bars required to evaluate a name |
| `FMP_HISTORY_DAYS` | `380` | Price history fetched per ticker |
| `PRE_BREAKOUT_PROXIMITY` | `0.08` | Max distance below the high |
| `PRE_BREAKOUT_VOL_MAX` | `1.00` | Volume must be **contracting** |
| `PRE_BREAKOUT_UPTREND_MIN` | `2` | Up-closes required of the last 3 |
| `RELAXED_PRE_BREAKOUT_PROXIMITY` | `0.10` | Quota-fill variant |
| `RELAXED_PRE_BREAKOUT_VOL_MAX` | `1.10` | Quota-fill variant |
| `RELAXED_PRE_BREAKOUT_UPTREND_MIN` | `2` | Quota-fill variant |
| `RELAXED_RS_MIN_GATE` | `50` | Quota-fill variant |
| `LEARNING_MIN_ROWS` | `3` | Minimum `breakout_learnings` rows before the Phase-2 penalty would activate (moot while the penalty is off) |
| `LEARNING_LOOKBACK_DAYS` | `90` | Recency window for failure-penalty learnings |
| `FAILURE_PENALTY_MAX_POINTS` | `0` | **Hard cap on the breakout failure penalty. `0` disables it.** |

**The breakout failure penalty ships DISABLED.** `FAILURE_PENALTY_MAX_POINTS`
defaults to `0`, so `adjusted_score` equals `final_score` for every trigger and
the score floors apply to the AI-evaluated score directly.

It was measured on 2026-09-17 by replaying `_compute_failure_penalty` over all
16 `breakout_learnings` rows using each trade's own entry parameters. It
returned the maximum penalty for **every** trade — all 10 winners (LPG +6.47%,
ECO +5.35%, DHT +3.47%) and all 6 losers alike. The match tolerances (±0.5, ±10,
±10, ±2) are each wider than the observed winner/loser separation on that
parameter (Δ0.15, Δ2.1, Δ4.5, Δ0.33), so a match is guaranteed rather than
informative.

Setting this above `0` re-enables the penalty and will suppress high-scoring
BREAKOUT candidates. Do not do so without first narrowing the tolerances against
real forward outcomes in `trigger_history`. See
`decisions/2026-09-17_failure-penalty-disabled.md`.

**Shadow relative-strength columns (no env vars, no behavioural effect).**
`rs_12w_return`, `rs_excess_return` and `rs_percentile` are written to
`daily_triggers` and archived to `trigger_history` purely for research. They have
no configuration knobs because nothing reads them at runtime: no buy gate, sort
order, position size or exit rule consumes them, and `final_score` is unchanged.
Apply `migrations/20260917_add_rs_percentile.sql` to enable them; without it the screener
strips them on insert with a warning and continues normally, and `schema_guard`
reports the gap as advisory only. Reviewed 2026-10-19 — see
`decisions/2026-09-17_rs-percentile-shadow-column.md`.

---

## AI evaluator

| Variable | Default | Effect |
|---|---|---|
| `AI_BATCH_SIZE` | `8` | Triggers per prompt — small batches avoid lost-in-the-middle degradation |
| `AI_BATCH_RETRIES` | `1` | Retries for tickers missing from a response |
| `HISTORY_LEARNING_MAX_TRADES` | `3` | Recent closed trades per ticker used for history-based penalty |
| `HISTORY_LEARNING_MAX_PENALTY` | `12` | Cap for history-based adjusted-score penalty |
| `PRE_BREAKOUT_SCORE_BOOST` | `0` | Optional additive boost for coil setups |

The AI rating maps to a letter grade and a `final_score` bonus: **A ≥70 (+15),
B ≥55 (+5), C ≥50 (0), D <50 (veto)**. At buy time all four entry-decision values
— `entry_quality_score`, `entry_ai_rating`, `entry_ai_grade`, `entry_final_score`
— are written onto `portfolio_positions`, and since 2026-09-28 they are **also
archived onto `trade_history` at close** so the AI's grade can be correlated
against each trade's realised return. See
`decisions/2026-09-28_archive-entry-scores-to-trade-history.md`.

---

## Managed exit tool

Used by `managed_exit.py` for manual liquidation.

| Variable | Default | Effect |
|---|---|---|
| `MANAGED_EXIT_ATR_FRACTION` | `0.40` | Trail as a fraction of ATR |
| `MANAGED_EXIT_MIN_TRAIL_PCT` | `0.008` | Lower bound |
| `MANAGED_EXIT_MAX_TRAIL_PCT` | `0.030` | Upper bound |
| `MANAGED_EXIT_FLOOR_PCT` | `0.020` | Hard floor below reference |
| `MANAGED_EXIT_DEADLINE` | `15:50` | Forced completion time (ET) |
| `MANAGED_EXIT_POLL_SECONDS` | `30` | Poll interval |
| `MANAGED_EXIT_DEFAULT_ATR_PCT` | `2.0` | Used when ATR is unavailable |

---

## Backtest cost model

Consumed by the two strategy backtesters — `research/strategy_backtest.py` and the
dashboard's `backend/backtester.py` (via `trade_costs.py`, backtest-fidelity item
#3). Commission and slippage are charged to the backtest **cash** balance only:
the equity curve, CAGR, expectancy and final equity are therefore **net**, while
each trade's `profit_loss` stays **gross** (quote-to-quote, comparable with the
`decisions/` thresholds and `research/exit_rule_replay.py`) and the exit **rules
are never perturbed** — a cost can never move a stop. Both tools additionally
report `total_commission`, `total_slippage`, `total_trading_costs` and `net_pnl`.
These values affect **backtests only**, never live trading, and the defaults are
**assumptions, not measured fill quality**.

| Variable | Default | Effect |
|---|---|---|
| `BACKTEST_COMMISSION_PER_SHARE` | `0.0035` | Per-share commission (IBKR tiered US-equity). Set `0.0065` for the roadmap's conservative ~0.65¢/share all-in figure |
| `BACKTEST_COMMISSION_MIN` | `0.35` | Per-order commission floor, `max(shares × per_share, min)` |
| `BACKTEST_SLIPPAGE_BPS` | `5.0` | Adverse slippage per fill in basis points (buys fill higher, sells lower); placeholder, not measured |

The `research/strategy_backtest.py` CLI also exposes `--commission-per-share`,
`--commission-min`, `--slippage-bps` and `--no-costs` (gross == net, for parity
with pre-cost runs). See `decisions/2026-09-29_backtest-costs-slippage.md` and
`docs/backtesting.md`.

---

## Infrastructure

| Variable | Default | Effect |
|---|---|---|
| `IB_GATEWAY_HOST` | `ib-gateway` | Gateway hostname |
| `IB_GATEWAY_PORT` | `4000` | Gateway API port |
| `LOG_DIR` | `/app/logs` | Log destination |
| `DB_PATH` | `./trading_bot.db` | Local SQLite (UI settings only) |

`READ_ONLY_API=no` must be set in the gateway container or order submission is rejected.

### Dependency manifests

Runtime and test manifests are **not** interchangeable:

| Manifest | Installed into | Adds |
|---|---|---|
| `requirements.txt` (root) | execution agent and screeners; included by the test manifest | `requests`, `pandas`, `supabase`, `httpx`, `pytest`, `watchdog`, `ib_insync`, `openai` |
| `backend/requirements.txt` | `trading-bot` container only | `fastapi`, `uvicorn`, `yfinance`, `numpy` |
| `requirements-shadow.txt` | isolated research images and web research support | Pinned research/calendar dependencies |
| `requirements-test.txt` | Daily Screener's Python 3.10 full-suite gate | Root dependencies plus FastAPI, PyYAML, PyArrow, DuckDB and exchange calendars |

The Daily Screener installs `requirements-test.txt` and runs the full suite
before the fundamental, technical and AI stages. API tests run with FastAPI
present; they are not skipped to make the gate green. Runtime agent images do
not inherit test-only web dependencies. Pure pricing logic remains independent
of web frameworks, and the import-hygiene guard enforces that narrower boundary.
See `decisions/2026-10-04_calibration-readiness-and-exploratory-policy.md`.

---

## Database schema

### Live state

| Table | Purpose |
|---|---|
| `watchlist` | Current fundamental survivors. **Truncated and rewritten daily** |
| `daily_triggers` | Today's technical triggers, enriched with scores. **Truncated daily** |
| `portfolio_positions` | Open positions and all exit-rule state. Also carries IBKR's own valuation (`current_price`, `market_value`, `unrealized_pnl`, `ibkr_synced_at`) written by `reconcile_with_ibkr()` — these are broker marks, never FMP quotes (`migrations/20260904_add_ibkr_position_values.sql`) |
| `account_balances` | IBKR cash and equity snapshots written by `reconcile_with_ibkr()` every ~15 min. `ibkr_total_value` is IBKR's authoritative `NetLiquidation`; `ibkr_cash_balance` is derived as `net_liq − positions_value` so cash + positions always reconciles to the broker total; `ibkr_own_cash` preserves the raw `TotalCashValue` for margin diagnostics. The total is **never** reconstructed as `own_cash + positions_value` — that double-counts an unsettled purchase. See `decisions/2026-09-28_anchor-account-total-to-ibkr-netliquidation.md` |
| `exit_requests` | Smart OCA managed-exit queue. Outlives the position it refers to, so it doubles as the exit audit trail (`migrations/20260818_add_exit_requests.sql`) |

### Append-only research tables

| Table | Purpose |
|---|---|
| `watchlist_history` | Point-in-time fundamental snapshots, with sector |
| `trigger_history` | Every trigger ever emitted, fully scored, plus forward-return outcomes |
| `trigger_decisions` | Every buy and skip with a reason code — the control group |
| `trade_history` | Closed trades. `profit_loss` is **gross** (no fee term); `buy_commission` / `sell_commission` hold the IBKR fees and generated columns `net_profit_loss` / `commission_complete` derive net (`migrations/20260906_add_commission_tracking.sql`). Entry provenance `entry_quality_score` / `entry_ai_rating` / `entry_ai_grade` / `entry_final_score` is archived from the position row at close (`migrations/20260928_add_entry_scores_to_trade_history.sql`) so the screener/AI grade can be correlated against the realised return; `NULL` on trades closed before that migration means *not captured*, never zero |
| `cash_flows` | Deposits and withdrawals |
| `ibkr_fills` | Every IBKR execution with its commission. Tier 1 of the sell-price ladder — the only fill record that survives an agent or Gateway restart |
| `breakout_learnings` | Post-close outcome rows fed back into screener tuning |
| `daily_notifications` | Dedup ledger for once-per-day operator alerts (`report_type`,`report_date` PK). Backs the "unfilled slots" summary so it fires once per ET day across restarts. Included in the 16-table trading-state backup inventory; reconcile restored delivery state before resuming workers. See `migrations/20260928_add_daily_notifications.sql` and `decisions/2026-12-31_calibration-pipeline-recovery.md` |

Key `portfolio_positions` columns driving exits: `hwm_price`, `hwm_date`, `stop_loss_pct`,
`entry_atr_pct`, `closed_above_entry`, `power_hold`, `exit_armed*`, `breakout_verdict`,
`highest_unrealized_pct`.

### Migrations

Apply the SQL in `migrations/` before first run. Several rules degrade gracefully but
**operate below design strength** until their migration is applied — most notably
`20260809_add_closed_above_entry.sql`, without which the Prove-It Stop cannot tell a proven breakout
from an unproven one. It fails safe by treating almost every position as *proven*, which
effectively disables Phase 1 — the tight entry-anchored band that is the whole point of the
rule. `schema_guard.py` warns loudly about this.

Until `20260904_add_ibkr_position_values.sql` is applied, the dashboard has no persisted broker
marks to render, so it prices every open position from a live FMP quote labelled
`FMP estimate — not broker` — or, where no quote is available, at cost basis labelled
`Cost basis — no quote`. Trading behaviour is unaffected: no exit rule reads these
columns, and the agent prices exits from `build_ibkr_price_map()` directly
(`ib.portfolio()`, or the `reqPnLSingle` fallback under a multi-account login).

### Row Level Security: never enable without a policy

The bot authenticates with an **anon-class publishable key** (`sb_publishable_…`),
not a service role key. RLS therefore applies to it in full. Every table works only
because its policy is `FOR ALL USING (true) WITH CHECK (true)`.

Enabling RLS on a table **without** creating a policy denies every write from the
bot with `42501`, while leaving the schema perfectly readable — so a
schema/PostgREST probe still reports the table as healthy. `ibkr_fills` and
`breakout_learnings` were in this state from creation until 2026-09-06 and were
permanently empty as a result.

`migrations/20260906_fix_rls_missing_policies.sql` repairs both and ships a query that lists
any table with RLS enabled and no policy. Run it after adding any table. See
`decisions/2026-09-06_commission-accounting.md`.

### Commissions

Until `20260906_add_commission_tracking.sql` is applied, commission columns do not exist.
The agent degrades gracefully — commissions are written by a follow-up `UPDATE`,
never inside the position or trade insert, so a missing column can never fail a
buy or lose a closing record. The dashboard shows gross P&L marked `*` in that
state.

A commission that IBKR has not reported is stored as **NULL, never 0**. Zero is
indistinguishable from a free fill and would overstate net P&L by exactly the
amount that was missed. Any trade with an unknown fee on either leg renders with
`*` and is excluded from "complete" totals.

---

## Deploying the dashboard

The compiled React bundle ships **inside** the `trading-bot` image. Stage 1 of
`Dockerfile` runs `npm run build`, which ends in `scripts/verify-build.mjs` — that
script greps the compiled output for a list of feature fingerprints and exits
non-zero if any are missing, so a partial or stale bundle fails the image build
rather than reaching production.

**Never bind-mount a host directory over `/app/frontend/dist`.** Because `dist/`
is in `.gitignore`, a host copy is never refreshed by the deploy's
`git reset --hard origin/main`. The mount shadows the freshly built assets and
the dashboard serves whatever bundle was last compiled by hand on the box —
indefinitely, and with no error anywhere. The image build, the registry push and
the container restart all report success while the UI stays frozen.

`deploy_to_server.yml` asserts against this after every deploy: it reads
`/api/version` and fails the job if the served `git_commit` does not match the
commit checked out on the server.

To confirm what is actually running:

```bash
curl -s localhost:8000/api/version
```

---

## Changing parameters safely

1. Edit `.env`
2. `docker compose up -d` to restart the affected services
3. Confirm the value took effect in the agent log at the next cycle
Strategy parameters in this repository were selected via paired stationary-block bootstrap
across two independent universes, not by single-path optimisation. Changing one on the basis
of a single backtest run — or a handful of live trades — is how a strategy gets overfitted.
The ADRs in `decisions/` record what was tested, what was rejected, and why.
# Manual trading configuration and purchase management

The standalone `/manual` site uses existing Cloudflare Access, HTTPS and restricted
direct backend access in BOTH modes, with no additional password. Anyone with
site access can confirm real orders. The dashboard's `TRADING_CONTROL_TOKEN`
is unchanged and independent; no new secret or calibration setting is required.

Manual trading requires explicit `IBKR_ACCOUNT`, service-role Supabase access,
the original ownership migration followed by
`20261211_standalone_manual_trading.sql`, and matching protocol-2 web/executor
images. Persist `TRADING_CONTROL_PATH`: it stores modes, requests, fixed-policy
mirrors, fills, cash reservations and protective identities. Initial mode remains
CALIBRATING. Confirmed mode changes affect only NEW purchases; existing policies
and protection never change. Old unresolved handovers/orders require reconciliation.

The host `SUPABASE_KEY` remains the ordinary credential for other services.
Compose overrides that name only inside `execution-agent` with the resolved
`INTRADAY_SUPABASE_KEY` from the host `.env`; keep this existing Bitwarden secret
server-side and for the same `SUPABASE_URL` project. Missing/empty input fails
Compose configuration, with no ordinary-key fallback. Nonempty values still need
valid service-role permissions; `@bws` is only a template sentinel.
Recreate the executor after a credential change, preserving its control volume
and gateway session. Its own diagnostics now use this private credential too;
the watchdog and other services keep their existing independent key selection.
See `decisions/2026-12-14_executor-private-supabase-key.md` for why.

Protocol-2 safety limits: 60-second previews, 90-second capability/cash freshness,
five-second real-time quotes, at least $1 price, at most 2% bid/ask spread,
regular NYSE hours ending two minutes before close, whole shares and
`MAX_POSITIONS` account slots. Cash allowance is max($5, 1% of cap) and must
cover twice the broker fee estimate; purchase reservations persist through two
completed subsequent trading sessions and fence automatic entries until released.
Sales require whole shares within fresh account inventory and separate explicit
confirmation. Limits are not profit guarantees.
See [operator setup and recovery](manual_trading.md) and
`decisions/2026-12-11_standalone-manual-trading.md` for why.
