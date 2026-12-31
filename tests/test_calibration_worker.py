import copy
import datetime as dt
from unittest.mock import Mock, MagicMock

import pytest

from research import calibration_worker as worker
from research import auto_calibration
from test_intraday_replay import records  # noqa: F401
from test_shadow_calibration import training_and_holdout


@pytest.fixture(autouse=True)
def isolate_diagnostic_analytics(monkeypatch):
    monkeypatch.setattr(worker, "build_risk_report", Mock(return_value={
        "version": 1, "status": "partial", "reference_snapshot": {"fixture": True}}))
    monkeypatch.setattr(worker, "evidence_requests", lambda: [])


class MemoryStore:
    def __init__(self):
        self.config = {"revision": 0, "value": copy.deepcopy(auto_calibration.DEFAULT_SETTINGS)}
        self.rows = {}
        self.log = []
        self.health = None
        self.owner = None

    def settings(self):
        return copy.deepcopy(self.config)

    def list_proposals(self, limit=200):
        return copy.deepcopy(list(self.rows.values())[:limit])

    def has_proposal(self, identifier):
        return identifier in self.rows

    def proposal(self, identifier):
        return copy.deepcopy(self.rows[identifier])

    def deferred_status(self, identifier):
        return self.rows[identifier].get("_deferred_from", "evaluating")

    def research_queue(self):
        return [{key: copy.deepcopy(value) for key, value in row.items() if key != "artifact"}
                for row in self.rows.values()
                if row["status"] in ("evaluating", "deferred", "investigation_approved", "ready")]

    def risk_retry_queue(self):
        return [{"id": row["id"]} for row in self.rows.values()
                if row["status"] in ("evaluating", "ready", "no_change")
                and row.get("artifact", {}).get("risk_analytics", {}).get("retry_pending")][:1]

    def create_proposal(self, row):
        if row["id"] not in self.rows:
            self.rows[row["id"]] = {**copy.deepcopy(row), "revision": 0,
                                     "created_at": "2026-10-03T12:00:00+00:00"}
        return copy.deepcopy(self.rows[row["id"]])

    def update_proposal(self, identifier, revision, patch, event, note="", data=None, child=None):
        row = self.rows[identifier]
        if row["revision"] != revision:
            raise RuntimeError("Concurrent proposal edit")
        row.update(copy.deepcopy(patch), revision=revision + 1)
        if child:
            self.create_proposal(child)
        self.add_event(identifier, event, note, data)
        return copy.deepcopy(row)

    def refresh_risk_analytics(self, identifier, expected_revision, artifact, risk_analytics):
        self.update_proposal(identifier, expected_revision,
                             {"artifact": {**artifact, "risk_analytics": risk_analytics}},
                             "risk_reference_retry")

    def add_event(self, proposal_id, event, note="", data=None, event_id=None):
        identifier = event_id or str(len(self.log))
        if not any(row["id"] == identifier for row in self.log):
            self.log.append({"id": identifier, "proposal_id": proposal_id, "event": event,
                             "note": note, "data": data or {}, "notified_at": None})

    def set_health(self, status, error=None, metrics=None):
        self.health = {"status": status, "last_error": error, "metrics": metrics or {}}

    def claim(self, owner, seconds=1800):
        if self.owner:
            return False
        self.owner = owner
        return True

    def release(self, owner):
        assert self.owner == owner
        self.owner = None

    def events(self, pending_notifications=False):
        return [row for row in self.log if not pending_notifications or not row["notified_at"]]

    def mark_notified(self, identifier):
        next(row for row in self.log if row["id"] == identifier)["notified_at"] = "delivered"


def stamp(day, time="20:30"):
    return dt.datetime.fromisoformat(f"{day}T{time}:00+00:00")


def frozen(settings):
    return {"selection": {"selected_name": "candidate",
                           "training": {"observed_end": "2026-10-02T20:00:00+00:00"}},
            "settings": copy.deepcopy(settings), "hypotheses": []}


