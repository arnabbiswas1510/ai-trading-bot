"""Reviewed research leads, never historical data masquerading as future evidence."""
import copy

from research.calibrate_intraday import experiments


REVIEWED_REQUESTS = (
    {
        "id": "review-2026-12-04-proveit-arm3",
        "kind": "parameter",
        "title": "November review: test Phase 2 protection at +3% instead of +2%",
        "parent_id": None,
        "status": "investigation_approved",
        "artifact": {},
        "request": {
            "experiment": {
                "name": "nov2026_proveit_arm3",
                "exit_config": {"prove_it_p2_arm_gain_pct": 0.03},
            },
            "requested_by": "reviewed_repository_hypothesis",
            "note": "Operator-authorized research only; deployment still requires separate approval.",
            "research_evidence": {
                "source": "decisions/2026-12-04_november-exit-parameter-review.md",
                "scope": "historical_hypothesis_not_holdout",
                "sale_rows": 68,
                "positions": 67,
                "last_exit": "2026-09-29",
                "historical_stop_only_runon_improvement_usd": 4812.09,
                "historical_stop_only_slot_improvement_usd": 6368.19,
                "historical_broker_and_partial_sale_improvement_usd": 4355.92,
                "rationale": (
                    "Later arming improved several historical comparisons. Prioritize a "
                    "current-engine comparison rather than rediscovering the hypothesis."
                ),
                "limitations": [
                    "The 68 sale rows were already inspected and cannot count as unseen evaluation.",
                    "Historical models did not reproduce the complete current trading strategy.",
                    "Broker/partial-sale and slot results are separate experiments, not one result.",
                    "No October or November closed sales were available; production shadow corroboration was unavailable.",
                    "A fresh fixed future window, positive after-cost profit and all risk gates remain required.",
                ],
            },
        },
    },
)


def evidence_requests():
    """Return independent supported requests; persisted decisions take precedence."""
    rows = copy.deepcopy(REVIEWED_REQUESTS)
    for row in rows:
        row["request"]["experiment"] = experiments({
            "experiments": [row["request"]["experiment"]],
        })[0]
    return rows
