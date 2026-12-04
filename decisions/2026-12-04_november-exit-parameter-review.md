# November exit-parameter review: retain settings, investigate the +3% arm

Date: 2026-12-04
Status: Accepted -- review recorded; current-execution validation remains open

## Decision

Complete the overdue November 20 review using the available closed-sale history.
It subsumes the missed October 20 checkpoint. Change no trading parameter,
broker order, live-entry permission or production data. Keep the existing
`exit-parameters-proveit` register entry active, with the next date December 20.
The +3% Phase 2 arming threshold merits further investigation, not deployment.

## Sample and measurement boundaries

**n = 68 closed-sale rows**, versus 52 at the September 18 review: 36 losing
rows, 32 winning rows, 67 distinct ticker/entry-timestamp positions, 40 tickers
and 34 entry dates. One position has multiple sale rows; 68 is not 68 independent
positions. Supabase returned all 68 rows, confirmed by `Content-Range 0-67/68`.
Exits span July 14 through **September 29, 2026**. There are no October or
November exits in this source. Recorded realised P&L totals **-$5,075.84**.
These are not new November-market observations.

All rows had usable five-minute history. Companion experiments extended each
window 30 calendar days beyond its sale date. The merged-position timeline
peaks at five simultaneous positions; the actual-exit control blocks zero
entries. Those checks support the slot experiment's internal consistency, not
equivalence to actual brokerage execution.

`research/exit_rule_replay.py` is a historical selected-rule model.
Its `SHIPPED` row polls Phase 1 and arms a trailing exit; current
`exit_rules.py` instead specifies a broker-held static stop at the Phase 1 band.
The `LIVE BASELINE` label only adds modelled partial sales. Neither row
reproduces the complete current bot. No deployed overrides were verified.
See `2026-09-30_recorded-input-replay-and-fidelity-boundaries.md`.

## Scheduled sweep: history ending on the actual sale date

Dollar figures below are **additional modelled profit relative to recorded
sales**, not actual profit, and not incremental gains from changing today's bot.

| Historical configuration | Delta vs actual sales | Winning rows harmed |
|---|---:|---:|
| Stop-only `SHIPPED`, Phase 2 arm +2% | +$8,856.71 | 2 |
| Same experiment, Phase 2 arm +3% | +$9,624.80 | 1 |
| Historical partial-sale model, `LIVE BASELINE` | +$8,049.72 | 4 |

The stop-only reference helps 27 rows and harms 14. Its largest contributor is
CDNA +$1,795.21; excluding that row leaves +$7,061.50. Seven rows each contribute
over $1,000. Its overall result is not dominated by a single row.

The +3% candidate adds **$768.09** over the +2% reference: AMD +$566.74,
DXCM +$156.71, GE +$72.99, GNK -$28.35. AMD supplies 73.8% of that difference.
Removing the best contributor leaves $201.35; removing the best three leaves
-$28.35. This truncated comparison alone fails the repeatability requirement.
It also cannot fully measure a rule designed to hold longer.

The old claim **"Zero winners were harmed"** described the September sample,
not this one. The current stop-only experiment reduces CDNA's recorded profit by
$714.41 and AMD's by $566.74; the +3% candidate avoids the AMD reduction but not
CDNA's. The historical partial-sale reference additionally harms LPG and ECO.

## Longer holding periods and occupied position slots

A run-on window includes prices after the actual sale, making later exits
measurable. Slot cost accounts for real later entries that cannot be taken
because a hypothetical longer hold still occupies one of the five positions.

For the historical stop-only +3% candidate, the 30-day experiment improves over
the matching +2% reference by **$4,812.09**, helping six rows and harming one.
Removing its best contributor leaves $3,503.69; removing its best three leaves
$1,212.55. The largest ticker, DHT, supplies 27.2%, rather than a majority.
After charging blocked entries, the candidate scores +$26,728.93 against actual
sales versus +$20,360.74 for the reference: an incremental **$6,368.19**.
The candidate blocks 24 entries versus 15 for the reference; avoided losing
entries explain why the slot-adjusted improvement is larger, not smaller.