@pytest.fixture
def setup(monkeypatch):
    store = MemoryStore()
    source = {"run": {"id": "source-run"}}
    datasets = Mock()
    datasets.load.return_value = source
    datasets.completed_sessions.return_value = [
        "2026-09-28", "2026-09-29", "2026-09-30", "2026-10-01", "2026-10-02"]
    datasets.export.return_value = {"window": "training", "initial_positions": [],
                                    "events": [{"type": "buy_cycle", "session": "2026-10-02",
                                                "triggers": [{"ticker": "TEST"}]}]}
    monkeypatch.setattr(auto_calibration, "freeze_selection",
                        lambda data, settings, **kwargs: frozen(settings))
    return store, datasets


def test_future_windows_start_after_freeze_not_after_training():
    assert worker.future_sessions(stamp("2026-10-03", "18:00"), 2) == ["2026-10-05", "2026-10-06"]
    assert worker.future_sessions(stamp("2026-10-05", "14:00"), 1) == ["2026-10-06"]
    assert worker.future_sessions(stamp("2026-10-05", "12:00"), 1) == ["2026-10-05"]
    assert worker.future_sessions(stamp("2026-11-25", "22:00"), 2) == ["2026-11-27", "2026-11-30"]


def test_market_comparison_runs_fixed_future_window_without_training_gain(records):
    from test_market_gate_comparison import windows, EXPERIMENT
    training, holdout = windows(records, market_allowed=True)
    store = MemoryStore()
    store.config["value"].update(training_sessions=1, evaluation_sessions=1)
    store.create_proposal({"id": "old-evidence", "status": "no_change", "artifact": {"keep": True}})
    store.create_proposal({"id": "market-request", "kind": "rule", "status": "investigation_approved",
                           "request": {"experiment": EXPERIMENT}, "artifact": {}})
    datasets = Mock()
    datasets.load.return_value = {"run": {"id": "source-run"}}
    datasets.completed_sessions.return_value = ["2026-09-28"]
    datasets.export.return_value = training
    instance = worker.Worker(store, datasets, clock=lambda: stamp("2026-09-28"))
    instance.step()
    campaign = next(row for row in store.rows.values() if row["status"] == "evaluating")
    assert campaign["artifact"]["evaluation_start"] == "2026-09-29"
    assert campaign["artifact"]["evaluation_end"] == "2026-09-29"
    assert campaign["artifact"]["research_scope"]
    assert campaign["parent_id"] == "market-request"
    assert campaign["artifact"]["frozen"]["selection"]["training_trials"][1]["summary"][
        "equity_delta_vs_recorded_config_baseline"] == 0
    datasets.completed_sessions.return_value = ["2026-09-28", "2026-09-29"]
    datasets.export.return_value = holdout
    instance.clock = lambda: stamp("2026-09-29")
    instance.step()
    completed = store.rows[campaign["id"]]
    assert completed["status"] == "no_change"
    assert completed["artifact"]["evaluation_complete"] is True
    assert completed["artifact"]["completion"]["outcome"] == "inconclusive"
    assert not completed["artifact"]["evaluation"]["eligibility"]["eligible"]
    assert store.rows["old-evidence"]["artifact"] == {"keep": True}


def test_freezes_one_campaign_and_deduplicates_week(setup):
    store, datasets = setup
    now = stamp("2026-10-03", "18:00")
    instance = worker.Worker(store, datasets, clock=lambda: now)
    instance.step()
    row = next(iter(store.rows.values()))
    assert row["status"] == "evaluating"
    assert row["artifact"]["evaluation_start"] == "2026-10-05"
    assert row["artifact"]["evaluation_end"] == "2026-10-09"
    store.rows[row["id"]]["status"] = "no_change"
    instance.step()
    assert len(store.rows) == 1
    assert len(store.log) == 1


