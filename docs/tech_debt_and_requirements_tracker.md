# Tech Debt & Functional Requirements Tracker

This file is a persistent cross-session tracker for:
- Functional requirements the bot should satisfy
- Known deviations/gaps between desired behavior and current implementation
- Prioritized technical debt items

## How to use this tracker

1. Add/update requirements in **Functional Requirements**.
2. Log observed mismatches in **Requirement Gaps**.
3. Track implementation cleanup in **Tech Debt Backlog**.
4. Update status as work progresses: `Proposed`, `In Progress`, `Blocked`, `Done`.

---

## Functional Requirements

| ID | Requirement | Source | Priority | Status | Notes |
|---|---|---|---|---|---|
| FR-001 | Daily screener supports a two-lane CAN SLIM filter: (A) institutional leaders and (B) high-beta small caps. | User requirement (2026-08-20) | High | Proposed | Should be implemented as explicit lane logic with clear thresholds and ordering. |
| FR-002 | Lane A (institutional leaders): market cap > $1B, price > $15, avg 30d volume > 500k, quarterly EPS YoY > 25%, quarterly revenue YoY > 20%, ROE > 17%, within 5% of 52w high, 50 SMA > 200 SMA, price > 50 SMA, relative volume > 1.5. | User requirement (2026-08-20) | High | Proposed | Include deterministic sort priority. |
| FR-003 | Lane B (high-beta small caps): market cap $300M-$2B, beta > 1.3, price $5-$50, avg 30d volume > 300k, quarterly EPS YoY > 30%, quarterly revenue YoY > 25%, ROE > 15%, within 5% of 52w high, 20 SMA > 50 SMA, price > 50 SMA, relative volume > 2.0. | User requirement (2026-08-20) | High | Proposed | Include deterministic sort priority. |
| FR-004 | Combined screener sorts by relative volume desc, then quarterly EPS growth desc. | User requirement (2026-08-20) | Medium | Proposed | Confirm fallback tiebreakers for stable ordering. |

---

## Requirement Gaps (Current Bot vs Required Filter)

| Gap ID | Area | Required | Current | Impact | Priority | Status |
|---|---|---|---|---|---|---|
| GAP-001 | Filter shape | Single OR-combined two-lane filter | Two-stage pipeline (fundamental watchlist + technical triggers) | Strategy mismatch vs requested behavior | High | Open |
| GAP-002 | Market cap lanes | Lane A > $1B; Lane B $300M-$2B | Single floor > $300M | Over/under-inclusion across both lanes | High | Open |
| GAP-003 | Price lanes | Lane A > $15; Lane B $5-$50 | Single floor > $15 | Misses intended small-cap lane scope | High | Open |
| GAP-004 | Beta gate | Lane B beta > 1.3 | No beta filter | No high-beta isolation | High | Open |
| GAP-005 | EPS metric | Quarterly EPS **YoY** thresholds (25/30) | Quarterly EPS **QoQ** threshold (default 20) | Different growth signal semantics | High | Open |
| GAP-006 | Revenue threshold | YoY 20/25 by lane | TTM revenue growth default 15 | Looser and structurally different gate | High | Open |
| GAP-007 | ROE gate | Lane-specific hard ROE cutoffs | ROE collected but not gated | Quality filter not enforced | High | Open |
| GAP-008 | Trend structure | Lane A: 50>200 + price>50; Lane B: 20>50 + price>50 | Mainly price>50 in technical checks | Missing stage/trend confirmation | High | Open |
| GAP-009 | Relative volume lanes | >1.5 (A), >2.0 (B) | Breakout >=1.5; pre-breakout allows volume contraction | Small-cap lane not represented; additional non-requested mode | Medium | Open |
| GAP-010 | Sorting | Relative volume desc, then quarterly EPS desc | Fundamental sorted by market cap; technical is scan order | Different ranking outcomes | Medium | Open |
| GAP-011 | Universe type | US stocks | Includes preferred/DR/some fund types | Universe broadened beyond requirement | Medium | Open |

---

## Tech Debt Backlog

