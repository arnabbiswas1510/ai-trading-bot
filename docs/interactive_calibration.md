# Interactive self-calibration

## Productive evidence, not a countdown

Calibration waits for recorded opportunities, not just elapsed dates. If a
training window contains no candidate inputs and no starting holdings, the
worker reports `waiting_for_data` and does not launch a parameter search.
Existing holdings can still support exit-rule research without new candidates.
Check screening success and trigger freshness before interpreting this state:
a legitimate scan with no qualifying stocks is different from a failed scan.

During a frozen evaluation, empty days remain in the original window. The
worker reports missing opportunities, retains actual zero results and sends a
deduplicated notification; it does not extend the dates, reset the portfolio or
silently select another candidate. Session progress therefore never substitutes
for completed simulated trades or positive after-cost profit.

The current settings require five training sessions and ten later evaluation
sessions, plus the configured completed-position and risk requirements.
Future evaluation tests a chosen rule on data not used to select it. It cannot
guarantee profit or promise a go-live date. Diagnostic-only experiments cannot
approve deployment even after their evaluation finishes.

Before publishing images, CI runs the same complete **Python 3.10.22 /
pytest 9.2.0** test gate used by daily screening. The Python version is fixed
in both workflows; `requirements-test.txt` pins pytest. Local compatibility
claims require that same combination, not just a passing newer Python.
Tests patch the canonical `execution_agent` module rather than its forwarding
proxy so pytest cleanup restores the real attributes. Cash timeouts handle
both built-in and `asyncio.TimeoutError`, which differ on Python 3.10.
Recovery requires applying the patch, a successful screening
run, and fresh inputs observed by the shadow worker; a green container or a
healthy heartbeat alone is insufficient. No live permission or research evidence
is reset. See `decisions/2026-12-31_calibration-pipeline-recovery.md` for why.

The **Calibration > Review & approve** tab is the decision point between automatic
research and live strategy changes. The bot searches supported parameter
settings, tests a frozen candidate on future recorded observations and brings
the result here. It does **not** change live settings or enable real buys.

## What finishes, and what changes the bot

The objective is a **profitable candidate after modeled costs**, not merely a
smaller loss than the reference strategy. Strictly positive candidate net profit
is mandatory, alongside all existing improvement and risk limits. Marked open
holdings are included, so this is not entirely realized cash.

Each frozen campaign has a visible evaluation end date and one outcome:
**qualified** (awaiting your decision), **no change**, **research complete**
(a non-deployable rule comparison), or **inconclusive**
(insufficient or unusable evidence). Ten future sessions does not guarantee ten
completed positions or a profitable result. The window is never extended until
it passes. Missing final evidence has a publication deadline at the next exchange
session's open; this grace adds no new evaluation observations.

A qualified recommendation pauses new campaign selection until you approve,
reject or defer it. Approval produces a specific deployment artifact; it does not
deploy itself or enable real entries. After your decision, enabled research can
continue with later campaigns. The search cannot promise to find a profitable
strategy, but it must say exactly what finished and what prevents deployment.

### Building on existing research

The November exit review is retained as the prioritized research request
`review-2026-12-04-proveit-arm3`: test arming Phase 2 protection at +3% rather than
the +2% default. `research/calibration_hypotheses.py` seeds the approved numeric
investigation once. Existing rejection, deferral and enrollment decisions survive
restarts; the worker does not erase or reauthorize them. Requested candidates are
considered before ordinary numeric neighbours, within the same training budget.

The request and campaign show the original ADR, 68 historical sale rows,
limitations and rationale. Those historical observations select a hypothesis;
they **never count as unseen evaluation sessions or contribute dollars to a new
campaign's results**. The candidate must still pass a fresh current-engine
comparison, with partial sales, protective floors, costs and occupied slots
represented by the supported replay.

Existing records stay available after an upgrade, but old frozen experiments
cannot be reinterpreted under new engine fingerprints. New engine support needs
compatible recording and new future evaluation; retaining knowledge does not mean
silently stitching incompatible runs together.
See `decisions/2026-12-04_evidence-led-profitable-calibration.md` for why.