def test_diagnostic_risk_reports_are_stored_separately_from_strategy_plan(setup):
    store, datasets = setup
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    row = next(iter(store.rows.values()))
    assert row["artifact"]["risk_analytics"]["training"]["status"] == "partial"
    assert "risk_analytics" not in row["artifact"]["frozen"]["selection"]
    assert row["artifact_sha256"] == worker.calibrate_intraday.digest(row["artifact"])


def test_risk_math_failure_is_visible_without_changing_selection(setup, monkeypatch):
    store, datasets = setup
    monkeypatch.setattr(worker, "build_risk_report", Mock(side_effect=ValueError("Invalid daily marks")))
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    row = next(iter(store.rows.values()))
    assert row["status"] == "evaluating"
    assert row["artifact"]["risk_analytics"]["training"]["status"] == "unavailable"
    assert row["artifact"]["risk_analytics"]["training"]["error"] == "Invalid daily marks"
    preserved = {"reference_snapshot": {"previous": "immutable"}}
    assert worker.Worker._risk_analytics({}, {}, previous=preserved)["reference_snapshot"] == preserved["reference_snapshot"]


@pytest.mark.parametrize("status", ["ready", "no_change", "evaluating"])
def test_terminal_and_active_reference_retries_do_not_change_strategy(setup, monkeypatch, status):
    store, datasets = setup
    old = {"calculation_inputs": {"exact": "recorded"}, "reference_snapshot": {"status": "unavailable"}}
    artifact = {"frozen": {"selection": {"unchanged": True}},
                "evaluation_complete": True, "risk_analytics": {"training": old, "evaluation": old, "retry_pending": True}}
    store.create_proposal({"id": "retry", "status": status, "artifact": artifact})
    monkeypatch.setattr(worker, "refresh_risk_reference", lambda saved: {
        **saved, "reference_snapshot": {"status": "available"}})
    worker.Worker(store, datasets)._retry_risk_analytics()
    result = store.proposal("retry")
    assert result["status"] == status
    assert result["artifact"]["frozen"] == artifact["frozen"]
    assert result["artifact"]["evaluation_complete"]
    assert not result["artifact"]["risk_analytics"]["retry_pending"]
    assert result["artifact"]["risk_analytics"]["training"]["reference_snapshot"]["status"] == "available"
    datasets.load.assert_not_called()


@pytest.mark.parametrize("status", ["approved", "rejected", "deferred"])
def test_reference_retry_does_not_mutate_operator_frozen_states(setup, monkeypatch, status):
    store, datasets = setup
    row = store.create_proposal({"id": "no-retry", "status": status,
                                "artifact": {"risk_analytics": {"retry_pending": True}}})
    retry = Mock()
    monkeypatch.setattr(worker, "refresh_risk_reference", retry)
    worker.Worker(store, datasets)._retry_risk_analytics()
    retry.assert_not_called()
    assert store.proposal("no-retry") == row


def test_risk_refresh_losing_approval_race_is_not_retried_as_a_write(setup, monkeypatch):
    store, datasets = setup
    store.create_proposal({"id": "race", "status": "ready",
                          "artifact": {"risk_analytics": {"retry_pending": True}}})
    refresh = Mock(side_effect=worker.Conflict("Approved concurrently"))
    monkeypatch.setattr(store, "refresh_risk_analytics", refresh)
    worker.Worker(store, datasets)._retry_risk_analytics()
    refresh.assert_called_once()


def test_missing_source_is_visible_not_zero_performance(setup):
    store, datasets = setup
    datasets.load.side_effect = worker.WaitingForData("No shadow runs.")
    instance = worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03"))
    instance.step()
    instance.step()
    assert store.health["status"] == "waiting_for_data"
    assert store.rows == {}
    assert len(store.log) == 1
    assert "No calibrated recommendation" in store.log[0]["note"]


