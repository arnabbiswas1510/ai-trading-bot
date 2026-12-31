# CAN SLIM Breakout Trading System

An automated equity momentum system implementing William J. O'Neil's CAN SLIM methodology.
It screens for fundamentally-qualified growth names, detects technical breakout setups,
scores them, and executes live orders through Interactive Brokers — running unattended as a
containerised daemon.

The system is opinionated: it holds a **concentrated book of 5 positions**, cuts losers on
evidence rather than hope, and spends most days doing nothing. That last property is a
feature. O'Neil's edge comes from participating in a small number of genuine breakouts, not
from constant activity.

> **This trades real money.** Parameters below describe the default strategy.
> Operator configuration and approved strategy overlays can override supported
> settings; inspect `approved_strategy.json` and the dashboard's effective values.
> Read the
> [Risk Model](#risk-model) before deploying.

**Backtest fidelity:** daily strategy tools reuse current exit helpers but are
not execution-equivalent. `research/live_rule_replay.py` replays shared decisions
on complete recorded intraday inputs, with explicit fill assumptions and errors
for unsupported paths. Older exit/cooling-off studies are historical models,
not a ranking of which live rule costs the most. See [Backtesting](docs/backtesting.md)
and `decisions/2026-09-30_recorded-input-replay-and-fidelity-boundaries.md`.

**November exit review, completed December 4:** live settings remain unchanged.
The 68 available sale records end September 29, so they provide no new
October/November trading evidence. Delaying Phase 2 protection to a +3% peak
is a research candidate only; see [Sell Logic](docs/sell_logic.md) and
`decisions/2026-12-04_november-exit-parameter-review.md`.

**Market-gate research:** Calibration's research inbox supports an explicitly
approved, separately labelled simulation with only the market gate disabled.
The recorded reference and live protection remain unchanged. The fixed future
comparison cannot authorize deployment, even if profitable; zero baseline trades
remain insufficient evidence. See [activation and limits](docs/interactive_calibration.md#research-only-market-gate-comparison)
and `decisions/2026-12-10_research-only-market-gate-comparison.md`.

**Research storage:** an operator-run migration moves calibration, raw observations,
simulations and reports into filesystem-backed PostgreSQL. Export and verify
existing evidence before clearing cloud research; live trading stays in Supabase.
The compatibility default remains cloud storage until explicitly switched.
See the [filesystem migration runbook](docs/filesystem_research.md) and
`decisions/2026-10-26_filesystem-research-storage.md`. Local disk is finite;
deletion does not reset Supabase bandwidth already charged.

**Supabase source health:** an independent Actions check reads the live-source
database at 11:17 UTC daily, including weekends, even with local research storage
or live buys disabled. Failures alert Telegram and reuse one human-closed GitHub
issue, with a GitHub-only fallback for setup failures. This is not a guarantee
against Free-plan inactivity pauses. See
[source-health operations](docs/filesystem_research.md#daily-supabase-source-health)
and `decisions/2026-12-02_daily-supabase-source-health.md`.

**Research watchdog:** checks run every five minutes on weekdays
13:00-20:59 UTC (covering pre-open and regular trading in both New York DST
regimes), and every fifteen minutes otherwise. Alerts remain best-effort;
collection, recovery and live-buy permissions are unchanged. In local-storage
mode reporting runs on the host and the cloud research workflow is disabled;
it cannot detect a total outage of its own host. Legacy cloud mode retains
independent Actions checks. See
`decisions/2026-10-06_faster-research-watchdog.md`.

**Intraday research:** the Backtester page can compare the AI veto using
recorded intraday inputs and the actual starting portfolio, prior sales and
protective orders. Passive collection and weekly comparisons never change
live strategy parameters. For legacy cloud storage, deploy only after applying
`migrations/20260930_add_intraday_research.sql` and provisioning the private
`INTRADAY_SUPABASE_KEY`. See [setup, data limits and retention](docs/intraday_research.md)
and `decisions/2026-09-30_intraday-capture-and-approved-research.md`.

**New real entries default OFF; real protection remains running.** The independent
observer collects broker state, orders, fills and candidate prices alongside
`execution-agent`, which continues protective exits and reconciliation. The
observer itself does not place/cancel orders, repair positions or run bot exits.
The Backtester page shows separate collector health and exports raw observations.
Offline `research/calibrate_intraday.py` freezes a candidate on earlier validated
decision inputs and evaluates it on separate later data; it never changes live
parameters. A separate broker-free shadow worker supplies point-in-time decisions
and maintains a durable hypothetical portfolio. Its labelled exports feed the
same selection/holdout process; raw observer records alone remain insufficient.
The selected research reporter sends daily health summaries and weekly research
reports, with persistent GitHub incidents for failures. These are automated
notifications, not an assistant continuously monitoring or messaging interactively.
See `docs/intraday_research.md` and
`decisions/2026-09-30_shadow-decisions-and-supervised-research.md`.

**Interactive calibration:** a separate broker-free worker searches supported
numeric parameters, freezes one candidate before future evaluation, and brings
results to **Calibration > Review & approve**, with Telegram notifications.
The dedicated **Calibration** page also shows collection health, campaign
progress, detailed same-window benchmarks, ticker contributions and paginated
simulated trades/decisions. It stays accessible when real-portfolio data fails;
missing or stale research evidence is not reported as zero performance.
Existing Backtester research tools remain available.
**Calibration > Overview & health > Run daily health check** reads each major
pipeline stage on demand: screening, candidate inputs, recorded session coverage,
simulation and calibration progress. It distinguishes PASS, WAIT, FAIL and UNKNOWN,
and gives a next step for each stage. Run it after the close and daily screening;
the latest completed NYSE session is selected by default. An after-close screener
success prepares the next session; it cannot repair missing inputs earlier that
day. This manual snapshot does not replace automatic alerts or authorize real buys.
See [daily health checks](docs/interactive_calibration.md#daily-health-check) and
`decisions/2026-10-20_daily-calibration-health-check.md`.

Calibration does not treat empty recorded days as trading evidence. A training
window with no candidates and no starting holdings waits for inputs instead of
launching a search. Existing evaluations retain their original dates and actual
results, with explicit input-starvation status. Application image publication
requires the same complete Python 3.10.22 / pytest 9.2.0 test gate as daily
screening; both versions are pinned and failing tests are repaired, not skipped. See
`decisions/2026-12-31_calibration-pipeline-recovery.md` for why.
Benchmark detail includes Treasury-adjusted Sharpe/Sortino, a clearly labelled
window-estimate Calmar, sampled maximum drawdown, volatility and loss statistics.
Daily observations and historical rates are saved with each experiment;
undefined or short-sample ratios are explicitly qualified, not treated as proof
of a better strategy. See `decisions/2026-10-03_calibration-risk-metrics.md`.
Apply `migrations/20261003_refresh_calibration_risk_diagnostics.sql` before
deploying risk diagnostics; it allows audited Treasury retries without rewriting
frozen strategy evidence or approved artifacts.
See `decisions/2026-10-03_unified-calibration-dashboard.md` for the visibility design.
The default research budget is five training sessions, five future evaluation
sessions and sixteen candidates; it is not a claim of sufficient evidence.
Operator risk tolerances start unset, blocking deployment recommendations.
Broader rule experiments need investigation approval first. Eligible numeric
changes require explicit approval and an operator-applied deployment artifact;
neither research nor approval enables new real buys. Apply
`migrations/20261003_add_calibration_loop.sql` before deploying this feature.
See [interactive calibration](docs/interactive_calibration.md) and
`decisions/2026-10-03_interactive-self-calibration.md`.

Production's explicitly chosen research policy uses five training sessions and
ten future evaluation sessions, at least ten completed positions per strategy,
$1,000 after-cost improvement, at most +1 percentage point maximum drawdown and
$100 additional worst-position loss. Improvement must include at least three
positive ticker contributors; one ticker may supply at most 50% of total positive
improvement. This is exploratory, not a profitability guarantee or automatic
permission to deploy. See [the production policy](docs/interactive_calibration.md#production-policy).

Candidates must also make **strictly positive profit after modeled costs**; merely
losing less than the recorded rules cannot qualify. The November +3% Phase 2 arm
hypothesis is preserved and prioritized for research, not deployed. Each campaign
has a fixed future window and an explicit qualified/no-change/inconclusive outcome;
missing final evidence expires at the next exchange open without extending that
window. A qualifying recommendation pauses new searches for human review.
See `decisions/2026-12-04_evidence-led-profitable-calibration.md`.

The shadow seed and quote reader share the recorder's supported quote transport;
missing or stale inputs still block a usable experiment. The daily screening
test gate installs its own complete dependency manifest, and
[weekly backups](docs/backups.md) use Bitwarden and include 16 trading-state
tables, excluding calibration and benchmarking research.
See `decisions/2026-10-04_calibration-readiness-and-exploratory-policy.md`.

The simulated portfolio is created only after its first complete input cycle
validates. Recoverable input failures retry within the existing observation
deadline. A genuine gap ends that experiment; automatic recovery starts a
separately labelled replacement with fresh evidence, preserves the old run and
notifies the operator. Integrity/configuration failures still require attention.
The dashboard shows the earliest eligible full session, not an invented completed
day. A still-fresh account seed captured within two minutes before the open can
make that opening day eligible without rewriting timestamps.
The watchdog checks worker readiness from 09:00 New York and reports blocked
simulations even overnight. Real trading and the five/ten-session research policy
are unchanged. See `decisions/2026-10-05_resilient-research-recovery.md` and
[recovery instructions](docs/intraday_research.md#queue-one-recovery-including-outside-market-hours).

**Unexpected-short safety:** broker-confirmed signed inventory, scoped to the
selected account, is checked independently of cached position marks. An
unexpected short or unavailable inventory blocks new buys and quarantines
reconciliation without placing a buy-to-cover. Every sell requires fresh long
inventory in the exact qualified contract and no competing sell; replacements
wait for confirmed cancellation. A fresh broker response listing an order
outweighs a locally synthesized "Cancelled" status.
Paired exits are staged before transmission. Reconciliation stops further
writes if inventory changes during the pass, and never blends excess sell
quantities into one ordinary close. Unscoped Flex historical aggregates require
manual review rather than automatic ledger closure.
Unexplained quantity mismatches preserve the recorded lot instead of silently
changing its share count; scale-outs cannot retry against that smaller holding.
The execution image includes `force_sell.py` and `managed_exit.py` with their
shared safety dependencies; invoke manual trading tools only with the agent
stopped and coordinated access to the account.
See [sell safety](docs/sell_logic.md#broker-inventory-and-unexpected-shorts),
[entry safeguards](docs/buy_logic.md#pre-flight-portfolio-level-blocks), and
`decisions/2026-09-30_broker-confirmed-sell-safety.md`.

---

## Table of Contents

- [Strategy Primer](#strategy-primer) — the concepts, for readers new to CAN SLIM
- [Signal Pipeline](#signal-pipeline) — how a stock becomes a position
- [Risk Model](#risk-model) — the exit hierarchy
- [Architecture](#architecture)
- [Research Infrastructure](#research-infrastructure)
- [Deployment](#deployment)
- [Backups](#backups)
- [Glossary](#glossary)

---

## Strategy Primer

CAN SLIM is a growth methodology: buy institutional-quality companies at the precise moment
their price structure signals accumulation, and exit fast when that signal fails.

| | Criterion | Implementation |
|---|---|---|
| **C** | Current quarterly earnings | Diluted EPS QoQ growth > 20% |
| **A** | Annual earnings | Diluted EPS YoY TTM growth > 25%, revenue growth > 15% |
| **N** | New highs / new products | Price within 5% of the 252-day rolling high |
| **S** | Supply and demand | Volume ≥ 1.50× the 50-day average on the breakout bar |
| **L** | Leader, not laggard | 12-week relative strength vs SPY, `rs_score ≥ 50` (i.e. excess return ≥ 0) |
| **I** | Institutional sponsorship | $300M market-cap floor, 250K average daily volume |
| **M** | Market direction | Buys suspended unless **SPY** closes >0.5% above its 200-day SMA with a non-falling 200-DMA; fails closed on any data error |

The revenue-growth filter deserves note: EPS growth alone can be manufactured through
cost-cutting and buybacks. Requiring **top-line growth alongside it** distinguishes a
genuine growth business from financial engineering.

### The setup being traded

A **base** is a consolidation — a period where a stock digests prior gains and trades
sideways while institutions accumulate. The **pivot** is the high of that base; the price
level where supply has repeatedly overwhelmed demand. A **breakout** is the pivot being
taken out decisively on expanded volume.

The volume requirement is what separates a breakout from noise. Price alone can drift
through a pivot on thin trade and fall straight back. Price *plus* a volume surge implies
institutional participation — the buyers who can sustain a move.

Two properties of real breakouts drive the entire risk model:

1. **They work almost immediately.** A valid breakout does not spend a week underwater.
   Failure to advance is itself information.
2. **Entry proximity is critical.** O'Neil's buy zone extends roughly 5% above the pivot.
   Beyond that, the risk/reward inverts: the stop is now far below and the easy move is
   already gone.

Both are enforced mechanically — see [The Prove-It Stop](#tier-1--the-prove-it-stop-always-live)
and the [pivot extension gate](docs/buy_logic.md).

---

## Signal Pipeline

A name must survive four independent stages to become a position. Each runs as a separate
scheduled job, so a failure in one stage cannot silently corrupt another.

```
  TradingView Scanner            FMP EOD prices              OpenAI              IBKR
          |                            |                        |                  |
          v                            v                        v                  v
  +---------------+          +------------------+      +---------------+   +--------------+
  | 1. FUNDAMENTAL|          | 2. TECHNICAL     |      | 3. SCORING    |   | 4. EXECUTION |
  |    SCREEN     |--------->|    TRIGGERS      |----->|               |-->|              |
  |               | watchlist|                  |daily_|  composite +  |   | buy gates,   |
  | CAN SLIM      |          | breakout / coil  |trig- |  AI rating    |   | market order,|
  | fundamentals  |          | detection, RS    |gers  |  + veto       |   | trailing stop|
  +---------------+          +------------------+      +---------------+   +--------------+
   Mon-Fri 21:00 UTC          same job, after           same job, after      09:30 ET next
                              the fundamental           the technical        session
```

### 1. Fundamental screen → `watchlist`

A single TradingView Scanner query applies the CAN SLIM fundamental filters plus liquidity
floors, excluding Finance, Real Estate and Utilities — sectors driven by interest rates
rather than earnings acceleration, where the methodology's growth signals do not translate.

Full detail: [docs/fundamental_screener.md](docs/fundamental_screener.md)

### 2. Technical screen → `daily_triggers`

Each watchlist name is evaluated against three setup types, in priority order:

| Trigger type | Setup |
|---|---|
| `BREAKOUT` | Pivot cleared on ≥ 1.50× average volume — the primary signal |
| `PRE_BREAKOUT` | Coiling within 8% of the high on *contracting* volume (< 1.00× average) |
| `PRE_BREAKOUT_RELAXED` | Same structure, widened tolerances; emitted only to fill the daily quota |

Volume **contraction** in a pre-breakout coil is the point, not a compromise: a base that
tightens on declining volume indicates sellers are exhausted, which is precisely the
condition that precedes a clean breakout.

Full detail: [docs/technical_triggers.md](docs/technical_triggers.md)

### 3. Scoring → `final_score`

Every trigger receives a 0–100 composite:

| Component | Weight | Measures |
|---|---|---|
| Technical | 30% | Breakout mechanics — volume surge, pivot proximity, SMA structure |
| Liquidity | 25% | Price, average volume, market cap |
| AI rating | 25% | GPT-assessed fundamental quality in full context |
| Sentiment | 10% | Recent news tone |
| RS vs SPY | 10% | 12-week relative strength (clipped at +10% excess — see [docs/technical_triggers.md](docs/technical_triggers.md#relative-strength)) |

The AI layer assigns a conviction grade; **grade D (conviction < 30) is a hard veto**
regardless of composite score. A missing AI score is *also* a rejection — the system fails
closed rather than falling back to technicals alone, because an un-vetted trigger is an
unknown, not a neutral.

### 4. Execution

At 09:30 ET the agent walks the scored triggers highest-first through a sequential gate
stack — capacity, freshness, duplicate, cooling-off, cash floor, score floor, AI veto,
buy-zone bounds, share count. A trigger must clear **every** gate.

On fill, a two-leg GTC protective bracket is registered with IBKR immediately — a trailing
stop plus a static hard stop in one OCA group — and the entry ATR is persisted; that value
later parameterises the base trailing stop's ATR band.

Full detail: [docs/buy_logic.md](docs/buy_logic.md)

---

## Risk Model

Position sizing is `min(available_cash / remaining_slots, NetLiquidation / MAX_POSITIONS)`,
recomputed before each buy. The second term is a hard ceiling: no single position may exceed
one equal-weight share of account equity, so a replacement bought into a nearly-full book can
never absorb the whole free-cash pile (the 2026-09-21 oversizing bug — see
`decisions/2026-09-21_equity-capped-position-size.md`). With 5 slots, a full book is roughly
20% per name. **Concentration is deliberate** — but it means a single-name loss is 4–5× more
damaging to the portfolio than in a 20-stock book. That asymmetry is why exits are aggressive
and layered.

Exits form a hierarchy from mechanical to discretionary. Every rule below is evaluated on
**trading days held**, counted over the half-open interval `[buy_date, today)` — so a
position bought Monday is day 0 that day, day 1 on Tuesday.

### Tier 0 — Dynamic trailing stop (always on)

A native IBKR `TRAIL` order placed at fill. Initial distance is
`max(10%, min(12%, 2.5 × entry ATR%))` — volatility-scaled, so a name that routinely swings
4% a day is not stopped out by ordinary noise.

It **ratchets one way only**, tightening as unrealised gain builds. There is a single rung:

| Unrealised gain | Trail tightens to |
|---|---|
| ≥ +5% | 1.5% from the high-water mark |

This is the **HWM profit lock**. It replaced a 20/30/50% → 6.5/6.0/5.0% ladder that was far
too loose to matter: across nine closed winners, $8,071 of open profit was given back from
peak before the exit actually fired. A later replay on 5-minute bars over 17 closed trades
improved net further by arming at +5% instead of +6% (+$4,720.53 vs +$3,335.40, same 1.5%
trail), so +5% is now shipped.
See [decisions/2026-08-22_hwm-profit-lock-arm-5pct.md](decisions/2026-08-22_hwm-profit-lock-arm-5pct.md).

Because it lives at the broker, this order survives the bot being offline — but as a
*trailing* order it freezes at its **last-placed percentage** on disconnect and keeps trailing
the peak at that width. It cannot hold a fixed price; that is Tier 0b's job.

### Tier 0b — Static hard stop (always on, disconnect-proof)

A second protective leg placed **in the same OCA group** as the trailing stop (cancel-with-
block, so a fill on either cancels the other): a native GTC `STP` at a **fixed price**. Where
the trailing stop can only say "a percentage below the peak", this says "never below *this
exact price*" — which is what makes it genuinely disconnect-proof. Its price:

| Position state | Static floor |
|---|---|
| **Phase 1 — unproven** (never closed above entry) | the Prove-It band **itself** (IBKR is the primary enforcer): **entry − 1%** on day 0, **entry − 3%** from day 1 |
| Proven but **not** armed (peak gain < +2%) | `entry × (1 − MAX_LOSS_PCT)` = **entry − 7%** |
| Proven **and** armed (closed above entry, peak gain ≥ +2%) | ratchets up to ≈ **entry − 2%** (one backstop slack wider than the Prove-It floor) |
| Power Hold | widens back to the entry − 7% disaster floor |

Phase 1 rests on **this** static leg rather than the trailing one. Expressed as a
trailing percentage it became an IBKR `TRAIL` order whose anchor ratchets up with
price, so a stop meant to cap a loss climbed into profit — SMTC was sold at entry
+0.76% twenty-three minutes after entry by its own loss cap. See
`decisions/2026-09-18_phase1-static-backstop.md`.

It is **static and entry-anchored** (it never chases the peak, so it cannot clip a winner) and
**ratchets up only**. This is why it can be set tight where an always-on *trailing* base could
not: a 7% static floor is free in the 30-trade replay, while a 5% *trailing* base costs
−$1,941, all on winners. See
[decisions/2026-09-07_static-hard-stop.md](decisions/2026-09-07_static-hard-stop.md).

### Tier 0c — Partial scale-out (book a third of a winner at +4%)

The first time a position's **peak** gain reaches **+4%** (`SCALE_OUT_TRIGGER_PCT`), the agent
sells **33%** of the shares (`SCALE_OUT_FRACTION`) at market and lets the remaining ~67% ride
the **unchanged** Prove-It stop. Booking part of the gain is a realised profit a later fade
cannot erase; leaving the stop on the remainder untouched means the genuine winners are not
clipped — which a tighter *stop level* cannot do, because a level is symmetric and taxes the
fat winners the book depends on.

Fires **once** per position (`scaled_out` latch), is **suppressed for power-held leaders**
(we do not trim an 8-week leader), and freed capital stays as reserve until a full slot opens.
Chosen on the 33-trade `exit_rule_replay --scale` sweep (+4%/33% was net-free, lowest harmed
count, benefit spread over 3 trades). **PROVISIONAL** — revisit at ≥50 trades
(`decisions/provisional_decisions.json`). See
[decisions/2026-09-08_partial-scale-out.md](decisions/2026-09-08_partial-scale-out.md).

### Tier 1 — The Prove-It Stop (always live)

The central rule, and the one most worth understanding. It replaced five separate exits and
asks a single question:

> **Has this position ever *closed* above the price we paid?**

`closed_above_entry` is latched `True` at EOD the first time a close prints above entry, and
is never cleared — a breakout confirms only once. That latch selects the phase.

**Phase 1 — unproven. Anchored to entry.**

| Day held | Arms an exit at |
|---|---|
| 0 | **1%** below entry |
| 1 and after | **3%** below entry |

The band **widens** after day 0 rather than tightening, which is counter-intuitive and was
measured. A breakout that fails on day one is wrong immediately and cheaply; from day 1 the
failing and working populations overlap, and holding the tight band costs roughly
$1,500–2,000 in clipped winners across the 30-trade sample. CPAY closed −2.24% on day 1 and
then ran to +8.95%.

**Phase 1 never expires**, and that is the entire point. Every rule it replaced was scoped
to a window, which is precisely how NBIX (−$2,261), DELL (−$1,283), RSI (−$1,390) and HWM
(−$1,463) were allowed to run: the kill-switch stopped looking after day 0, and the
peak-anchored trailing stop sits far below entry for a stock that never rose.

**Phase 2 — proven. Anchored to the peak.**

It closed above entry, so it earned patience. Once the peak gain reaches **+2%**, a
give-back floor arms at **1% below entry**: a trade that went green is never allowed to
become a real loss. Above +5% the profit ladder (1.5% from the high-water mark) is tighter
and takes over.

The floor sits 1% *below* entry, not at it. An exact-breakeven floor flushes any position
that pokes green and immediately retests entry — CPAY did exactly that on day 4 and an
at-entry floor would have forfeited +$1,189.

**Evidence.** A 5-minute replay of all 30 closed trades, reproducing the live mechanics:

| | Net |
|---|---|
| What actually happened | **−$6,548** |
| The rules shipped before this change | −$4,069 |
| **Prove-It** | **+$5,410** |

Zero winners cut short. Worst single loss falls from −$2,002 to −$1,140 — and that −$1,140
is an overnight gap no stop of any kind prevents. There is **no guaranteed loss cap**, and
INCY is worse under this rule (−$137 → −$429): it is a net improvement across the
distribution, not on every trade. n = 30 is small and every parameter is provisional.

See [decisions/2026-09-04_prove-it-stop.md](decisions/2026-09-04_prove-it-stop.md).

### Tier 2 — Staleness (day 7+, EOD)

No new high-water mark in 10 trading days → the position counts as **stale**. This is a
**capital velocity** concern, not a risk one: a position going nowhere still occupies one of
the book's slots.

Staleness does **not** sell to cash. It discounts the Rank & Replace margin below, so the
slot is released when somewhere better to put the money exists — not merely because this
position stopped moving. With the give-back floor in place, holding dead money is nearly
free; selling it on a timer is not.

### Tier 3 — Rank & Replace (day 7+, EOD)

When the book is full and a fresh trigger materially outranks the weakest holding's
momentum-health score, the system rotates. The margin required depends on the day-3
breakout verdict:

- Verdict `PASS` → new trigger must beat it by **15 points**
- Verdict `FAIL` → **5 points** suffices
- **Stale** (no new high in 10 trading days) → **5 points** suffices

A breakout that already failed to confirm has forfeited the benefit of the doubt, and so has
one that has stopped making progress.

### Override — Power Hold

O'Neil's 8-week rule: a stock that gains **+10% within 21 calendar days** is exhibiting
institutional-grade demand and is granted 56 calendar days of protection. During that
window the profit ladder is bypassed and the trail *widens* to 30%, while the Prove-It Stop
and the rotation exits are suppressed entirely.

The trigger was lowered from +20% to +10% because at 20% the rule was unreachable — the
realised trade distribution contains no +20% runners. The +10% figure is **unvalidated**: no
trade in the 30-trade replay reached it within 21 days.

This is counter-intuitive and it is the point. The strategy's returns are outlier-dependent
— historically the top-10 trades have accounted for the majority of total P/L. A profit lock
that clamps the trail to 1.5% at +5% would otherwise guarantee you clip your biggest winners
at +5%. Power Hold exists to let a genuine leader run. The base trailing stop remains active
throughout as the disaster backstop.

### Armed Exit — how the system sells

The Prove-It Stop does not market-sell in either phase. It **arms** a 0.6% trailing stop
with a 3.25-hour deadline.

The reasoning: the moment a loss threshold is breached is frequently a local trough — a
market order there sells the low tick. Arming a tight trail lets an intraday bounce be
captured while guaranteeing the position is gone within half a session. If the trail has
not filled by the deadline, a market order is forced.

This is what "cut it smartly" means operationally: exit on the system's terms, not the
worst print of the day. Across the 30-trade replay the armed exit is worth roughly **+$600**
over selling at market on the trigger tick.

A resting IBKR GTC order backs it up so an overnight gap is capped even when the agent is
offline. In Phase 1 that order sits 1% *wider* than the trigger so it can never front-run
the bot; in Phase 2 the resting order **is** the floor.

### Exit hierarchy at a glance

| Tier | Rule | Days | Evaluated | Fires as | Suppressed by |
|---|---|---|---|---|---|
| 0 | Dynamic trailing stop | all | continuous (IBKR) | broker trail | — (widened by power hold) |
| 0b | Static hard stop | all | continuous (IBKR) | broker STP (fixed price) | — (widened by power hold) |
| 0c | Partial scale-out | all | every 15 min, once | sell 33% at market | power hold, already scaled |
| 1 | **The Prove-It Stop** | **all** | every 15 min | armed exit | power hold, exit armed |
| 2 | Staleness | 7+ | EOD, once daily | *(discounts tier 3)* | power hold |
| 3 | Rank & Replace | 7+ | EOD, once daily | market | power hold |

Checks are ordered, and the first to fire pre-empts the rest for that cycle.

Full detail: [docs/sell_logic.md](docs/sell_logic.md)

---

## Architecture

Screening runs in the cloud; execution runs on hardware you control.

```
GitHub Actions (screening)          Supabase (Postgres)         Local host (Docker)
+------------------------+          +-----------------+         +--------------------+
| tv_api_screener.py     |--------->| watchlist       |<--------| execution-agent    |
| technical_screener.py  |          | daily_triggers  |         |  buy loop 09:30 ET |
| ai_evaluator.py        |          | portfolio_...   |         |  monitor / 15 min  |
| backfill_outcomes.py   |          | trade_history   |         +--------+-----------+
+------------------------+          | *_history       |                  | :4000
                                    +-----------------+         +--------v-----------+
                                                                | ib-gateway (IBKR)  |
                                                                +--------------------+
                                                                | trading-bot :8000  |
                                                                |  FastAPI + React   |
                                                                +--------------------+
```

**The execution agent and the dashboard are deliberately separate containers.** Risk
monitoring must not share a failure domain with a web UI — a dashboard crash cannot be
allowed to stop trailing-stop maintenance. Only the agent holds brokerage write access.

### Agent module map

The agent is split along a **pure/impure seam**, and the stateful side is further
split into focused modules so a 32GB local LLM can hold any one in context. Everything
in the first group takes values and returns values — no database, no brokerage, no
network — which is what makes the trading rules readable and replayable without an IBKR
connection.

| Module | Lines | Owns |
|---|---|---|
| `exit_rules.py` | 577 | **Pure.** Prove-It Stop, power hold, trail ladder, OCA sizing, hard stop, sell-state codes — and the constants behind them, each beside the replay result that chose it |
| `indicators.py` | 277 | **Pure.** SMA/EMA/RSI, candlestick reversals, Momentum Health Score |
| `market_calendar.py` | 125 | **Pure.** NYSE holidays, trading-day arithmetic, RTH check |
| `config.py` | 89 | Constants shared **across containers** (`MAX_POSITIONS`, `STOP_LOSS_PCT`) |
| `execution_agent.py` | 852 | **Stateful core.** Module init (env, TeeLogger bootstrap, IBKR/Supabase/notifier singletons), `main_loop()`, and re-export shims for the modules below |
| `market_regime.py` | 158 | Index bull/bear gate, IBKR delayed-price fetch |
| `sentiment.py` | 240 | RS / volume / distribution health inputs |
| `ibkr_data.py` | 503 | Live pricing + account/cash rollup (IBKR-first) |
| `orders.py` | 742 | Order & exit primitives — trail/protective stops, arm, OCA, power-hold, cancel, sell-state notify |
| `trade_history.py` | 246 | Trade-history insert + exit-context formatting |
| `fills.py` | 327 | Fill ingestion + commission accounting |
| `reconciliation.py` | 694 | `reconcile_with_ibkr` + `_sync_ibkr_position_values` |
| `buying.py` | 667 | `run_market_open_buys` + schema / position-size gates |
| `monitoring.py` | 807 | `monitor_portfolio_intraday` + breakout-learning helpers |
| `selling.py` | 300 | `execute_sell` + `execute_scale_out` |
| `agent_logging.py` | 435 | `TeeLogger` + Supabase log ship/purge |
| `execution_agent_ref.py` | 71 | Lazy, entrypoint-safe `ea` proxy — resolves `execution_agent` via `sys.modules` at access time so siblings never form a load-time import cycle |
| `agent_entrypoint.py` | 96 | Inner execution bootstrap, called by `research_entrypoint.py`. Ships execution **startup** crashes to `agent_logs` as `[STARTUP-CRASH]` before exiting |

Research failures are diagnosable through Supabase `agent_logs` without
production SSH or private research-table access. `research_entrypoint.py`
installs an independent diagnostic shipper before importing the web app,
observer, execution agent, shadow worker or cloud reporter. Look for
`[RESEARCH-DIAGNOSTIC]`: service/phase, safe database error codes and HTTP status,
credential presence (never values), source locations and collection/upload
progress. Diagnostics use the ordinary `SUPABASE_KEY`, with bounded retry spools
on existing host volumes; private observations and simulated performance stay
private. Logging heartbeats do not certify successful benchmarking, and a total
Supabase outages delay cloud diagnostics. Legacy cloud research has an independent
GitHub/Telegram watchdog; local reporting cannot detect a total outage of its host.
See [research diagnostics](docs/intraday_research.md#diagnose-research-failures-without-production-ssh)
and `decisions/2026-10-03_independent-research-diagnostics.md`.

Start at `exit_rules.py` to answer *"why did this position exit?"*, at `monitoring.py`
for *"what did the 15-minute loop do?"*, and at `execution_agent.py` for module wiring
and `main_loop()`.

> **Note for contributors and AI assistants.** Every stateful module does
> `from execution_agent_ref import ea` and references patched siblings, patched constants and
> the (test-frozen) `datetime` clock as `ea.<name>` — a live attribute lookup — while
> `execution_agent` re-exports every moved symbol. `ea` is a lazy proxy
> (`execution_agent_ref.py`) that resolves the running `execution_agent` module through
> `sys.modules` at attribute-access time; a plain `import execution_agent as ea` is a
> load-time import cycle that crash-loops the container when `execution_agent.py` is the
> entrypoint (it registers as `__main__`, not `execution_agent`) — see
> `decisions/2026-09-27_startup-crash-shipping.md`. The test suite patches ~260 call sites
> as `execution_agent.<name>`; resolving through `ea.` is what keeps those patches live
> **by construction** rather than by luck. Do not bind a patched name locally
> (`from orders import arm_exit` then calling `arm_exit()` inside another module) — the
> patch would silently become a no-op. Mutable flags patched on the module
> (`_IBKR_VALUATION_WARNING_SHOWN`, `_schema_alert_sent`, `_last_log_purge_at`, the
> installed `_tee`) keep their definitions in `execution_agent` and are read *and written*
> as `ea.<flag>`. Use `patch_everywhere()` from `tests/conftest.py` for any constant read
> across module boundaries.
> See `decisions/2026-09-27_execution-agent-modular-split.md` (and the original
> pure/impure split, `decisions/2026-09-18_execution-agent-split.md`).

> **`Dockerfile.agent` copies source files individually.** Any new module must be added to
> its `COPY` line or it will not exist in the container.
> `tests/test_agent_image_completeness.py` walks the import closure and fails if one is
> missing — it exists because `flex_query_sync.py` was absent from the image for its
> entire life, silently disabling Tier 3 sell-price recovery in production.

> **`Dockerfile.agent` copies source files individually.** Any new module must be added to
> its `COPY` line or it will not exist in the container.
> `tests/test_agent_image_completeness.py` walks the import closure and fails if one is
> missing — it exists because `flex_query_sync.py` was absent from the image for its
> entire life, silently disabling Tier 3 sell-price recovery in production.

| Layer | Technology |
|---|---|
| Language | Python 3.11+ |
| Broker | Interactive Brokers via `ib_insync`, headless IB Gateway |
| Fundamentals | TradingView Scanner API |
| Prices | Financial Modeling Prep (FMP) for screening and agent exit rules; **open-position values come from IBKR** (`decisions/2026-09-03_ibkr-sourced-position-values.md`) |
| Database | Supabase for live state; filesystem-backed PostgreSQL for migrated research; SQLite for settings and durable worker spools |
| AI | OpenAI (trigger evaluation) |
| Alerts | Telegram |

### Scheduled jobs

| Job | Cron (UTC) | Purpose |
|---|---|---|
| Daily screener | `0 21 * * 1-5` | Fundamental → technical → AI scoring chain |
| IBKR cash-flow sync | `0 6 * * 2-6` | Reconcile deposits/withdrawals via Flex Query |
| Trigger outcome backfill | `0 12 * * 0` | Attach forward returns to archived triggers |
| Supabase backup | `0 14 * * 0` | Full snapshot of 16 trading-state tables to Parquet; research excluded |

---

## Research Infrastructure

Most trading systems cannot answer *"is my screen actually any good?"* — they overwrite
their own history. This one is instrumented to answer it.

| Table | Retention | Records |
|---|---|---|
| `watchlist_history` | append-only | Every fundamental snapshot, with sector and market cap |
| `trigger_history` | append-only | Every breakout trigger, fully scored |
| `trigger_decisions` | append-only | Every buy **and skip**, with a reason code |
| `trade_history` | append-only | Closed trades |

`trigger_decisions` is the important one. `trade_history` alone is selection on the
dependent variable — it contains only candidates that passed every gate, so it cannot tell
you whether your gates are rejecting winners. Logging the skips, with reasons, creates the
control group.

Reason codes are split into **quality** rejections (`AI_VETO`, `SCORE_FLOOR`,
`EXTENDED_ABOVE_PIVOT`) and **capacity** rejections (`SLOTS_FULL`, `INSUFFICIENT_CASH`). A
name skipped for lack of a slot says nothing about the quality model but everything about
the cost of running 5 positions.

A weekly job attaches forward returns (1/5/20-day, path metrics, SPY alpha) to each
archived trigger. Entry is measured at the **next session's open** — what the bot would
actually have paid — not the trigger close, which would credit an overnight gap that was
never captured.

### Exit-parameter replay

`research/exit_rule_replay.py` replays the bot's **own closed trades** on 5-minute bars
against alternative exit parameters, reporting each candidate as a dollar delta versus the
exit that actually happened. Every entry is real and every baseline is a real fill, so it
carries no simulation-universe bias.

```bash
set -a && . ~/.config/ai-trading-bot/secrets.env && set +a
python3 research/exit_rule_replay.py           # headline comparison
python3 research/exit_rule_replay.py --grid    # full parameter sweep
```

Two rules govern its use, both learned the hard way:

- **Compare whole stacks, never single rules.** A rule measured in isolation is credited
  with saves that a faster rule running alongside it would have reached first. Measuring
  the day-0 kill-switch alone scored it +$3,027; the flat $500 dollar stop it ran next to
  dragged the real stack to −$272.
- **Check `n` before believing anything.** The current sample is 17 trades from one market
  regime. Differences under ~$500, or carried by fewer than three trades, are noise — the
  report prints per-trade deltas so this is visible rather than averaged away.

This harness backs the scheduled exit-parameter reviews defined in `AGENTS.md`.

---

## Deployment

### Prerequisites

IBKR account with API access · Supabase project · FMP and OpenAI keys · Docker · TradingView
needs no key.

### Setup

```bash
git clone <repo> && cd ai-trading-bot
cp .env.template .env        # copies the config shape; secret lines read `@bws`
```

Secret values are **not** in the repo. In `.env.template` every credential line
is the sentinel `KEY=@bws`, resolved from the Bitwarden Secrets Manager project
`ai-trading-bot` at deploy time. The production host has no git checkout — the
deploy workflow SCPs `render_env.sh`, `render_env.py`, `deploy_runtime.sh` and `.env.template` onto it
alongside `docker-compose.yml`. To generate the real `.env` on the host, run:

```bash
cd /home/pom/docker/ai-trading-bot
scripts/render_env.sh         # reads the shared ~/.config/bws/bws.env, fills @bws lines
```

`render_env.sh` is fail-closed and writes atomically, so a vault error leaves the
existing `.env` in place. Non-secret strategy parameters remain literal values in
the template and can be hand-edited. See `docs/configuration.md` and
`decisions/2026-09-27_bitwarden-secret-resolution.md`.

For the legacy cloud layout, apply the SQL in `migrations/` to Supabase **in filename order**,
then:

> Migrations are named `YYYYMMDD_slug.sql`, so a plain alphabetical sort is also
> chronological order. There is no migration runner — they are applied by hand in
> the Supabase SQL Editor, which is why the date prefix is mandatory for new ones.
> See `decisions/2026-09-17_migration-naming-convention.md`.


```bash
TRADING_RUNTIME_MODE=observe sh scripts/deploy_runtime.sh
```

Dashboard at `http://localhost:8000`. **Real trading control** switches new real
buys ON/OFF without restarting containers and shows saved permission separately
from the agent's fresh acknowledgment. Initial permission is OFF (protect-only):
bot-owned stops and protective exits continue; discretionary replacement rotations do
not. Separately confirmed UI purchases work with this switch ON or OFF and obey their own
CALIBRATING/LIVE management mode. Already submitted broker orders are not cancelled by
the entry switch. Configure the private
`TRADING_CONTROL_TOKEN` to unlock the switch. See
[trading control](docs/trading_control.md) and
`decisions/2026-10-01_dashboard-live-entry-control.md`.

Deployment starts broker services only when persistent IBKR connection intent is
ON. The manual page's **Disconnect IBKR** releases the Gateway login and pauses
monitoring until Connect or the scheduled 6 a.m. New York restart; it does not cancel broker-held orders or
change the saved entry permission. Web/research services can remain running.
Ordinary deployments and host reboots preserve OFF. The scheduled morning restart
automatically requests ON so a forgotten disconnect does not leave the bot offline.
A dedicated network-isolated controller, not the web process, has the Docker
access needed to supervise these services. See
`decisions/2026-12-30_manual-ibkr-connection-control.md` for why.

Ordinary deployment does not recreate the gateway. The GitHub repository Actions
variable `TRADING_RUNTIME_MODE` accepts `observe` (default) and `live` for
compatibility; neither enables real buys. Unknown values abort before Docker
actions. The morning restart preserves the same persistent dashboard permission.
Hypothetical trades remain in private shadow tables and never enter real
balances, trade history or performance. Apply the shadow/reporting SQL
migrations and configure the cloud reporting secrets described in
[intraday research](docs/intraday_research.md) before deployment.
The watchdog loads its database and Telegram credentials from Bitwarden;
GitHub Actions needs the separate `BWS_ACCESS_TOKEN` bootstrap secret with
read access to project `ai-trading-bot`, not duplicate application secrets.
Use the deployment helper rather than bare `docker compose up -d`: it rejects
old execution images that lack the entry gate. Runtime services no longer have
mutually exclusive Compose profiles. Inspect current positions and broker-held
protection: an observer heartbeat alone does not confirm real risk management.

The gateway's browser desktop is at `http://192.168.10.2:15800/` on the trusted
LAN (host `15800` maps to container `5800`). It is unauthenticated: do not expose
it to the internet. Port-mapping corrections require an explicitly authorized
gateway recreation; ordinary application deploys leave the gateway running.

Each open position expands into a **Position Journey** panel that states, without needing
this document: which lifecycle phase the position is in (`Unproven` → `Proven` →
`Floor locked` → `Rotation`, with Power Hold and Exiting shown as overrides). That track is
indexed by **proof, not by calendar day** — a position advances only by closing above entry
and then by reaching the arming gain, and it can sit in `Unproven` indefinitely. The panel
also states what has already happened to it (entry, follow-through latch, day-3 verdict,
high-water mark and give-back, profit lock, armed exits), and what happens next — the
nearest price trigger and its level, the next phase change, and any pending scheduled
event. Below it, the **Risk Rule Ladder** shows every rule's live state and trigger price.

Each **closed** trade expands too, on both the Dashboard and Trade History screens, into an
**exit detail panel**: who actually executed the exit (the agent, a resting IBKR order, or a
human), the trade economics, and the numbers the firing rule recorded — for a trailing stop
that is the trail in force, the high-water mark it was anchored to, the trigger price
and where the stop sat relative to entry (`stop sat at entry ±X%` — a positive value
means the "stop" was taking profit). When the stored peak is stale, because the
position turned over between two 15-minute cycles, the agent reconstructs the real
anchor from the fill and labels it `stored HWM STALE` rather than quoting the figure
it knows is wrong. When the trail was a Prove-It floor pin measured from the re-place
price rather than the HWM, it reports the re-anchored floor the order actually sat on
instead of a trigger it cannot derive. Anything the record does not contain is listed by name as *not recorded* rather than
left blank. Exit labels are read from the stored reason and are never inferred from the
return: the bot has no fixed profit target and no flat 7% stop, so it never claims one.
See `docs/sell_logic.md`, `decisions/2026-08-23_exit-detail-panel.md`,
`decisions/2026-09-09_reconcile-fill-window-and-trail-display.md` and
`decisions/2026-09-18_sell-reason-fill-derived-anchor.md`.

```bash
docker compose --profile observe logs -f intraday-observer
```

### Operational notes

- Live trading needs brokerage write permission; the observer does not. Its SDK
  `readonly=True` flag is supplemented by application write guards, not a claim
  that the shared gateway itself has read-only permissions.
- If more than one account is visible under the login (live `U…` + paper `DU…`,
  or two live accounts), set `IBKR_ACCOUNT` explicitly. The agent trades and
  prices that account only and ignores any other. A second linked account also
  disables the `ib.portfolio()` mark stream, so pricing falls back to
  `reqPnLSingle` for the configured account — see [sell logic](docs/sell_logic.md).
- All market-hours logic uses `America/New_York`. Never rely on the host clock.
- Changing slot count is a `.env` edit plus a restart — but on a fully-invested book it does
  not take effect immediately: existing positions keep their original sizing and the book
  only converges after full turnover. `MAX_POSITIONS` is read from a single source
  (`config.py`) by every module that *buys*. No exit rule derives a threshold from the slot
  count any more — `EFFECTIVE_POSITION_SLOTS` was deleted with the Early Dollar Stop that
  was its only consumer.
- **Every container pins `dns: [1.1.1.1, 8.8.8.8]`** in `docker-compose.yml`. The host
  resolves only via Tailscale MagicDNS (`100.100.100.100`), and Docker bakes the upstream
  resolver list into a container at *create* time and never revisits it — so a cold boot
  that creates containers before `tailscaled` is ready leaves them with no external
  nameserver at all. Symptom: the dashboard renders a clean `$100,000 / 0 positions` slate
  (Supabase is unreachable, not empty) and the execution agent cannot read triggers or write
  fills. Diagnose with `docker exec can-slim-trading-bot cat /etc/resolv.conf` — a healthy
  container shows `ExtServers: [1.1.1.1 8.8.8.8]`, a broken one shows
  `NO EXTERNAL NAMESERVERS DEFINED`. Recover with `docker compose up -d --force-recreate`;
  a plain `restart` is not enough, because Docker only regenerates the resolver config when
  the container is recreated.
- **The dashboard fails loudly when Supabase is unreachable.** `/api/portfolio` and
  `/api/trades` return **HTTP 503** (distinct from the 500 used for genuine application
  errors), and the UI replaces the entire view with an error panel and a Retry button rather
  than rendering figures. It previously showed `$0 invested / $100,000 cash / 0 positions`
  in this situation — a plausible, internally consistent and entirely fictional account
  state, indistinguishable from a liquidated portfolio. A genuinely empty database still
  renders normally as zero positions; only an unreachable one raises.
  See `decisions/2026-09-06_fail-loudly-on-unreachable-database.md` for why.

### Manual tools

| Script | Purpose |
|---|---|
| `force_buy.py` | Place a gated buy outside the market-open loop |
| `force_sell.py` | Liquidate a named position immediately |
| `rotate_positions.py` | Interactive review of holdings against fresh triggers |
| `managed_exit.py` | Run an armed exit manually |
| `supabase_backup.py` | Export retained trading-state tables to Parquet (see [Backups](#backups)) |

---

## Backups

Supabase holds all trading state, and `trade_history` is the only record of what the
strategy did with real money — every scheduled parameter review replays it. It is backed
up weekly.

A GitHub Action (`weekly_supabase_backup.yml`, Sundays 14:00 UTC) exports 16 trading-state tables and
rsyncs them to `/home/pom/docker/ai-trading-bot/backups/` on the production server:

```
backups/
  parquet/table_name=<table>/snapshot_date=<YYYY-MM-DD>/data.parquet
  manifest/<YYYY-MM-DD>.json                                          <- counts + checksums
```

Calibration, benchmarking, replay and simulated-shadow data are excluded.
The backup resolves the existing private `INTRADAY_SUPABASE_KEY` from Bitwarden
and maps it to `SUPABASE_KEY` only in the exporter process, including the three
private manual-trading recovery tables. A denied read on a retained table still fails the run.
The manifest records intentional exclusions; existing archives are untouched.
See `decisions/2026-12-31_calibration-pipeline-recovery.md` for why.

Each run writes a **complete snapshot of retained tables into a new dated partition** and never overwrites an
earlier one, so the archive grows incrementally while every week stays independently
restorable. There is no row-level delta; archive size depends on the retained tables, and
`portfolio_positions` is mutated in place every 15 minutes, so an append-only delta would
miss most of what changes.

Parquet is the only format written — typed, compressed and verified by read-back. A CSV can
be produced whenever one is wanted:

```bash
duckdb -c "COPY (SELECT * FROM 'parquet/table_name=trade_history/snapshot_date=2026-08-21/data.parquet') TO 'trade_history.csv' (HEADER)"
```

Query the archive with [DuckDB](https://duckdb.org) (one binary, no server, free, all
platforms):

```sql
SELECT * FROM read_parquet('parquet/table_name=trade_history/**/*.parquet',
                           hive_partitioning = true, union_by_name = true);
```

`union_by_name = true` is required — the schema has changed 30+ times, so older snapshots
have fewer columns than newer ones. The partition key is `table_name`, not `table`, because
`table` is a DuckDB reserved word.

Full operator guide: **[docs/backups.md](docs/backups.md)**. Rationale:
[decisions/2026-08-21_weekly-supabase-backup.md](decisions/2026-08-21_weekly-supabase-backup.md).

---

## Glossary

| Term | Definition |
|---|---|
| **Armed exit** | A 0.6% trailing stop with a 3.25-hour deadline, used instead of a market sell so an intraday bounce can be captured rather than selling the low tick |
| **ATR** | Average True Range — mean daily price range; the unit the base trailing stop is scaled in |
| **Base** | Sideways consolidation where institutions accumulate before a move |
| **Breakout verdict** | Day-3 PASS/FAIL assessment (close ≥ entry +1% on ≥ 75% of average volume). Governs how easily a position can later be rotated out |
| **Buy zone** | Pivot to pivot +5%. Above it, `EXTENDED_ABOVE_PIVOT`; more than 2% below, `BELOW_PIVOT` |
| **Cooling-off** | Reason-aware re-entry block: a name sold **at a loss** is blocked for `COOLING_OFF_DAYS` (3); a name sold **today** is always blocked (same-session basis guard); a name sold **at a profit** on a prior day is *not* blocked. See `docs/buy_logic.md` |
| **Hive partitioning** | Encoding column values in directory names (`table_name=…/snapshot_date=…`) so a query engine reads them as real columns without them being stored in the files |
| **HWM** | High-water mark — the position's peak price. Anchors the trailing stop, the profit lock and the staleness clock |
| **Give-back floor** | Prove-It Phase 2: once a proven position's peak reaches +2%, a floor arms 1% below entry so a green trade never becomes a real loss |
| **Pivot** | The high of the base; the breakout reference price |
| **Power Hold** | +10% within 21 days grants 56 days of protection, widening the trail to 30% so a leader can run |
| **RS** | Relative strength vs SPY over 12 weeks, percentile-ranked |
| **Slot** | One position's share of capital. `MAX_POSITIONS` is the configured target; a fully-invested book only converges on it after full turnover |
| **Prove-It Stop** | The single loss rule. Phase 1 (never closed above entry) anchors to entry and never expires; Phase 2 (proven) anchors to the peak via the give-back floor |
| **Trailing stop** | Broker-side stop that ratchets up with price and never loosens |
| **Volume surge** | Breakout-bar volume ≥ 1.50× the 50-day average — the evidence of institutional participation |

---

## Further Reading

| Document | Contents |
|---|---|
| [Fundamental Screener](docs/fundamental_screener.md) | Filters, thresholds, watchlist archival |
| [Technical Triggers](docs/technical_triggers.md) | Setup detection, quota waterfall, trigger archive |
| [Buy Logic](docs/buy_logic.md) | The complete gate stack and sizing |
| [Sell Logic](docs/sell_logic.md) | Every exit rule in evaluation order |
| [Configuration](docs/configuration.md) | Every environment variable and schema |
| [IBKR TOTP Setup](docs/ibkr_totp_setup.md) | Headless gateway authentication |
| [Backups](docs/backups.md) | Weekly Supabase export, archive layout, and querying it with SQL |
| [Tech Debt & Requirements Tracker](docs/tech_debt_and_requirements_tracker.md) | Open follow-ups, requirement gaps, scheduled parameter reviews |
| `decisions/` | ADRs — why each rule exists, including the ones that were rejected |

---

## Disclaimer

This software executes live orders with real capital. Trading involves substantial risk of
loss. Backtested performance is not indicative of future results, and every backtest in
this repository carries documented limitations — see `benchmark_data/README.md` for the
survivorship and look-ahead biases affecting the screener-passing universe. Nothing here is
financial advice. You are responsible for every order this system places on your behalf.
# Standalone manual trading

Open **https://trading.abiswas.us/manual** for independently loaded **Buy / Sell**
screens, fresh conservative available cash before ticker entry, and all account
holdings. Purchases use a USD allocation or remaining settled cash; sales use
whole-share quantities, including bot-origin holdings. Every order requires a
fresh preview and explicit real-money confirmation. The web has no broker access.

**LIVE warns that new purchases receive automatic management; CALIBRATING
purchases remain manually managed with no automatic exits.** Both place real
orders. Management is fixed per purchase: changing mode never transfers existing
holdings or cancels their protection. Supabase records entry origin, management
policy and manual sale origin separately.

The manual page has no purchase-mode picker; the saved default and existing
holding policies are unchanged, and each order preview still requires the
appropriate management acknowledgement. Holdings use linked-account IBKR
valuations and retain last-known numbers through missing updates and restarts,
with their original timestamp and a clear last-known/estimate label. These saved
values are display-only, never executable quotes or purchase authorization.
See `decisions/2026-12-30_manual-last-known-valuations.md` for why.

No additional password is required. Existing HTTPS/Cloudflare access is the trust
boundary: anyone with site access can confirm trades, so restrict direct backend
access. The separate automated-entry token panel remains on Dashboard, not here.
Manual orders work with automated entry permission ON or OFF; pending requests
and retained cash reservations safely fence competing automated entries without
toggling permission.

Sales cancel only explicitly previewed, durably identified bot protection and
restore it for confirmed bot-managed remainders. Unknown or external orders require
IBKR reconciliation. Whole-share IOC limits may fill partly or not at all; unknown
outcomes never auto-resubmit. Accounting and recovery are durable, not globally
atomic with IBKR.

Manual cash uses fresh, completed IBKR account downloads and supports today's
`SettledCashByDate` as well as scalar `SettledCash`. USD ledger cash caps the
budget, and negative currency balances block purchases. Missing, unsupported or
timed-out cash evidence displays a specific reason, never an estimated spending
balance. The worker does not re-request the executor's active legacy account
subscription. See `decisions/2026-12-30_ibkr-manual-cash-snapshots.md` for why.

Apply the original ownership migration if missing, then
`migrations/20261211_standalone_manual_trading.sql` to live Supabase. Deploy matching
protocol-2 web/executor images and preserve the shared control volume; unresolved
legacy handovers/orders require reconciliation. No production changes or real
orders are performed while authoring this patch.
The host `.env` must provide the resolved same-project service-role credential
as `INTRADAY_SUPABASE_KEY`, even with local research. Compose supplies it as
`SUPABASE_KEY` only to `execution-agent`; other services keep the ordinary key.
Missing/empty input stops configuration rather than falling back to public access.
Credential changes require executor recreation, not a gateway restart or new
database grants. See `decisions/2026-12-14_executor-private-supabase-key.md` for why.
See [setup, lifecycle and recovery](docs/manual_trading.md) and
`decisions/2026-12-11_standalone-manual-trading.md` for why.