Sensitivity experiments with `p1_hard_max_day=99` (broker-hard Phase 1) and
historical 33%-at-4% partial sales still favour +3% by **$4,355.92** on the
30-day window. Five rows improve and one worsens; the largest contributes
32.7%. Removing the best three leaves **$606.84**, barely above the $500
screening threshold. This is encouraging but remains the same retrospectively
selected sample and an incomplete execution model. This partial-sale sensitivity
has no matching validated portfolio/slot simulation; do not attach the
stop-only $6,368.19 slot result to it.

Widening the profit-lock trail from 1.5% to 5% improves the stop-only slot
experiment by $4,896.17, but NTRA supplies 121.5% of its isolated per-row
improvement: other names collectively lose. An 8% trail loses $4,156.24 against
the slot-adjusted reference. Lowering power hold to +5% loses $4,428.93 after
blocked entries. None justifies deployment. Power hold at +10% still produces
identical modelled results to the reference.

## Other parameter questions

Single-variable comparisons preserve the historical reference's other settings:

| Candidate | Change vs historical reference | Interpretation |
|---|---:|---|
| Day-0 band 0.75% instead of 1% | +$38.50 | Below $500; harms an additional winner |
| Later Phase 1 band 3.5% instead of 3% | +$172.08 | Below $500; only two rows improve |
| Later band 1.5%, 2%, or 2.5% | -$1,680.10 / -$1,960.87 / -$2,476.79 | No support for tightening |
| Phase 2 floor -0.5% instead of -1% | -$1,585.13 | Harms an additional winner |
| Phase 2 floor -1.5% instead of -1% | -$457.70 | No improvement in this bounded experiment |
| Preserve Phase 1 band while proven but unarmed | -$1,392.98 | Harms an additional winner |

These are bounded historical diagnostics, not a ranking of longer-hold policies.
The broker-hard-all-Phase-1 row scores +$10,340.82 versus +$8,856.71 for polling,
but is already closer to the source's current mechanism, not a new proposal.
The Phase 2 broker-backstop slack and replacement-rotation policy remain
unmeasured. No conclusion about their optimal values follows.

## Corrections and remaining evidence

The September record's **+$10,669 stop-only / +$10,762 "LIVE"** cannot be
compared directly with today's **+$8,856.71 / +$8,049.72** as pure sample growth.
Replaying just the first 52 rows with today's code and fetched history yields
**+$10,335.14 / +$9,596.45**. The additional 16 rows contribute
**-$1,478.43 / -$1,546.73**, respectively. The remaining differences from the
published September figures combine intervening harness/data changes; the
original frozen inputs are unavailable, so no finer attribution is asserted.
The September 30 erratum already identified partial-sale chronology defects.
No live setting is changed on either the old or new measurements.

Production shadow corroboration was unavailable: the local trading credential
cannot read `exit_shadow_log` (HTTP 401, PostgreSQL code 42501), and production
SSH required renewed Cloudflare Access authentication and timed out. That cloud
table is not proof of the currently selected research store's contents.
Do not interpret unavailable access as zero shadow observations.
No GitHub review issue was closed.

The review establishes a **research candidate**, not that the current strategy
has been revalidated or that +3% is safe to deploy. Before promotion, compare
the current execution model on complete recorded inputs, include partial sales
and blocked entries together, and evaluate a frozen candidate on later,
previously unused market data. Do not enable real buys just to collect evidence.

## Reproduction

Load credentials from the existing external secret file, then run:

```bash
python3 research/exit_rule_replay.py --proveit --top 80 --json /tmp/proveit.json
python3 research/exit_rule_replay.py --cliff
python3 research/exit_rule_replay.py --day0
python3 research/exit_rule_replay.py --runon
python3 research/exit_rule_replay.py --slotcost
python3 research/exit_rule_replay.py --jackknife
```

TLS verification worked; `--insecure` was unnecessary. Companion calculations
used these existing library functions on one shared hydrated input set, with
`dataclasses.replace(shipped_proveit(), p2_arm_gain=3.0)` for the extra arm
comparison. Use `score`, `jackknife` and
`score_slotcost(merge_positions(trades), config)`, with `hydrate(...,
runon_days=30)`. The bounded replay keeps bars through the sale date and sets
`runon_from=0`; its entire Prove-It result set matched the independent CLI run.
Single-variable and broker/partial-sale sensitivities use the fields and values
specified above. Raw inputs/results remain in private session artifacts, not
the repository. Future provider data can change the replay.

See `docs/sell_logic.md` for the current operational conclusion.