def test_empty_flat_training_waits_for_inputs_without_freezing_or_resetting(setup, monkeypatch):
    store, datasets = setup
    datasets.export.return_value = {"initial_positions": [], "events": [
        {"type": "buy_cycle", "session": "2026-10-02", "triggers": []}]}
    freeze = Mock(side_effect=AssertionError("Empty windows must not launch a parameter search"))
    monkeypatch.setattr(auto_calibration, "freeze_selection", freeze)
    instance = worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03"))
    instance.step()
    instance.step()
    assert store.rows == {}
    assert store.health["status"] == "waiting_for_data"
    assert store.health["metrics"]["input_activity"] == {
        "buy_cycles": 1, "candidate_appearances": 0, "sessions_with_candidates": 0,
        "starting_positions": 0, "has_opportunities": False,
    }
    assert "elapsed sessions are not trading evidence" in store.health["last_error"]
    assert len(store.log) == 1
    assert store.log[0]["data"]["notification"]
    freeze.assert_not_called()


def test_existing_holdings_still_allow_exit_research_without_new_candidates(setup):
    store, datasets = setup
    datasets.export.return_value = {"initial_positions": [{"ticker": "HELD"}], "events": [
        {"type": "buy_cycle", "session": "2026-10-02", "triggers": []}]}
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    row = next(iter(store.rows.values()))
    assert row["status"] == "evaluating"
    assert row["artifact"]["training_activity"]["starting_positions"] == 1
    assert row["artifact"]["training_activity"]["has_opportunities"]


def test_empty_evaluation_preserves_fixed_window_and_shows_input_wait(setup, monkeypatch):
    store, datasets = setup
    instance = worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03"))
    instance.step()
    proposal = copy.deepcopy(next(iter(store.rows.values())))
    datasets.completed_sessions.return_value = ["2026-10-05"]
    datasets.export.return_value = {"initial_positions": [], "events": [
        {"type": "buy_cycle", "session": "2026-10-05", "triggers": []}]}
    monkeypatch.setattr(worker.calibrate_intraday, "validate_dataset",
                        lambda _: {"observed_start": "2026-10-05T13:30:00+00:00"})
    monkeypatch.setattr(auto_calibration, "evaluate_selection", lambda *_: {
        "evaluation": {}, "eligibility": {"eligible": False, "reasons": ["No positions"]}})
    instance.clock = lambda: stamp("2026-10-05")
    instance.step()
    updated = store.proposal(proposal["id"])
    assert updated["status"] == "evaluating"
    assert updated["artifact"]["evaluation_end"] == proposal["artifact"]["evaluation_end"]
    assert updated["artifact"]["frozen"] == proposal["artifact"]["frozen"]
    assert not updated["artifact"]["evaluation_activity"]["has_opportunities"]
    assert store.health["status"] == "waiting_for_data"
    instance.step()
    assert store.health["status"] == "waiting_for_data", "Next idle poll must not hide input starvation"
    assert not store.health["metrics"]["input_activity"]["has_opportunities"]
    assert len(store.rows) == 1


def test_old_campaign_activity_is_diagnosed_without_rewriting_frozen_artifact(setup):
    store, datasets = setup
    instance = worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03"))
    instance.step()
    row = next(iter(store.rows.values()))
    row["artifact"]["last_evaluated_session"] = "2026-10-05"
    original = copy.deepcopy(row)
    datasets.completed_sessions.return_value = ["2026-10-05"]
    datasets.export.return_value = {"initial_positions": [], "events": [
        {"type": "buy_cycle", "session": "2026-10-05", "triggers": []}]}
    instance.clock = lambda: stamp("2026-10-05")
    instance.step()
    assert store.proposal(row["id"]) == original
    assert store.health["status"] == "waiting_for_data"


@pytest.mark.parametrize("data", [{}, {"events": [], "initial_positions": None},
                                 {"events": [None], "initial_positions": []},
                                 {"events": [{"type": "buy_cycle"}], "initial_positions": []}])
def test_activity_never_invents_empty_evidence_from_malformed_data(data):
    with pytest.raises(ValueError):
        worker.input_activity(data)