| Debt ID | Debt Item | Why it matters | Suggested Resolution | Priority | Status |
|---|---|---|---|---|---|
| TD-001 | Screener criteria split across separate modules with mixed semantics (`tv_api_screener.py` vs `technical_screener.py`) | Hard to reason about exact screening contract and lane-specific behavior | Introduce a canonical screening spec with lane-aware gates and shared validation helpers | High | Open |
| TD-002 | Hard-coded thresholds mixed with env-tunable thresholds | Inconsistent operability and change safety | Centralize thresholds in one config schema with explicit per-lane parameters | High | Open |
| TD-003 | Metric naming ambiguity (e.g., quarterly EPS QoQ vs requested YoY) | Easy to misconfigure and misinterpret signals | Normalize metric naming and add assertions/tests for field semantics | High | Open |
| TD-004 | Output ranking logic differs by stage | Non-deterministic candidate prioritization vs requirement | Implement unified ranking strategy at final candidate assembly | Medium | Open |
| TD-005 | `execution_agent.py` orchestrators remain monolithic: `monitor_portfolio_intraday` (683L), `reconcile_with_ibkr` (589L), `run_market_open_buys` (537L) | Each mixes decision logic with Telegram/IBKR/Supabase I/O, so the risk-critical paths can only be tested through heavy mocking, and no local LLM can hold one in context alongside its callers | Design seams first (inject the notifier, or return events for a thin caller to dispatch), then split. The pure layer was already extracted 2026-09-18 into `exit_rules.py` / `indicators.py` / `market_calendar.py` | Medium | **Resolved 2026-09-27.** `execution_agent.py` cut from 5,662 → 852 lines by extracting 11 focused modules (`market_regime`, `sentiment`, `ibkr_data`, `orders`, `trade_history`, `fills`, `reconciliation`, `buying`, `monitoring`, `selling`, `agent_logging`). Done early against a flat book with operator authorisation. Safety without byte-identity rests on the `ea.`-prefix invariant (all ~260 `execution_agent.<name>` patch sites kept live by construction), the `tests/golden_log.py` money-path characterization harness, and the suite holding at its exact 935-test baseline. Register entry `orchestrator-split` marked resolved. See [decisions/2026-09-27_execution-agent-modular-split.md](../decisions/2026-09-27_execution-agent-modular-split.md) |

---

## Change Log

| Date | Change | Author |
|---|---|---|
| 2026-08-20 | Created tracker with initial functional requirements, gap analysis, and tech debt backlog. | Copilot CLI |
| 2026-08-20 | Winner-side HWM profit lock shipped (arm at +6%, 1.5% give-back). See `decisions/2026-08-20_hwm-profit-lock-first-leg.md`. | Copilot CLI |
| 2026-08-22 | Winner-side HWM profit lock retuned to +5% arm (1.5% give-back unchanged) after 5-minute replay sensitivity analysis. See `decisions/2026-08-22_hwm-profit-lock-arm-5pct.md`. | Copilot CLI |
| 2026-08-20 | Loser-side early-exit tightened: kill-switch 2%→1%, window days 0–1 → entry day only. See `decisions/2026-08-20_early-loss-day0-tightening.md`. | Copilot CLI |
| 2026-08-20 | Dashboard **Position Journey** panel added — current phase, prior events, and next scheduled/price-triggered step per position. | Copilot CLI |
| 2026-08-21 | Weekly Supabase backup added — full snapshots to Parquet on the prod server, queryable with DuckDB. Closes the single point of failure on `trade_history`, which every review below replays. See `decisions/2026-08-21_weekly-supabase-backup.md` and `docs/backups.md`. | Copilot CLI |
| 2026-08-22 | Closed-loop learning wired end to end: `breakout_learnings` rows are now written on the reconcile path (not just `execute_sell()`), and `ai_evaluator.py` computes a deterministic trade-history penalty into `adjusted_score`. See `decisions/2026-08-22_closed-loop-learning-from-trade-history.md`. | Copilot CLI |
| 2026-08-22 | CANSLIM "M" gate rewritten: SPY+QQQ, 1% buffer above SMA-200, non-falling SMA-200 on at least one index, uniformly fail-closed. Removes three fail-**open** paths that authorised buying on any FMP error. First real unit tests for `is_market_bullish()`. See `decisions/2026-08-22_market-direction-gate-spy-qqq.md`. | Copilot CLI |
| 2026-08-22 | iOS sidebar/nav touch fix — the left "CAN Slim Bot" tab could freeze on iOS Safari. Non-behavioural UI fix. | Copilot CLI |

---

## Follow-ups Raised by Recent Changes

