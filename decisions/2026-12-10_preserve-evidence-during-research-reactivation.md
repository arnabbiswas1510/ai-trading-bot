# Preserve evidence when reactivating incompatible calibration research

Date: 2026-12-10
Status: Accepted

## Context

The operator authorized repairing and activating research only, preserving
existing evidence and leaving all live trading protections unchanged.
Deploying patch 125 supplied the isolated market-gate-disabled comparison but
did not grant investigation approval or make the previous source compatible.

The December 7 source run stopped after deployment. Its effective configuration
omitted `exit_config.prove_it_p2_arm_gain_pct`, which patch 124 made explicit at
`0.02`. The numerical threshold did not change. The source engine fingerprint
also changed, independently of configuration provenance. The published journal
contained 256 successful cycles followed by an explicit gap at sequence 257.
There were two complete sessions in that old run, not five.

Filling in the missing default would not repair the engine mismatch or recover
the missed observations. Rewriting the saved configuration, resealing the
checkpoint, deleting the gap, or quoting today's prices for missed cycles would
misrepresent the evidence.

## Decision

Use the existing explicit, evidence-preserving new-run operation. Keep every old
observation and checkpoint, with an additional SQLite backup in the persistent
shadow volume. Record the ordered old-event checksum before recovery and verify
it afterwards. The old run becomes superseded, not deleted or retroactively
compatible. A newly captured actual-account seed starts a separately identified
current-engine source.

Only the shadow research worker is stopped and restarted to release its
single-writer spool lock for `--queue-new-run`. No execution/gateway service is
restarted. No code change, compatibility bypass, live gate change, live-entry
activation, database reset or order submission is needed.

Create and explicitly approve one isolated `disable_market_gate: true`
investigation through the authenticated research API. Defer the older, unstarted
November Phase 2 +3% investigation with an audit note so it does not consume the
next campaign. Its request and historical evidence remain available for explicit
resumption; deferral is not rejection.

Preserve the five complete training sessions and ten fixed future evaluation
sessions, all current numerical risk requirements, and the unconditional ban on
deploying this market-gate comparison. Research approval is not deployment
approval. Zero completed baseline positions still fails the minimum-position
requirement.

## Verification and operational meaning

Recovery must be checked with a new run identifier, successful source loading,
published checkpoints and increasing observation sequence/timestamps, not merely
a heartbeat. Compare the archived evidence checksum and live-entry control
revision before and after the operation.

An independent replay of the actual partial prefix can test whether overriding
only the market gate permits hypothetical entries while other gates still act.
Record this as a diagnostic in the research request's audit history. It is not a
complete-session calibration result, not the scheduled challenger campaign, and
not evidence of profitability. No partial observation window is relabelled as a
valid training/holdout dataset.

The December 10 replacement began after the open. Assuming uninterrupted
compatible recording, its earliest five training sessions are December 11, 14,
15, 16 and 17. Its earliest ten future sessions are December 18, 21, 22, 23, 24,
28, 29, 30, 31 and January 4. These are conditional dates, not a promise of an
eligible recommendation. The worker reserves the actual window only when it
freezes the comparison after sufficient training evidence.

The operational request, deferral, source lineage and audit records reside in
persistent research storage. The patch documents the supported recovery; applying
it does not repeat those actions or modify strategy code.

Current procedure: [interactive calibration](../docs/interactive_calibration.md#compatibility-recovery-is-not-evidence-continuation).