def test_disabled_and_deferred_do_not_start_replacement_campaign(setup):
    store, datasets = setup
    store.config["value"]["enabled"] = False
    worker.Worker(store, datasets).step()
    datasets.load.assert_not_called()
    store.config["value"]["enabled"] = True
    store.create_proposal({"id": "pending", "status": "deferred"})
    worker.Worker(store, datasets).step()
    assert store.health["status"] == "deferred"
    datasets.load.assert_not_called()


def test_deferring_unstarted_rule_does_not_stop_numeric_research(setup):
    store, datasets = setup
    store.create_proposal({"id": "later-rule", "kind": "rule", "status": "deferred",
                          "_deferred_from": "investigation_requested"})
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    assert any(row["status"] == "evaluating" for row in store.rows.values())


def test_partial_evaluation_never_becomes_ready_or_resets_window(setup, monkeypatch):
    store, datasets = setup
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    row = next(iter(store.rows.values()))
    datasets.completed_sessions.return_value = ["2026-10-05"]
    datasets.export.return_value = {"window": "evaluation", "initial_positions": [],
                                    "events": [{"type": "buy_cycle", "session": "2026-10-05",
                                                "triggers": [{"ticker": "TEST"}]}]}
    monkeypatch.setattr(worker.calibrate_intraday, "validate_dataset",
                        lambda _: {"observed_start": "2026-10-05T13:30:00+00:00"})
    result = {"evaluation": {}, "eligibility": {"eligible": True, "reasons": []}}
    evaluate = Mock(return_value=result)
    monkeypatch.setattr(auto_calibration, "evaluate_selection", evaluate)
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-05")).step()
    assert store.rows[row["id"]]["status"] == "evaluating"
    assert not store.rows[row["id"]]["artifact"]["evaluation_complete"]
    datasets.completed_sessions.return_value = ["2026-10-05", "2026-10-06"]
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-06")).step()
    assert datasets.export.call_args.args[1:] == ("2026-10-05", "2026-10-06")
    assert evaluate.call_args.args[0] == row["artifact"]["frozen"]
    assert store.rows[row["id"]]["status"] == "evaluating"


def test_edited_risk_policy_cannot_qualify_observed_results(setup, monkeypatch):
    store, datasets = setup
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    row = next(iter(store.rows.values()))
    datasets.completed_sessions.return_value = row["artifact"]["evaluation_sessions"]
    monkeypatch.setattr(worker.calibrate_intraday, "validate_dataset",
                        lambda _: {"observed_start": "2026-10-05T13:30:00+00:00"})
    monkeypatch.setattr(auto_calibration, "evaluate_selection", lambda *_: {
        "evaluation": {}, "eligibility": {"eligible": True, "reasons": []}})
    store.config["value"]["risk_policy"] = {
        "min_completed_positions": 1, "min_distinct_sessions": 2,
        "min_improvement_usd": 100, "max_drawdown_increase_pp": 0,
        "max_worst_loss_increase_usd": 0, "min_positive_tickers": 2,
        "max_largest_contributor_fraction": 0.5,
    }
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-09")).step()
    row = store.rows[row["id"]]
    assert row["status"] == "no_change"
    assert "Risk policy changed" in row["artifact"]["evaluation"]["eligibility"]["reasons"][0]


def test_bad_evidence_blocks_entire_campaign_without_reset(setup, monkeypatch):
    store, datasets = setup
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    datasets.completed_sessions.return_value = ["2026-10-05"]
    datasets.export.side_effect = ValueError("Missing observation")
    with pytest.raises(ValueError, match="Missing observation"):
        worker.Worker(store, datasets, clock=lambda: stamp("2026-10-05")).step()
    assert next(iter(store.rows.values()))["status"] == "blocked"
    assert len(store.rows) == 1


