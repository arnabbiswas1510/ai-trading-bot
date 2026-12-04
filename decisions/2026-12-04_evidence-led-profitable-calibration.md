# Evidence-led calibration with a profitable-candidate gate and a visible finish

Date: 2026-12-04
Status: Accepted -- implementation, not a live strategy approval

## Context

The operator's purpose for calibration is to obtain an actionable strategy
improvement, not an indefinitely accumulating benchmark. The November review
identified a +3% Phase 2 arming hypothesis, but automatic calibration could not
express or deploy that field. Its existing improvement gate could also accept
a strategy that merely lost less: a change from -$2,000 to -$500 exceeds a
$1,000 relative-improvement target without being profitable.

Historical review evidence is valuable for choosing what to investigate.
Because those observations have already been inspected, they cannot count as
independent future evaluation. Prior findings and failed campaigns must remain
visible rather than being erased when the engine or source run changes.

The operator explicitly selected **positive profit after costs on the fixed
future evaluation window**, in addition to the existing improvement and risk
limits. Beating Treasury returns is not a new approval requirement.

## Decision

### Preserve and use the November research lead

`research/calibration_hypotheses.py` contains reviewed, research-only requests.
The worker inserts each stable request ID once into the existing transactional
inbox. It never resets an existing rejected, deferred, enrolled or completed
request. The initial request is `review-2026-12-04-proveit-arm3`, experiment
`nov2026_proveit_arm3`, changing only the supported arming fraction to `0.03`.

This operator-authorized numeric investigation is prioritized ahead of ordinary
automatic neighbours when enrolled. The immutable campaign retains its source
ADR, historical counts, rationale and limitations. All training attempts remain
in the existing artifact even if another candidate wins or no change is selected.
Historical dollar deltas are explanatory provenance, never added to training
or future-evaluation profits.

The UI displays this evidence on the request and its linked campaign. A
previously rejected lead requires a deliberate new linked request; a restart
does not grant permission to retry it.

### Make the arming hypothesis expressible without changing live defaults

Add `exit_config.prove_it_p2_arm_gain_pct`, a fraction bounded from `0.005`
through `0.10`, to research and approved-deployment allowlists. `0.02` remains
the live default; `0.03` is only a candidate. Shared exit decisions and protective
floor calculations receive the candidate's own value explicitly rather than
mutating globals shared by competing portfolios.

Approved artifacts map the field to `PROVE_IT_P2_ARM_GAIN_PCT` and keep the
recorded shared-rule mirror consistent. Older snapshots must derive a missing
field only from their own frozen rule snapshot, never from today's runtime.
Existing source/engine provenance checks remain binding.
Portfolio phase labels, arming targets and tooltips read this effective setting
from the existing API. Omitted legacy values are labelled defaults; invalid
reported values cannot silently masquerade as +2%.

### Require actual positive modelled profit, not only relative improvement

`assess_evaluation()` requires candidate `net_profit > 0` after modelled costs.
Zero fails. Existing minimum improvement, completed positions, distinct sessions,
drawdown, worst-loss and contributor limits all still apply. A missing risk
policy still blocks approval. This profitability rule is not an optional flag
that a caller can disable.

The approval endpoint recomputes eligibility; a cached `eligible=true` cannot
bypass the gate. The changed engine fingerprint prevents retroactive approval
under new rules. Earlier training may remain informative even if unprofitable;
only independently evaluated profitable candidates can qualify for deployment.
Profit includes marked open holdings, not just realised sale proceeds.

### End each campaign explicitly and pause at an actionable recommendation

The candidate and future evaluation dates remain fixed before observations
arrive. Full-window outcomes are **qualified**, **no change**, or
**inconclusive**. Too few completed positions is inconclusive, not a reason to
extend the window until the numbers pass.

Allow publication of the final session's observations until the **next exchange
session opens**. That overnight/weekend grace adds no trading observations to
the experiment. On the first worker poll at or after that deadline, if
reserved-session evidence is still missing, record a terminal
blocked/inconclusive campaign with its reason and existing evidence intact.
Unusable or superseded source runs also retain an explicit inconclusive outcome.
The UI distinguishes the evaluation end from the publication deadline.

A `ready` recommendation pauses new campaign selection until the operator
approves, rejects or defers it. Health reports `awaiting_approval`, not a broken
worker. Approval still means permission for a specific artifact, not evidence
of deployment. An enabled worker can conduct later research after the decision;
this is not a promise that the overall strategy search must find a winner.

## Rollout and limits

No live arming threshold, order, real-entry permission or production database
row changes when this patch is authored. The reviewed request is inserted only
when the upgraded worker runs against its selected research store. No new table
or migration is required.

Old evidence is retained, but an engine upgrade cannot silently resume an old
frozen campaign or manufacture continuity across source runs. It needs a
compatible source recording and a new candidate selection followed by unused
future observations. The existing policy still needs five training sessions and
ten future sessions in the documented production configuration, plus the
completed-position requirements. Those are minimum usable observations, not a
guaranteed completion date. Missing inputs must be reported rather than counted.
The deadline does not claim that an offline worker can publish its own result.

A qualified candidate produces the existing approval-ready deployment artifact.
The operator approves and applies it from an authorized machine; live-entry
permission remains separate. Positive simulated profit is a screening condition,
not a guarantee of positive live returns. Slippage, partial fills, market changes
and unsupported execution paths remain limitations of sampled replay.

See `docs/interactive_calibration.md`, `docs/configuration.md` and
`docs/sell_logic.md` for the current workflow. Historical hypothesis evidence is
in `2026-12-04_november-exit-parameter-review.md`.
