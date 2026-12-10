"""Synthetic, offline research-only market-gate comparisons."""
import copy

import pytest

import intraday_replay as capture
import shadow_engine as shadow
from research import auto_calibration as automatic
from research import calibrate_intraday as calibration
from test_intraday_replay import DAY, records  # noqa: F401
from test_intraday_calibration import shift_window
from test_shadow_engine import seed_and_frames, durable_records

EXPERIMENT = {"name": "research_market_gate_off", "disable_market_gate": True}


def windows(records, *, market_allowed=False, schema_ok=True, margin_loan=0, grade="A",
            holdout_days=1):
    data = capture.build_dataset(records, DAY, DAY)
    for event in data["events"]:
        if "cycle_gates" in event:
            event["cycle_gates"].update(
                market_allowed=market_allowed, schema_ok=schema_ok, margin_loan=margin_loan)
        for trigger in event.get("triggers", []):
            trigger["ai_grade"] = grade
    seed, frames = seed_and_frames(data)
    for day in range(1, holdout_days + 1):
        later = shift_window(data, days=day)
        for event in later["events"]:
            for key in ("cycle_id", "preceding_buy_cycle_id"):
                if key in event.get("cycle_context", {}):
                    event["cycle_context"][key] = f"later-{day}-" + event["cycle_context"][key]
        _, more = seed_and_frames(later)
        frames.extend(more)
    _, rows = durable_records(seed, frames)
    return (shadow.export_shadow_dataset(seed, rows, DAY, DAY),
            shadow.export_shadow_dataset(seed, rows, "2026-09-29",
                                         "2026-09-30" if holdout_days == 2 else "2026-09-29"))


def test_separate_candidate_keeps_source_and_baseline_immutable(records):
    training, holdout = windows(records)
    before = copy.deepcopy((training, holdout))
    fingerprint = shadow.engine_fingerprint()
    baseline = calibration._run(training, calibration.BASELINE)[0]
    plan = calibration.select(training, {"experiments": [EXPERIMENT]})
    calibration.verify_plan(plan)
    candidate = calibration._run(training, calibration.experiments({"experiments": [EXPERIMENT]})[0])[0]
    assert not any(f["ticker"] == "CANDIDATE" and f["side"] == "BUY" for f in baseline["fills"])
    assert any(f["ticker"] == "CANDIDATE" and f["side"] == "BUY" for f in candidate["fills"])
    assert candidate["variant"] == "research_only_market_gate_disabled"
    assert candidate["market_gate_overrides"]
    assert plan["selected_name"] == EXPERIMENT["name"]
    assert plan["candidate_trial_count"] == 1
    result = calibration.evaluate(plan, holdout)
    assert result["recommendation"] == "research_only_market_gate_comparison"
    policy = {
        "min_completed_positions": 10, "min_distinct_sessions": 10,
        "min_improvement_usd": 1000, "max_drawdown_increase_pp": 1,
        "max_worst_loss_increase_usd": 100, "min_positive_tickers": 3,
        "max_largest_contributor_fraction": 0.5,
    }
    eligibility = automatic.assess_evaluation(result, policy)
    assert result["baseline"]["summary"]["n_completed_positions"] == 0
    assert "Baseline completed positions 0 below required 10" in eligibility["reasons"]
    assert not eligibility["eligible"]
    assert any("research-only" in reason for reason in eligibility["reasons"])
    assert calibration._run(training, calibration.BASELINE)[0] == baseline
    assert (training, holdout) == before
    assert shadow.engine_fingerprint() == fingerprint


def test_allowed_gate_matches_existing_window_engine_and_tie_still_evaluates(records):
    training, _ = windows(records, market_allowed=True)
    expected = shadow.replay_window(training)
    actual = calibration._market_gate_run(training)
    assert {k: v for k, v in actual.items() if k not in ("variant", "market_gate_overrides")} == {
        k: v for k, v in expected.items() if k != "variant"}
    assert actual["market_gate_overrides"] == []
    plan = calibration.select(training, {"experiments": [EXPERIMENT]})
    assert plan["selected_name"] == EXPERIMENT["name"]
    assert plan["training_trials"][1]["summary"]["equity_delta_vs_recorded_config_baseline"] == 0
    calibration.verify_plan(plan)


@pytest.mark.parametrize("kwargs", [{"schema_ok": False}, {"margin_loan": 100}, {"grade": "D"}])
def test_other_gates_still_block_entries(records, kwargs):
    training, _ = windows(records, **kwargs)
    result = calibration._market_gate_run(training)
    assert not any(f["ticker"] == "CANDIDATE" and f["side"] == "BUY" for f in result["fills"])


def test_automatic_neighbors_never_disable_market_gate(records):
    training, _ = windows(records)
    candidates = automatic.parameter_candidates(training)
    assert not any(row.get("disable_market_gate") for row in candidates["experiments"])
    requested = automatic.parameter_candidates(training, requested_experiments=[EXPERIMENT])
    assert len(requested["experiments"]) == 1
    assert requested["experiments"][0]["disable_market_gate"] is True
    frozen = automatic.freeze_selection(training, automatic.DEFAULT_SETTINGS, [EXPERIMENT])
    assert frozen["selection"]["selected_name"] == EXPERIMENT["name"]


def test_future_portfolio_is_not_reset_between_sessions(records, monkeypatch):
    training, holdout = windows(records, holdout_days=2)
    calibration.validate_dataset(holdout)
    calls = []
    original = shadow._engine

    def initialize(state):
        calls.append(state["last_timestamp"])
        return original(state)

    monkeypatch.setattr(shadow, "_engine", initialize)
    result = calibration._market_gate_run(holdout)
    assert len(calls) == 1
    assert result["sessions_count"] == 2
    buys = [fill for fill in result["fills"] if fill["ticker"] == "CANDIDATE" and fill["side"] == "BUY"]
    assert len(buys) == 1
    assert any(p["ticker"] == "CANDIDATE" for p in result["open_positions"])


def test_negative_training_comparison_does_not_change_predeclared_choice():
    trials = [
        {"name": "baseline", "status": "modeled", "settings_diff": [],
         "summary": {"equity_delta_vs_recorded_config_baseline": 0}},
        {"name": EXPERIMENT["name"], "status": "modeled", "settings_diff": ["changed"],
         "summary": {"equity_delta_vs_recorded_config_baseline": -100}},
    ]
    assert calibration.winner(trials) == "baseline"
    assert calibration.selection_choice(trials, [EXPERIMENT]) == EXPERIMENT["name"]


@pytest.mark.parametrize("rows", [
    [{**EXPERIMENT, "disable_market_gate": False}],
    [{**EXPERIMENT, "disable_market_gate": 1}],
    [{**EXPERIMENT, "disable_ai_veto": True}],
    [{**EXPERIMENT, "decision_config": {"min_trigger_score": 0}}],
    [EXPERIMENT, {"name": "another"}],
])
def test_reject_ambiguous_or_combined_experiments(rows):
    with pytest.raises(calibration.CalibrationError):
        calibration.experiments({"experiments": rows})


def test_incomplete_live_capture_not_usable(records):
    data = capture.build_dataset(records, DAY, DAY)
    with pytest.raises(calibration.CalibrationError, match="schema3"):
        calibration.select(data, {"experiments": [EXPERIMENT]})