def test_lease_and_notification_failure_do_not_undo_completed_research(setup, monkeypatch):
    store, datasets = setup
    store.owner = "other"
    assert worker.run_once(store, datasets, None, None) == "leased_elsewhere"
    datasets.load.assert_not_called()
    store.owner = None
    monkeypatch.setattr(worker, "deliver", Mock(side_effect=RuntimeError("delivery down")))
    with pytest.raises(RuntimeError, match="delivery down"):
        worker.run_once(store, datasets, None, None, clock=lambda: stamp("2026-10-03"))
    assert store.owner is None
    assert len(store.rows) == 1
    assert store.log[0]["notified_at"] is None


def test_approved_rule_request_is_linked_and_not_silently_deployed(setup, monkeypatch):
    store, datasets = setup
    request = store.create_proposal({
        "id": "rule-request", "kind": "rule", "status": "investigation_approved",
        "request": {"experiment": {"name": "no-veto", "disable_ai_veto": True}}})
    freeze = Mock(side_effect=lambda data, settings, **kwargs: frozen(settings))
    monkeypatch.setattr(auto_calibration, "freeze_selection", freeze)
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    assert freeze.call_args.kwargs["requested_experiments"] == [request["request"]["experiment"]]
    child = next(row for row in store.rows.values() if row.get("parent_id") == request["id"])
    assert child["status"] == "evaluating"
    assert store.rows[request["id"]]["request"]["campaign_id"] == child["id"]

def test_reviewed_hypothesis_is_seeded_once_and_preserves_operator_decisions(setup, monkeypatch):
    store, datasets = setup
    evidence = {"source": "review.md", "scope": "historical_hypothesis_not_holdout"}
    row = {
        "id": "review-lead", "kind": "parameter", "title": "Reviewed lead",
        "status": "investigation_approved", "artifact": {},
        "request": {"experiment": {"name": "reviewed", "decision_config": {"min_trigger_score": 70}},
                    "research_evidence": evidence},
    }
    monkeypatch.setattr(worker, "evidence_requests", lambda: [copy.deepcopy(row)])
    instance = worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03"))
    instance.step()
    child = next(p for p in store.rows.values() if p.get("parent_id") == row["id"])
    assert child["artifact"]["research_evidence"] == [evidence]
    assert store.rows[row["id"]]["request"]["research_evidence"] == evidence
    assert child["artifact"]["frozen"] == frozen(store.config["value"])
    store.rows[row["id"]].update(status="rejected")
    before = copy.deepcopy(store.rows[row["id"]])
    instance._seed_research_evidence()
    assert store.rows[row["id"]] == before
    assert len(store.rows) == 2


def test_reviewed_arm_hypothesis_has_provenance_but_no_deployment_permission():
    from research.calibration_hypotheses import evidence_requests
    row = evidence_requests()[0]
    assert row["request"]["experiment"]["exit_config"]["prove_it_p2_arm_gain_pct"] == 0.03
    evidence = row["request"]["research_evidence"]
    assert evidence["sale_rows"] == 68
    assert evidence["scope"] == "historical_hypothesis_not_holdout"
    assert row["status"] == "investigation_approved" and "approval" not in row
    row["request"]["research_evidence"]["sale_rows"] = 0
    assert evidence_requests()[0]["request"]["research_evidence"]["sale_rows"] == 68


def test_ready_recommendation_pauses_search_until_operator_review(setup):
    store, datasets = setup
    store.create_proposal({"id": "qualified", "status": "ready", "artifact": {}})
    worker.Worker(store, datasets).step()
    assert store.health["status"] == "awaiting_approval"
    datasets.load.assert_not_called()
    assert len(store.rows) == 1


def test_evidence_deadline_uses_next_exchange_open_including_holiday():
    assert worker.evidence_deadline("2026-10-09") == stamp("2026-10-12", "13:30")
    assert worker.evidence_deadline("2026-11-25") == stamp("2026-11-27", "14:30")


