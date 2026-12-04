"""Isolated arming experiments, frozen capture semantics and deployable live parity."""
import copy
from dataclasses import replace
import json
import os
import subprocess
import sys

import pytest

import exit_core as ec
import exit_rules as er
import intraday_replay as capture
import research_configuration
import shadow_engine as shadow
from research import calibrate_intraday as calibration
from research import calibration_deployment as deployment
from research import live_rule_replay as core
from test_intraday_replay import DAY, records  # noqa: F401
from test_shadow_engine import seed_and_frames, durable_records


def position(peak=2.5):
    return dict(buy_price=100, shares=10, closed_above_entry=True,
                highest_unrealized_pct=peak, scaled_out=False, stop_loss_pct=.07)


@pytest.mark.parametrize("arm,peak,armed", [
    (.02, 1.999, False), (.02, 2, True), (.02, 2.5, True),
    (.03, 2.5, False), (.03, 2.999, False), (.03, 3, True),
])
def test_explicit_arm_controls_bot_floor_and_broker_backstop(arm, peak, armed):
    pos = position(peak)
    level, phase = er.prove_it_stop_level(
        pos, 100, 1, peak, prove_it_p2_arm_gain_pct=arm)
    hard = er.hard_stop_price(pos, 100, peak, prove_it_p2_arm_gain_pct=arm)
    assert (level, phase) == ((99, "phase2") if armed else (None, "phase2-unarmed"))
    assert hard == (98.01 if armed else round(100 * (1 - er.MAX_LOSS_PCT), 2))
    cfg = replace(ec.config_from_module(research_configuration), prove_it_p2_arm_gain_pct=arm)
    decision = ec.evaluate_exit(pos, ec.ExitContext(98.9, 1, 1), cfg)
    assert decision.action == (ec.ARM_PROVE_IT if armed else ec.HOLD)
    above_floor = ec.evaluate_exit(pos, ec.ExitContext(100, 1, 1), cfg)
    assert above_floor.desired_hard == hard


def test_phase1_and_power_hold_are_unchanged():
    cfg = ec.config_from_module(research_configuration)
    for pos, ctx in [
        (dict(position(), closed_above_entry=False), ec.ExitContext(99.5, 0, 0)),
        (position(), ec.ExitContext(100, 1, 1, power_hold_armed=True)),
    ]:
        assert ec.evaluate_exit(pos, ctx, replace(cfg, prove_it_p2_arm_gain_pct=.02)) == (
            ec.evaluate_exit(pos, ctx, replace(cfg, prove_it_p2_arm_gain_pct=.03)))


def test_legacy_capture_uses_frozen_arm_never_current_default(records, monkeypatch):
    data = capture.build_dataset(records, DAY, DAY)
    assert "prove_it_p2_arm_gain_pct" not in data["exit_config"]
    before = copy.deepcopy(data)
    monkeypatch.setattr(er, "PROVE_IT_P2_ARM_GAIN_PCT", .03)
    assert core.exit_config_snapshot(data["exit_config"], data["shared_exit_rules"]).prove_it_p2_arm_gain_pct == .02
    original = calibration.settings(data)
    assert original["exit_config"]["prove_it_p2_arm_gain_pct"] == .02
    effective, changes = calibration.effective_settings(original, calibration.BASELINE)
    assert effective["exit_config"]["prove_it_p2_arm_gain_pct"] == .02
    assert not changes
    assert data == before
    with pytest.raises(core.ReplayInputError, match="snapshot differs"):
        core._Replay(data, False)
    with pytest.raises(core.ReplayInputError, match="missing frozen"):
        core.exit_config_snapshot(data["exit_config"], {})


def test_explicit_capture_must_match_recorded_shared_arm(records):
    data = capture.build_dataset(records, DAY, DAY)
    data["exit_config"]["prove_it_p2_arm_gain_pct"] = .03
    with pytest.raises(core.ReplayInputError, match="must match shared_exit_rules"):
        core._Replay(data, False)


def decline_dataset(records):
    records[0]["payload"]["positions"][0].update(highest_unrealized_pct=2.5, hwm_price=102.5)
    for row in records[1:]:
        row["payload"]["market_observations"]["HELD"]["price"] = (
            100 if row["occurred_at"][11:16] == "09:30" else 98.5)
    return capture.build_dataset(records, DAY, DAY)