Research uses the explicitly selected storage backend. After the
[filesystem migration](filesystem_research.md), all campaign evidence,
settings, approvals, audits and reports live in local PostgreSQL, not Supabase.
The dashboard and worker use the same transactional functions and preserve
existing approval requirements. Live source data and the real-entry control
are unchanged. Local reports cannot detect a complete outage of their own host.
See `decisions/2026-10-26_filesystem-research-storage.md`.

## Follow the process in the dashboard

Open **Calibration** in the sidebar. This page reads research services separately
from the real portfolio and remains accessible if the real-portfolio API fails.
Each unavailable source has its own error; missing data never becomes a zero
balance, zero trades, or a successful evaluation.

| Tab | What it shows |
|---|---|
| Overview & health | Manual daily pipeline health check with stage-specific evidence and next steps; collector and simulation heartbeats, latest persisted output, pending/dropped records, research blockers, risk-policy availability, pending reviews and the selected campaign's reserved dates/progress |
| Benchmark detail | Recorded rules versus the frozen candidate for the same training or future-evaluation window; after-cost equity change, sampled drawdown, fees, position counts, exact parameter differences, ticker contributions and frozen risk limits |
| Simulated activity | Recorded reference-run holdings, simulated fills, buy/hold/skip/exit decisions and actual saved equity marks, with ticker filtering and older-cycle pages |
| Review & approve | The existing authenticated inbox, durable feedback, research requests, policy settings and separately approved deployment artifacts |
| Recorded-input tools | Existing manually requested replay comparisons and exports; these remain available through Backtester too |

Use the campaign selector to inspect a particular experiment. **Open this proposal
in the review inbox** carries that selection into its feedback and approval
controls. Unsaved inbox drafts and the memory-only token survive switching
Calibration tabs, but not leaving the page. A pending inbox action locks campaign
selection. Clear the token explicitly when finished.

Existing worker-health and campaign summaries refresh every 30 seconds; the daily
health-check report refreshes only when its button is pressed. Simulated activity
is a manual-refresh snapshot, with 50 recorded cycles per page. Each cycle may contain
many fills or none. Older pages stay inside the same published sequence boundary;
**Refresh newest page** explicitly starts a new snapshot. Holdings describe the
latest verified checkpoint within that boundary, not the older page's date.
Actual equity marks are charted only for the displayed page. A recorded gap
breaks the curve; missing event sequences fail visibly, and a pruned older prefix
is labelled incomplete. Exports contain the selected private evidence or activity
page, not a reconstructed full trading history.

Captured dates are **not** necessarily complete usable training sessions.
A heartbeat is **not** proof of decision coverage. Closed-position counts belong
to one reference simulation run, not the live account or the frozen challenger.
Training gains selected the candidate; they are not independent validation.
Interim evaluation gains cannot authorize early approval. Reports and campaigns
may overlap: never add their dollar results together.

The benchmark view displays the risk policy fixed at selection time, including
worst-loss and concentration checks. The review inbox still checks the current
artifact and approval requirements; passing displayed numbers alone is not
authorization. An approved artifact is **not** evidence that it has been deployed.
The page does not certify current executor deployment.

See `decisions/2026-10-03_unified-calibration-dashboard.md` for why.

## Daily health check