@pytest.mark.parametrize("days", [[], ["2026-10-05"], ["2026-10-05", "2026-10-09"]])
def test_missing_final_evidence_ends_inconclusive_without_extending_window(setup, days):
    store, datasets = setup
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    row = next(iter(store.rows.values()))
    original = copy.deepcopy(row["artifact"])
    datasets.completed_sessions.return_value = days
    datasets.export.reset_mock()
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-12", "13:30")).step()
    result = store.proposal(row["id"])
    assert result["status"] == "blocked"
    assert result["artifact"]["completion"]["outcome"] == "inconclusive"
    assert result["artifact"]["evaluation_end"] == original["evaluation_end"]
    assert result["artifact"]["frozen"] == original["frozen"]
    assert result["artifact"]["last_evaluated_session"] == original["last_evaluated_session"]
    datasets.export.assert_not_called()


def test_missing_source_after_deadline_is_terminal_not_endless_waiting(setup):
    store, datasets = setup
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    datasets.load.side_effect = worker.WaitingForData("Checkpoint still unpublished")
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-12", "13:30")).step()
    result = next(iter(store.rows.values()))
    assert result["status"] == "blocked"
    assert "Checkpoint" in result["artifact"]["completion"]["reason"]


@pytest.mark.parametrize("eligible,reasons,outcome", [
    (True, [], "qualified"),
    (False, ["Candidate after-cost net profit $-50.00 must be greater than $0"], "no_change"),
    (False, ["Candidate completed positions 2 below required 10"], "inconclusive"),
])
def test_final_campaign_records_a_concrete_outcome(setup, monkeypatch, eligible, reasons, outcome):
    store, datasets = setup
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    row = next(iter(store.rows.values()))
    datasets.completed_sessions.return_value = row["artifact"]["evaluation_sessions"]
    monkeypatch.setattr(worker.calibrate_intraday, "validate_dataset",
                        lambda _: {"observed_start": "2026-10-05T13:30:00+00:00"})
    monkeypatch.setattr(auto_calibration, "evaluate_selection", lambda *_: {
        "evaluation": {}, "eligibility": {"eligible": eligible, "reasons": reasons}})
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-09")).step()
    result = store.proposal(row["id"])
    assert result["artifact"]["evaluation_complete"]
    assert result["artifact"]["completion"]["outcome"] == outcome
    assert result["status"] == ("ready" if eligible else "no_change")


def test_unapproved_rule_does_not_enter_parameter_sweep(setup, monkeypatch):
    store, datasets = setup
    store.create_proposal({"id": "new-rule", "kind": "rule", "status": "investigation_requested",
                          "request": {"experiment": {"name": "no-veto", "disable_ai_veto": True}}})
    freeze = Mock(side_effect=lambda data, settings, **kwargs: frozen(settings))
    monkeypatch.setattr(auto_calibration, "freeze_selection", freeze)
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    assert freeze.call_args.kwargs["requested_experiments"] == []


def test_source_sessions_exclude_partial_initial_day():
    source = {"run": {"initial_state": {"timestamp": "2026-10-01T15:00:00+00:00"}},
              "records": [{"frame": {"events": [
                  {"type": "end_mark", "session": "2026-10-01"},
                  {"type": "end_mark", "session": "2026-10-02"}]}}]}
    assert worker.ShadowDatasets.completed_sessions(source, stamp("2026-10-03")) == ["2026-10-02"]