@pytest.mark.parametrize("shadow_mode", [False, True])
def test_candidates_are_isolated_and_change_current_model_decisions(records, shadow_mode):
    data = decline_dataset(records)
    if shadow_mode:
        seed, frames = seed_and_frames(data)
        _, rows = durable_records(seed, frames)
        data = shadow.export_shadow_dataset(seed, rows, DAY, DAY)
    before, shared = copy.deepcopy(data), core.shared_rule_snapshot()
    experiment = calibration.experiments({"experiments": [
        {"name": "arm3", "exit_config": {"prove_it_p2_arm_gain_pct": .03}}
    ]})[0]
    baseline, _, _ = calibration._run(data, calibration.BASELINE)
    candidate, effective, changes = calibration._run(data, experiment)
    again, _, _ = calibration._run(data, calibration.BASELINE)
    assert baseline == again
    assert data == before
    assert core.shared_rule_snapshot() == shared
    assert effective["exit_config"]["prove_it_p2_arm_gain_pct"] == .03
    assert changes == [dict(field="exit_config.prove_it_p2_arm_gain_pct", original=.02, effective=.03)]
    assert baseline["closed_position_count"] == 1
    assert candidate["closed_position_count"] == 0
    assert baseline["brackets"][0]["hard_price"] == 98.01
    candidate_holds = [d for d in candidate["decisions"] if d["action"] == ec.HOLD]
    assert candidate_holds[0]["exit_decision"]["prove_it_phase"] == "phase2-unarmed"


def test_scale_out_rebuild_uses_candidate_arm_not_global(records):
    records[0]["payload"]["positions"][0].update(highest_unrealized_pct=4.5, hwm_price=104.5)
    for row in records[1:]:
        row["payload"]["market_observations"]["HELD"]["price"] = 104.5
    data = capture.build_dataset(records, DAY, DAY)
    experiment = calibration.experiments({"experiments": [
        {"name": "arm10", "exit_config": {"prove_it_p2_arm_gain_pct": .10}}
    ]})[0]
    candidate, _, _ = calibration._run(data, experiment)
    assert candidate["decisions"][1]["action"] == ec.SCALE_OUT
    assert candidate["brackets"][0]["hard_price"] == round(100 * (1 - er.MAX_LOSS_PCT), 2)


@pytest.mark.parametrize("value", [False, None, 0, .0049, .1001, float("nan"), float("inf")])
def test_arm_allowlist_and_deployment_bounds(value):
    config = research_configuration.effective_config()
    experiment = {"name": "bad", "exit_config": {"prove_it_p2_arm_gain_pct": value}}
    with pytest.raises(calibration.CalibrationError):
        calibration.experiments({"experiments": [experiment]})
    with pytest.raises(deployment.DeploymentError):
        deployment.candidate_configuration(config, experiment)


def test_config_capture_and_approved_environment_load_the_same_arm():
    baseline = research_configuration.effective_config()
    assert baseline["exit_config"]["prove_it_p2_arm_gain_pct"] == er.PROVE_IT_P2_ARM_GAIN_PCT
    candidate = deployment.candidate_configuration(baseline, {
        "exit_config": {"prove_it_p2_arm_gain_pct": .03}})
    overlay = deployment.environment(candidate)
    assert "PROVE_IT_P2_ARM_GAIN_PCT=0.03\n" in overlay
    assert candidate["shared_exit_rules"]["PROVE_IT_P2_ARM_GAIN_PCT"] == .03
    env = os.environ.copy()
    env.update(line.split("=", 1) for line in overlay.splitlines() if line and not line.startswith("#"))
    result = subprocess.run([sys.executable, "-c",
        "import json; import research_configuration as r; import exit_rules as e; "
        "print(json.dumps({'config':r.effective_config(),"
        "'stop':e.prove_it_stop_level({'closed_above_entry':True},100,1,2.5),"
        "'hard':e.hard_stop_price({'closed_above_entry':True},100,2.5)}))"],
        check=True, capture_output=True, text=True, env=env)
    loaded = json.loads(result.stdout)
    assert deployment.config_snapshot(loaded["config"]) == deployment.config_snapshot(candidate)
    assert loaded["stop"] == [None, "phase2-unarmed"]
    assert loaded["hard"] == round(100 * (1 - er.MAX_LOSS_PCT), 2)


def test_legacy_deployment_requires_new_explicit_campaign():
    baseline = research_configuration.effective_config()
    baseline["exit_config"].pop("prove_it_p2_arm_gain_pct")
    with pytest.raises(deployment.DeploymentError, match="new campaign"):
        deployment.candidate_configuration(baseline, {"decision_config": {"min_trigger_score": 70}})


def test_engine_identity_ignores_only_parameter_and_keeps_other_rules(monkeypatch):
    before, shadow_before = calibration.engine_fingerprint(), shadow.engine_fingerprint()
    monkeypatch.setattr(er, "PROVE_IT_P2_ARM_GAIN_PCT", .03)
    assert calibration.engine_fingerprint() == before
    assert shadow.engine_fingerprint() == shadow_before
    monkeypatch.setattr(er, "PROVE_IT_P2_FLOOR_PCT", -.02)
    assert calibration.engine_fingerprint() != before
    assert shadow.engine_fingerprint() != shadow_before