The separate **Daily Supabase Source Health** Actions workflow checks the remaining
live-source database at 11:17 UTC every day, including weekends, even when research
uses local PostgreSQL and live buys are disabled. It performs a minimal authenticated
read and alerts on failure; it does not test calibration progress or replace this
dashboard check. Its incident stays open until a human confirms a successful
rerun and closes it. See [source-health operations and Free-plan limits](filesystem_research.md#daily-supabase-source-health)
and `decisions/2026-12-02_daily-supabase-source-health.md`.

Open **Calibration > Overview & health** and press **Run daily health check** after
the market closes and the daily screener finishes. Leave the date blank to inspect
the latest completed NYSE session, or select a trading-session date explicitly.
The exchange calendar handles weekends, holidays and early closes. All times in
this report are labelled New York time.

The check reads existing evidence; it does not run a screener, replay trades,
start or restart a service, change settings, approve a proposal or enable buys.
It is a manual snapshot with a visible check time, not a promise of ongoing
monitoring. Switching Calibration tabs retains the snapshot; leaving the page or
reloading it clears it. Running again clears the old result while new evidence
loads, so an old green result never stands in for an unsuccessful refresh.

| Result | Meaning |
|---|---|
| PASS | The evidence required by this stage is present and satisfies its operational checks. |
| WAIT | Work or sufficient research evidence is not complete. Read the reason; this is not success. |
| FAIL | Recorded evidence shows a failure or blocker requiring action. |
| UNKNOWN | Required evidence is missing, malformed, unavailable or beyond the bounded query. Success cannot be inferred. |

The overall result uses the most serious stage: FAIL before UNKNOWN before WAIT
before PASS. An unfinished session cannot receive an overall PASS. Each stage
shows its evidence, evidence time, scope and next step. A failed source must not
prevent other independently available stages from being reported.

**Scopes matter.** Selected-session coverage describes the day requested.
Current worker health describes the state at the time of the button click.
After-close screening and the current candidate table prepare the next session;
they cannot certify what the simulation received earlier in the selected day.
A successful rerun can restore the feed without repairing a failed historical day.

The report checks the cloud screening workflow and its individual screening
stages, candidate freshness, saved daily coverage evidence, actual recorded
simulation inputs/continuity, and calibration settings and progress. Empty
candidate cycles must not look like useful parameter comparisons simply because
the worker is alive. Equally, a successful screen can genuinely find no qualifying
stocks: the bot must not force trades to make a health report green.

Simulation coverage requires paired buy/monitor inputs in each elapsed 15-minute
decision window and a closing valuation mark. Quote-only frames cannot substitute
for missing decisions. An evaluating campaign must advance through each reserved
session after close plus 30 minutes; a missing daily update is flagged before the
final evaluation date. Historical blocked campaigns do not override newer completed
results, but a currently blocked simulation source still requires attention.

Waiting for more training sessions or a reserved future evaluation date is not
an infrastructure outage. A completed search can legitimately recommend no change.
Neither case establishes profitability. A PASS does not certify broker order
execution, approve a strategy change or grant permission to enable live buying.
The existing scheduled watchdog and notifications continue separately; this button
does not add another cron or send an alert.

The read-only endpoint is `GET /api/calibration/daily-health`, optionally with
`session_date=YYYY-MM-DD`. It uses the dashboard's existing research database
access and public GitHub workflow metadata. It requires no new operator token,
database migration or secret. GitHub rate limits and unavailable private evidence
are reported as UNKNOWN rather than silently relying on stale successful runs.
Reads have [fixed diagnostic limits](configuration.md), including response-size
and row-count bounds. The simulation check inspects projected inputs and schedule
coverage, not a full replay, price-quality audit or certification of every trade.
GitHub queries use run-creation windows and cannot certify a rerun of an older run
created outside those windows.

See `decisions/2026-10-20_daily-calibration-health-check.md` for why.

## Risk-adjusted benchmark metrics

**Calibration > Benchmark detail** shows a separate, versioned diagnostic risk
report for the recorded rules and the frozen candidate. Training and evaluation
remain separate. The worker reproduces the selected pair and reconciles both
results with their recorded summaries before calculating these additional
statistics. It does not search again, change candidate ranking, or add approval
requirements.

The report stores the exact equity observations, daily returns, historical
three-month US Treasury yield observations, retrieval timestamps, source hashes
and calculation-code fingerprints inside the proposal artifact. The reference is
an approximation of the return available from cash, not the realized return of a
Treasury investment. Historical feeds may contain revisions: a saved retrieval
is reproducible, but is not proof of the data vintage visible at the original
trading instant. Existing rates remain frozen as an evaluation window grows.
The explicit source is **FRED DGS3MO**, the Federal Reserve H.15 three-month
Treasury constant-maturity investment-basis yield. There is no automatic switch
to another series. The worker requests only dates that the current return
intervals can use, not today's potentially unpublished yield.

Allow outbound HTTPS to `fred.stlouisfed.org` in the calibration container.
Certificate verification remains enabled. A TLS trust error or network outage
appears in the report; repair the container's trusted CA configuration or
connectivity rather than disabling verification. Retrieval is bounded to eight
seconds per request, three calendar-year requests and 2 MiB per response, with
31 days of lookback. No key is required.

### Sampling and formulas

Let `r` be a session-to-session fractional equity return and `x = r - rf` its
return above the Treasury cash proxy. All equity values include the replay's
modeled costs and marked open holdings. The cash proxy does not add interest to
the replay's idle cash; it is used only for risk-adjusted comparisons.

| Metric | Definition and boundary |
|---|---|
| Sharpe | `mean(x) / sample_stdev(x) * sqrt(252)` |
| Sortino | `mean(x) / sqrt(mean(min(x, 0)^2)) * sqrt(252)`; the denominator includes all observations, not just losing days |
| Annualized volatility | `sample_stdev(r) * sqrt(252)` |
| Annualized growth | `product(1+r)^(252/n) - 1`; an extrapolation, not observed annual profit |
| Calmar, window estimate | Annualized growth divided by maximum drawdown on the **same session-final series**; not a conventional 36-month Calmar history |
| Full-window sampled maximum drawdown | Largest decline from the starting equity or a later sampled peak, using all available intraday marks |
| Session-final maximum drawdown | Largest decline on the daily-return series; this is the Calmar denominator |
| Historical 95% daily VaR | Signed loss at the empirical nearest-rank 5th-percentile return, available only with at least 20 daily returns |
| Historical 95% expected shortfall | Mean signed loss of the worst `ceil(0.05*n)` daily returns; negative means the historical tail was a gain |
| Profit factor, win rate, expectancy | Completed positions opened within the window, with partial sales grouped; carried-in positions are excluded |

The daily series uses the last recorded terminal mark of each exchange session,
not every intraday tick and not an asserted official closing price. The first
partial interval from the starting portfolio is excluded: five session marks
provide only four daily returns. Missing sessions are not skipped. Calmar and
daily returns therefore have a different explicitly labelled starting point from
full-window P&L and intraday drawdown.

For each return interval, use the latest Treasury observation dated **strictly
before the interval's starting session**. Apply simple ACT/365 cash accrual:
`annual_yield_pct / 100 * calendar_days / 365`, including weekends and holidays.
An observation older than seven calendar days is rejected. This conservative
date lag avoids using an end-of-day yield in a return period that had already
begun; it does not remove possible historical feed revisions.

Sharpe, Sortino and volatility require at least two complete daily returns.
Zero excess-return variance, zero downside deviation, zero drawdown, missing
rates and nonfinite calculations produce **Unavailable**, with a reason, never
zero, infinity or a substituted 0% Treasury yield. A source outage does not
silently change the reference. Other metrics can remain visible.

Annualization assumes the usual square-root-of-time scaling and does not correct
for serial correlation. Fewer than 30 daily returns receive a strong short-sample
warning; fewer than 252 disclose sub-year extrapolation. Those are display
warnings, not investment approval thresholds. Neither additional decimal places
nor a large ratio establishes statistical confidence. The empirical tail of a
20-day sample contains only one observation.

Pre-feature completed artifacts are not backfilled. Newly produced worker results
carry diagnostic reports; an existing active campaign can acquire evaluation
diagnostics without changing its frozen strategy plan. Missing Treasury data is
retried for one unapproved campaign per enabled worker cycle, including a campaign
that has already completed evaluation. These retries use saved replay outputs,
not a new strategy simulation. Revision-checked, audited writes can replace only
the diagnostic subdocument; they never change the frozen strategy, evaluation,
status or approval. Approved, rejected and deferred proposals are excluded.
An approval that races a refresh wins or forces a stale-revision rejection; an
approved artifact cannot be overwritten.

Apply `migrations/20261003_refresh_calibration_risk_diagnostics.sql` before
deploying these diagnostic retries. The migration adds a narrowly scoped
service-role-only database function, not a new table or trading setting.
No new secret or approval gate is introduced. Legacy Backtester ratios
have different assumptions and are not relabelled as these Treasury-adjusted
campaign measurements.

See `decisions/2026-10-03_calibration-risk-metrics.md` for why.

## What runs automatically

`calibration-worker` checks every five minutes. It uses the latest reproducible
hypothetical-portfolio history, not raw error records or reconstructed daily
highs/lows. Complete input coverage, compatible engine/configuration and the
recorded starting portfolio are mandatory.

The source worker waits and retries if its first complete input cycle is not
ready. **Overview & health** displays that startup reason; no simulated run,
decision or complete training session is claimed while it waits. Brief acquisition
failures can retry inside the existing observation deadline. Genuine missing
intervals still end that run, but the worker automatically requests a separately
labelled replacement for recoverable input gaps. Integrity and configuration
errors still require operator attention. Requests are one-use, tied to the
blocked run, and do not erase its evidence.

**Overview & health** shows the current seed timestamp, earliest eligible full
session and automatic replacement's predecessor. Eligibility is not a completed
session count: the whole subsequent session must still be recorded. The independent
watchdog sends a replacement notification even when recovery occurred between
its sweeps, using durable per-recipient receipts. Its GitHub schedule runs every
five minutes Monday-Friday during 13:00-20:59 UTC and every fifteen minutes
otherwise. This covers pre-open and regular trading in both New York DST regimes,
but remains best-effort, not immediate delivery. It does not accelerate training
or automatic worker recovery. See `decisions/2026-10-06_faster-research-watchdog.md`.

The source can prepare a genuine account seed in the two minutes before the
open. If that seed remains fresh when the first valid market frame arrives,
the opening day can be eligible. If startup needs a later fresh seed, the
dashboard instead shows a later eligible session; it does not count the partial
day to make progress appear faster.

A frozen campaign never switches to a replacement's seed. If its source fails,
that campaign is blocked with its evidence retained; later research needs enough
complete sessions from its own new run. Separate experiments are never stitched
together to hide a gap.
See `decisions/2026-10-05_resilient-research-recovery.md` and the recovery
commands in [intraday research](intraday_research.md#queue-one-recovery-including-outside-market-hours).

With default settings, a weekly campaign compares at most sixteen numeric
candidates using the latest five complete trading sessions. A selected candidate
is frozen before the next eligible session opens and evaluated over five
predeclared future trading sessions. Weekends and exchange holidays do not
count. A partial first recording day does not count as a complete session.

Training means the earlier data used to select the candidate. Evaluation
(the **holdout**) means later data not used to choose it. The comparison uses
the current recorded rules as its **baseline**, the reference strategy against
which profit and risk differences are calculated. Both sides begin the
evaluation from the same recorded checkpoint. Daily progress recomputes the
whole accumulated window, preserving each side's continuous hypothetical
holdings rather than resetting cash every day.

Only the fixed final evaluation session can produce an eligible recommendation.
An early profitable day cannot end the experiment. One campaign runs at a time;
deferring an active evaluation prevents a replacement campaign until explicitly
resolved. Shelving an unstarted rule idea does not stop ordinary numeric research.
Rejected data blocks the campaign rather than deleting unfavorable observations.
An engine change or new source run cannot silently reseed an existing campaign.

The first exploratory result therefore needs usable training history. A first
prospective comparison needs the additional future evaluation sessions. Starting
from no usable history, the defaults require at least ten complete sessions,
not ten calendar days. Missing inputs can delay selection or invalidate a
campaign, but never lengthen its frozen evaluation window. Five evaluation sessions do
not, by themselves, justify investing money in a new setting.

## What it can investigate

Automatic numeric trials cover supported score/volume/pivot gates, the armed
exit deadline, Phase 2 arming gain, and scale-out trigger/fraction. They do not automatically toggle
rule behavior. A hypothesis or an operator request for a broader change enters
the inbox first; **approve investigation** grants research permission only.
The shared engine can represent a limited set of rule experiments, including
removing the AI veto or changing whether scale-out is enabled.
An isolated market-gate-disabled comparison is also supported as described below.

A request outside the engine's supported fields is marked as needing engine
support. It is not simulated using a substitute rule. Other Prove-It bands/floors, trailing
tiers, position limits, market-direction logic and arbitrary new strategies are
not silently optimized by this release.

### Research-only market-gate comparison

The live market-direction protection and recorded reference portfolio remain
unchanged. This feature compares that reference against a **separate simulated
portfolio** with only its market gate disabled. It cannot place orders or produce
an approved deployment artifact, even if its simulated return is better.

1. Open **Calibration > Review & approve**, enter the existing operator token,
   and expand **Request a new structured experiment** (or a linked follow-up).
2. Name the experiment and select **Research only: disable market gate vs recorded
   gate — approval required**. Choose **True** and submit the rule investigation.
3. Open the saved request and choose **Approve investigation**. Submitting alone
   does not authorize simulation. No environment variable or live trading switch
   needs changing.
4. With research enabled, the worker waits for the configured complete training
   sessions from the compatible current source run. Older active/deferred
   evaluations and pending recommendations retain their normal priority; this
   request does not interrupt or erase them.
5. Select the resulting **Research only: market gate disabled vs recorded gate**
   campaign. **Benchmark detail** shows both portfolios; **Review & approve**
   retains the full artifact and false-to-true gate-override records. **Simulated
   activity** still describes the unchanged reference run, not the challenger.

The comparison tests exactly one approved challenger, without automatic numeric
neighbors or other rule changes. Unlike numeric tuning, it freezes that
challenger even if the earlier training comparison ties or loses. It then uses
the configured fixed future evaluation window, never extending it until a
profitable result appears. Both portfolios start that window from the same
verified baseline checkpoint; progress rebuilds the entire window, not a new
portfolio each day. Training and evaluation profits must not be summed.

Only the market gate is overridden. Schema and margin checks, AI veto, candidate
quality gates, sizing, costs and exits still apply. The adapter requires complete
schema3 hypothetical input coverage, including prices for candidate-only
holdings. Missing evidence, unsupported paths or a source-run change remain
failures, not permission to invent prices. Recorded inputs and existing evidence
are immutable. This adapter does not change the source-engine fingerprint;
normal package/configuration compatibility checks still apply. Old frozen
calibration campaigns need their original research engine, not reinterpretation.

The existing numeric risk policy remains visible and unchanged. **Zero baseline
completed positions do not become sufficient evidence**: the minimum-position
check still fails, and the final outcome is inconclusive. Even a numerically
passing comparison is research-complete only, never eligible for deployment.
This tests **disabled**, not relaxed thresholds. A relaxed gate requires a
separate implementation verified against recorded index histories; the
follow-up is tracked in the provisional decision register.

See `decisions/2026-12-10_research-only-market-gate-comparison.md` for why.

### Compatibility recovery is not evidence continuation

A deployment can make an existing source checkpoint incompatible even when a
newly explicit setting has the same numerical value as its former default.
Configuration and engine fingerprints are independent checks. Adding the missing
field to an old stored configuration does not prove that the old engine's
trajectory can be resumed. A missed observation also remains a real gap.

For an explicitly authorized research recovery:

1. Retain the old run, inputs, events and checkpoints. Back up the durable SQLite
   journal with SQLite's backup API, not a filesystem copy of an active WAL file.
   Record the old run identifier, event count and ordered-event checksum.
2. Stop only `shadow-worker` long enough to release its single-writer spool lock.
   Use the existing `shadow_worker.py --queue-new-run` command against that same
   volume and the installed research image, then restart only `shadow-worker`.
   The command queues a replacement; fresh session inputs must succeed before
   the replacement actually exists. Do not edit checkpoints or clear the gap.
3. Confirm a different run identifier, compatible engine/configuration, a
   successful published checkpoint, and increasing cycle sequence and observation
   timestamps. Verify the archived run's evidence checksum is unchanged.
4. Approve the isolated market-gate investigation separately. An older *unstarted*
   approved investigation can be deferred with a durable explanation to prioritize
   this request; do not reject/delete it or interrupt a frozen evaluation.
5. Confirm the calibration worker loads the new source. A healthy response of
   `Need 5 complete training sessions; only 0 are available` means collection is
   restored, **not** that the scheduled challenger is already evaluating.

The five-training/ten-evaluation production policy is unchanged. Complete sessions
from an incompatible older run are retained for audit but cannot be stitched into
the replacement. A partial replacement day does not count. A diagnostic replay of
the newly captured prefix can demonstrate simulated entries with the market gate
disabled while the unchanged reference remains blocked. Such a check must be
labelled **partial-prefix diagnostic, not training or evaluation**; it does not
produce a recommendation or satisfy the session/trade requirements.

This recovery uses existing supported operations; no compatibility guard,
research engine, live strategy setting, entry permission or protective order
needs changing. State stored in the research volumes and inbox survives container
recreation. Applying the accompanying documentation patch does not activate or
repeat the recovery.

See `decisions/2026-12-10_preserve-evidence-during-research-reactivation.md`
for the recovery decision and its limits.

## Your decisions

Read the proposed settings, training trials, later evaluation results and
limitations. Profit includes modeled costs and marked open holdings; it is not
all realized cash. **Drawdown** is the drop from a previous equity peak.
**Ticker concentration** means how much of the apparent improvement comes from
one stock rather than being spread across several.

You can leave durable comments, request a structured experiment, approve its
investigation, reject it, defer it, resume it, or approve an eligible numeric
deployment artifact. Actions carry revision checks: if new results or another
operator changed the proposal, reload and review before deciding again.

New installations initially have **no risk policy**: software defaults must not
guess an operator's acceptable financial risk. Set all of the following in the
inbox before a new campaign:

| Policy field | Meaning |
|---|---|
| `min_completed_positions` | Minimum fully closed positions; partial sales are not independent trades |
| `min_distinct_sessions` | Minimum distinct evaluation dates, at least two |
| `min_improvement_usd` | Required after-cost gain over the reference strategy, greater than zero |
| `max_drawdown_increase_pp` | Allowed extra peak-to-trough drawdown, in percentage points |
| `max_worst_loss_increase_usd` | Allowed worsening of the largest completed-position loss |
| `min_positive_tickers` | Minimum distinct stocks contributing improvement |
| `max_largest_contributor_fraction` | Maximum share of positive improvement attributable to one stock |

Without a policy, research remains exploratory and approval is blocked. A policy
added or relaxed after seeing results cannot qualify that experiment: another
campaign with future evidence is required. A result can also legitimately say
**no change justified**. No threshold guarantees future profitability.

### Production policy

The operator-approved research settings saved on 2026-10-04 use five complete
training sessions, ten future evaluation sessions and at most sixteen candidates.
These are explicit settings, not changes to the five/five software defaults.
The strictly positive profit requirement is an additional engine invariant
adopted on 2026-12-04, not a retrospective claim about the original policy.

| Requirement | Approved value |
|---|---|
| Fully completed positions | At least 10 in each strategy |
| Distinct evaluation sessions | At least 10 |
| Modeled profit improvement after costs | At least $1,000 |
| Candidate profit after costs | Strictly greater than $0; a smaller loss does not qualify |
| Additional maximum drawdown | At most 1 percentage point |
| Additional worst completed-position loss | At most $100 |
| Stocks contributing positive improvement | At least 3 |
| One stock's share of total positive improvement | At most 50%, before negative contributors are deducted |

For example, 5% reference-strategy drawdown permits at most 6%, not 5.05%.
These are exploratory operator tolerances, not statistically calibrated
profitability thresholds. Fewer than 30 completed positions remains a small
sample even if eligibility passes. Too few trades means no eligible result;
the bot must not force entries to meet the quota.

From no usable history, this policy needs at least fifteen complete sessions,
plus enough completed positions. Missing data or a partial initial session can
delay a new campaign, or make its fixed window inconclusive; the worker does not
extend an already reserved window. No fixed first-recommendation date is promised.
The policy was saved before any proposal existed. Human approval and separate
operator deployment remain mandatory, and real buying remains OFF.
Its date-driven review is in `decisions/provisional_decisions.json`; it does not
wait for real trades while real entries are paused. See
`decisions/2026-10-04_calibration-readiness-and-exploratory-policy.md`.

## Approval and deployment

All mutations and artifact downloads require the existing private
`TRADING_CONTROL_TOKEN` (at least 32 characters). The browser keeps it only in
memory. Use HTTPS or a localhost SSH tunnel before entering it. This is shared
operator authorization, not separate user identities.

Approval authorizes a specific artifact, not general permission for the bot to
rewrite its strategy. The configured `IBKR_ACCOUNT` must match the account used
by the recorded experiment; an unknown or different account blocks approval.
Candidate images must retain the approved engine code/dependency fingerprints,
not merely the same numeric settings: research images match the frozen research
engine, while execution retains the installed live implementation and libraries.
An engine upgrade needs a separate review.
Download the complete artifact JSON from the proposal.
Use the supplied application script from a clean authorized checkout:

```bash
python3 scripts/apply_calibration_artifact.py approved-strategy-....json \
  --dashboard-url https://your-private-dashboard --apply-and-push
```

Follow the script's authentication instructions. It checks current approval and
configuration before applying the embedded patch. Omitting `--apply-and-push`
does not push. Keep the original artifact and its rollback information.
Deployment is the existing operator-controlled pipeline; this workstation
cannot push. The separate new-real-buy switch is unchanged.

Broader rule changes still need an implemented, reviewed code change; permission
to investigate is not permission to deploy a numeric approximation of the rule.
The position dashboard receives deployed exit settings from the backend, so
approved scale-out thresholds, armed-exit deadlines and Phase 2 arming gains do
not retain stale hardcoded display values. Older API responses that omit the
arming field use a labelled +2% legacy default; an explicitly invalid value
shows unavailable arming status instead of silently substituting a threshold.

Research and live execution currently use different dependency sets, including
pandas 3.0.5 in research versus 2.2.2 in execution. Results remain modeled
comparisons, not a claim of identical live execution. Deployment checks preserve
the installed live environment; they do not silently upgrade live libraries to
match research. Shared strategy sources must match, and both replacement
research images must reproduce the frozen research engine identity.

Preflight requires the authenticated dashboard to be available. A failed check
does not recreate or stop protective services. Restoring prior strategy values
requires a separately reviewed replacement approval; reversing an active patch
or deleting its activation marker is not the supported rollback mechanism.

## Visibility and failures

The inbox shows worker health, evidence, proposals and decision history.
Telegram announces frozen selections, completed evaluations and weekly
insufficient-data updates, with a proposal identifier pointing back to the
inbox. Delivery receipts survive restarts and retry failed recipients.

In cloud research mode, the independent GitHub research watchdog flags calibration
heartbeats older than thirty minutes and explicit failed/blocked cycles. Its public
incidents contain only operational descriptions, not account data or performance.
Configure its private research credential independently from the host's Bitwarden
entry. With local research storage, that workflow skips and reporting runs on the
host; it cannot detect the host's total outage. The independent daily Supabase
source-health workflow still runs, but checks only cloud source access, not
calibration heartbeats.

See `decisions/2026-10-03_interactive-self-calibration.md` for why.