def test_real_frozen_campaign_uses_unseen_shadow_window(records):
    training, holdout = training_and_holdout(records)
    source = {"run": {"id": "fixture-shadow"}}

    class Datasets:
        days = ["2026-09-28"]

        def load(self, run_id=None):
            assert run_id in (None, "fixture-shadow")
            return source

        def completed_sessions(self, source, now):
            return self.days

        def export(self, source, start, end):
            assert start == end
            return training if start == "2026-09-28" else holdout

    store, datasets = MemoryStore(), Datasets()
    store.config["value"].update(training_sessions=1, evaluation_sessions=1)
    store.create_proposal({
        "id": "approved-request", "kind": "rule", "status": "investigation_approved",
        "request": {"experiment": {"name": "no_veto", "disable_ai_veto": True}}})
    worker.Worker(store, datasets, clock=lambda: stamp("2026-09-28")).step()
    campaign = next(row for row in store.rows.values() if row.get("parent_id") == "approved-request")
    assert campaign["artifact"]["frozen"]["selection"]["selected_name"] == "no_veto"
    assert campaign["artifact"]["evaluation_sessions"] == ["2026-09-29"]
    datasets.days = ["2026-09-28", "2026-09-29"]
    worker.Worker(store, datasets, clock=lambda: stamp("2026-09-29")).step()
    result = store.proposal(campaign["id"])
    assert result["status"] == "no_change"
    assert result["artifact"]["evaluation_complete"]
    assert not result["artifact"]["evaluation"]["eligibility"]["eligible"]
    assert result["artifact"]["evaluation"]["evaluation"]["selected_name"] == "no_veto"


def test_revoked_investigation_does_not_create_child_campaign(setup, monkeypatch):
    store, datasets = setup
    store.create_proposal({
        "id": "request", "kind": "rule", "status": "investigation_approved",
        "request": {"experiment": {"name": "no_veto", "disable_ai_veto": True}}})

    def racing_selection(data, settings, **kwargs):
        store.rows["request"].update(status="rejected", revision=1)
        return frozen(settings)

    monkeypatch.setattr(auto_calibration, "freeze_selection", racing_selection)
    with pytest.raises(RuntimeError, match="Concurrent"):
        worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    assert list(store.rows) == ["request"]


def test_weekly_event_uses_real_store_contract():
    client = MagicMock()
    client.rpc.return_value.execute.return_value.data = {"id": "acknowledged"}
    store = worker.CalibrationStore(client)
    worker.Worker(store, None)._weekly_status("No usable sessions.", stamp("2026-10-03"))
    payload = client.rpc.call_args.args[1]["p_payload"]
    assert payload["event"] == "weekly_update"
    assert payload["proposal_id"] is None


def test_superseded_campaign_source_is_terminal_not_waiting(setup):
    store, datasets = setup
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    client = MagicMock()
    query = client.table.return_value.select.return_value
    query.eq.return_value = query
    query.order.return_value = query
    query.limit.return_value = query
    query.execute.return_value.data = [{"status": "superseded"}]
    actual = worker.ShadowDatasets(client)
    with pytest.raises(ValueError, match="superseded"):
        worker.Worker(store, actual, clock=lambda: stamp("2026-10-05")).step()
    assert next(iter(store.rows.values()))["status"] == "blocked"


def test_restart_recovers_notification_after_committed_selection(setup, monkeypatch):
    store, datasets = setup
    saved_add = store.add_event
    monkeypatch.setattr(store, "add_event", Mock(side_effect=RuntimeError("connection lost")))
    with pytest.raises(RuntimeError, match="connection lost"):
        worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    assert len(store.rows) == 1
    monkeypatch.setattr(store, "add_event", saved_add)
    worker.Worker(store, datasets, clock=lambda: stamp("2026-10-03")).step()
    assert len(store.rows) == 1
    assert store.log[0]["event"] == "selection_frozen"


def test_one_notification_failure_does_not_starve_later_notices(monkeypatch):
    store = MemoryStore()
    store.add_event(None, "first", data={"notification": True})
    store.add_event(None, "second", data={"notification": True})
    delivery = Mock(side_effect=[worker.ReportingError("recipient unavailable"), None])
    monkeypatch.setattr(worker, "deliver", delivery)
    with pytest.raises(worker.ReportingError, match="1 calibration notifications"):
        worker.notify(store, None, None, stamp("2026-10-03"))
    assert store.log[0]["notified_at"] is None
    assert store.log[1]["notified_at"] == "delivered"