| ID | Item | Why it matters | Trigger to revisit | Status |
|---|---|---|---|---|
| FU-001 | Re-run the winner-side HWM give-back grid search | The shipped threshold has moved to +5% / 1.5% on a 17-trade sample; still needs confirmation on a larger sample | Once ~30 closed trades exist | Open |
| FU-002 | Re-run the loser-side day-0 replay | The day-0-only window rests largely on one winner (CPAY) for its measured day-1 damage | Once ~30 closed trades exist | Open |
| FU-003 | Day 1 is now covered only by the Early Dollar Stop | Removing the percentage kill-switch from day 1 leaves a wider gap before the Thesis Stop opens on day 2 | — | **Resolved 2026-09-04** — the gap is closed by Prove-It Phase 1, which never expires. See `decisions/2026-09-04_prove-it-stop.md` |
| FU-004 | **Early Dollar Stop sizing** | Shipped as a flat $500, which the full-stack replay showed was net harmful: all-in net −$272 versus +$3,027 at ~$1,500 or with the rule removed. Every loser it caught was already caught a day earlier by the day-0 kill-switch, leaving only winner damage (CPAY −$1,873, DXCM −$1,367). **Resolved 2026-08-20** by making the cap slot-derived — `(equity / EFFECTIVE_POSITION_SLOTS) × 0.06` ≈ $1,500 — rather than removing the rule, since the peak-anchored base trail cannot cover a position that never rose. **Still open:** whether 6% is right. The sample cannot distinguish it from any larger value. | — | **Resolved 2026-09-04** — the rule is retired outright, not resized. It fired zero times in 30 closed trades; Prove-It Phase 1 covers the same band without a day window or dollar arithmetic. See `docs/retired_code.md` |
| FU-005 | Thesis Stop never fired in the 17-trade replay | `THESIS_STOP_ATR_MULT=1.0` over days 2–5 is effectively untested against real trade history | — | **Resolved 2026-09-04** — still zero firings at 30 trades, so the rule was retired rather than retuned. Its `closed_above_entry` latch survives as the Prove-It phase discriminator |
| FU-006 | Only ever compare whole stacks, never single rules | The 2026-08-20 single-rule figures overstated the kill-switch because they ignored the dollar stop running alongside it. `headline_configs()` now carries explicit full-stack rows; every future review must quote those, not the isolation rows | Every scheduled review | Done — rows added 2026-08-20 |
| FU-007 | **`EFFECTIVE_POSITION_SLOTS` must become `MAX_POSITIONS`** | The constant existed solely to keep the Early Dollar Stop's slot arithmetic honest while the book was still sized for 4 slots. | — | **Resolved 2026-09-04** — closed without the portfolio reset it was waiting on. The Early Dollar Stop is retired, so the constant has no consumer and was deleted from `execution_agent.py`, `.env.template` and `frontend/src/lib/positionRules.js` |
| FU-008 | Re-derive the winner-side HWM give-back grid on the fixed harness | The harness now has a 5-minute replay sensitivity run that favoured +5% over +6%, but the sample is still small and needs re-validation on a larger closed-trade set. | First scheduled review, 2026-09-20 | Partially resolved |
| FU-009 | **Backup job reads on the publishable Supabase key** | `supabase_backup.py` reads every table using `SUPABASE_KEY`, a publishable key that today can read everything because `migrations/20260708_enable_rls_all_tables.sql` defines its policies as `FOR ALL USING (true)`. It works, but broad read access to live trading data on a publishable key is wider than a backup job needs. Consider a dedicated read-only role. | Before any wider sharing of the key, or at the next RLS change | Open |
| FU-010 | **Backtester market filter no longer matches live** | `backend/backtester.py` gates on SPY `close > EMA-21`, while the live gate is now SPY-only >0.5% above SMA-200 with a slope test and fail-closed semantics. Backtests therefore model a materially more permissive market filter than the bot applies, inflating trade counts. `decisions/2026-07-23_backtester-accuracy-rewrite.md` carries an erratum. | Before quoting any backtest trade count as representative of live | Open |
| FU-011 | **M-gate parameters tuned on index data, not this bot's trades** | The buffer, slope and ticker set come from a ~4,965-session index grid (re-swept 2026-09-28: SPY-only, 0.5% buffer, 20-session slope). The trade-history replay could not discriminate at all: all closed trades sit inside one window where every candidate config returns BULL. The parameters are therefore unvalidated against the strategy they gate. Also note the measured mean-return edge is negative outside 2008 — the rule is justified as drawdown insurance only. | Once the closed-trade sample spans more than one market regime; fold into the scheduled reviews | Open |
| FU-012 | **Two independent "M" implementations remain** | `execution_agent.is_market_bullish()` (SPY, authoritative) and `backend/screener.get_market_direction()` (^GSPC/^IXIC, dashboard) compute market direction separately. As of 2026-08-22 the dashboard also returns an `execution_gate` field using the agent's rule and env vars, and as of 2026-09-28 it derives its benchmark index set from `MARKET_DIRECTION_TICKERS` (SPY→^GSPC, QQQ→^IXIC) so the gate can no longer be stricter than the agent, but the descriptive `status`/`score` still derive from a different rule. Consider collapsing to one. | If the two are ever observed disagreeing in a way that confuses operations | Open |
| FU-013 | **AI evaluator is prompted with rules the bot no longer has** | `ai_evaluator.py:263` asks the model for the "Probability the stock hits +25% WITHIN 2-6 WEEKS before -7% stop loss". Neither figure is real: the fixed +25% profit target was removed from the live bot, and the stop is a dynamic 8.25–10% trail that tightens to 1.5% after the +5% lock. Every AI rating is therefore anchored to the wrong risk/reward frame — the model is estimating the odds of a payoff structure the bot does not trade. Rewriting the prompt to the actual exit ladder would change the rating on every candidate, so it needs a measured comparison rather than an in-place edit. Found by the doc-sync grep while removing the same two fabricated numbers from the UI (see `decisions/2026-08-23_exit-detail-panel.md`). | Before the next screening-threshold retune, since entry scores feed the buy gate | **Closed 2026-08-24** — prompt rewritten to the real exit ladder; the `EstDaysTo25%` velocity ladder measured -9.5pp CAGR and was replaced by a volatility-fit band. See `decisions/2026-08-24_ai-evaluator-volatility-fit.md`. |
| FU-014 | **O'Neil's 20-25% profit target is unresolved, not refuted** | `research/oneil_full_system_bt.py` shows the target LOSES on the broad universe at every filter level (-23 to -41pp, P<=1%) but WINS on the screener-passing universe once market timing and entry selectivity are restored (+31.1pp, expectancy +9.94% vs +1.99%). The winning universe is a today-snapshot carrying survivorship bias, which inflates big-run-dependent strategies more than turnover strategies — exactly the artefact that would fake this result. Resolving it requires a POINT-IN-TIME universe rebuilt from `watchlist_history` as of each date, not a today snapshot. Until then the shipped ladder stands. See `decisions/2026-08-24_ai-evaluator-volatility-fit.md`. | Before any change to slot count, exit horizon, or the planned small-cap expansion | Open |
| FU-010 | **Restore from backup has never been rehearsed** | The archive is verified on write and on arrival, but no restore drill has been run, so the recovery path is documented rather than proven. A backup that has never been restored is an assumption, not a guarantee. Rehearse into a scratch Supabase project and confirm row counts and types survive the round trip. | Before relying on it in an actual incident | Open |
| FU-015 | **Three Supabase accessors still swallow read failures** | `get_daily_triggers()`, `get_cash_flows()` and `get_account_balances()` in `backend/database.py` still `return []` on any exception, so an unreachable database is indistinguishable from genuinely empty. `get_positions()` and `get_trade_history()` were converted to raise `DataSourceUnavailable` (→ HTTP 503) on 2026-09-06 because only those two can fabricate a *plausible but false account state*; the remaining three are lower-hazard but carry the same defect. See `decisions/2026-09-06_fail-loudly-on-unreachable-database.md`. | Next time any of these three endpoints is touched | Open |

**Note:** the `FU-010` ID is used twice above (backtester market filter, and the
restore rehearsal). Both entries are live; the collision is an ID bookkeeping
error, not a duplicate item. Next free ID is FU-016.

---

## Scheduled Reviews

Exit parameters are re-validated against real trade history on a fixed schedule —
see the **Exit-Parameter Review** section of `AGENTS.md` for dates, the command
(`research/exit_rule_replay.py`) and what each review must answer.

| Due | Status |
|---|---|
| 2026-09-20 | Reviewed 2026-09-18; historical results carry the September 30 fidelity erratum |
| 2026-10-20 | Missed; subsumed by the November checkpoint |
| 2026-11-20 | Reviewed 2026-12-04: 68 sale rows, 67 positions, last exit September 29. No parameter change; current-execution validation remains open |
| 2026-12-20 | ☐ not run |
| 2027-01-20 | ☐ not run |
| 2027-02-20 | ☐ not run |

See `decisions/2026-12-04_november-exit-parameter-review.md`. The active register's
next checkpoint is December 20; completing the historical review does not
establish live execution equivalence or approve its +3% arming candidate.
