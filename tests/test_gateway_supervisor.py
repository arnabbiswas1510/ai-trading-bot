"""Offline lifecycle tests. No Docker daemon, network, brokerage or credentials."""
from dataclasses import replace
from datetime import datetime, timezone
import threading
import time
from uuid import uuid4

import pytest

import gateway_control as control
import gateway_supervisor as supervisor
import manual_orders as orders


AGENT_INSTANCE = "11111111-1111-4111-8111-111111111111"
NEW_AGENT_INSTANCE = "22222222-2222-4222-8222-222222222222"


@pytest.fixture(autouse=True)
def isolated_entry_control(monkeypatch, tmp_path):
    path = tmp_path / "control.sqlite3"
    monkeypatch.setenv("TRADING_CONTROL_PATH", str(path))
    orders.initialize()
    # A test must explicitly supply a fake HTTP transport to exercise the adapter.
    monkeypatch.setattr(supervisor, "_UnixHTTP",
                        lambda *args: pytest.fail("Real Docker access forbidden in offline tests"))
    return path


class Clock:
    now = 0

    def __call__(self):
        return self.now


class FakeDocker:
    def __init__(self, *, running=False, policy="no"):
        self.containers = {
            name: supervisor.Container(name, str(index) * 64, running,
                                       "running" if running else "exited", policy,
                                       watchtower_excluded=True)
            for index, name in enumerate(supervisor.SERVICES, 1)
        }
        self.actions = []
        self.fail = None

    def inspect(self, name):
        if name not in self.containers:
            raise supervisor.DockerError("Required container is missing; operator deployment required.")
        return self.containers[name]

    def change(self, item, action):
        assert getattr(orders._lock_state, "depth", 0) > 0
        assert not control.read()["maintenance"]
        self.actions.append((action, item.name))
        if self.fail == (action, item.name):
            raise supervisor.DockerError("Docker lifecycle request failed (HTTP 500); check deployment.")
        item = replace(item, **({"restart_policy": "no"} if action == "disable_restart" else {
            "running": action == "start", "state": "running" if action == "start" else "exited"}))
        self.containers[item.name] = item
        return item

    def start(self, item):
        assert control.requested_connected()
        if item.name == "execution-agent":
            register_agent(str(uuid4()))
        return self.change(item, "start")

    def stop(self, item):
        return self.change(item, "stop")

    def disable_restart(self, item):
        return self.change(item, "disable_restart")


def register_agent(instance=AGENT_INSTANCE):
    with orders.operation(), control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET agent_instance=?,agent_quiesced_revision=-1,"
                     "agent_quiesced_instance=NULL,executor_started_at=?", (instance, time.time()))
        conn.execute("UPDATE manual_service SET ready=0")
        conn.execute("UPDATE agent_status SET broker_connected=0")


def intent(connected, revision=1, ack=-1, *, instance=AGENT_INSTANCE, quiesced_instance=None):
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET desired_connected=?,revision=?,requested_at=?,"
                     "observed_revision=?,phase=?,agent_quiesced_revision=?,agent_instance=?,"
                     "agent_quiesced_instance=?",
                     (int(connected), revision, time.time(), revision - 1,
                      "CONNECTING" if connected else "DISCONNECTING", ack, instance,
                      (quiesced_instance or instance) if ack >= 0 else None))


def ready(at=None):
    at = time.time() if at is None else at
    with control.connection(writable=True) as conn:
        conn.execute("INSERT OR REPLACE INTO agent_status VALUES (1,?,0,1)",
                     (datetime.fromtimestamp(at, timezone.utc).isoformat(),))
        conn.execute("INSERT OR REPLACE INTO manual_service"
                     "(id,updated,detail,protocol,ready) VALUES (1,?,'offline',2,1)", (at,))


def test_on_waits_for_fresh_agent_and_manual_worker():
    intent(True)
    ready(time.time() - 100)
    docker = FakeDocker()
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert docker.actions == [("start", name) for name in supervisor.SERVICES]
    row = control.read()
    assert row["phase"] == "CONNECTING"
    assert row["executor_started_at"] > row["requested_at"]
    assert "login approval" in row["detail"]
    ready(row["executor_started_at"] - 1)
    engine.tick()
    assert control.read()["phase"] == "CONNECTING"
    ready()
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE manual_service SET ready=0")
    engine.tick()
    assert control.read()["phase"] == "CONNECTING"
    ready()
    engine.tick()
    assert control.read()["phase"] == "CONNECTED"
    engine.tick()
    assert len(docker.actions) == 3


def test_unhealthy_or_starting_container_never_fabricates_readiness():
    intent(True)
    docker = FakeDocker(running=True)
    engine = supervisor.Supervisor(docker)
    ready()
    docker.containers["ib-gateway"] = replace(docker.containers["ib-gateway"], health="starting")
    engine.tick()
    assert control.read()["phase"] == "CONNECTING"
    docker.containers["ib-gateway"] = replace(docker.containers["ib-gateway"], health="unhealthy")
    engine.tick()
    assert control.read()["phase"] == "ERROR"
    assert not docker.actions


def test_login_timeout_is_explicit_and_can_recover_on_fresh_readiness():
    intent(True)
    clock = Clock()
    engine = supervisor.Supervisor(FakeDocker(running=True), monotonic=clock)
    engine.tick()
    clock.now = supervisor.LOGIN_SECONDS
    engine.tick()
    assert control.read()["phase"] == "ERROR"
    assert "timed out" in control.read()["detail"]
    ready()
    engine.tick()
    assert control.read()["phase"] == "CONNECTED"


def test_login_timeout_survives_controller_restart():
    intent(True)
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET requested_at=?", (time.time() - supervisor.LOGIN_SECONDS - 1,))
    supervisor.Supervisor(FakeDocker(running=True)).tick()
    assert control.read()["phase"] == "ERROR"


def test_bootstrap_long_running_executor_gets_a_fresh_full_readiness_window():
    clock = Clock()
    docker = FakeDocker(running=True)
    docker.containers["execution-agent"] = replace(docker.containers["execution-agent"],
                                                  started_at=time.time() - 86_400)
    engine = supervisor.Supervisor(docker, monotonic=clock)
    engine.tick()
    assert control.read()["requested_at"] == 0
    assert control.read()["phase"] == "CONNECTING"
    clock.now = supervisor.LOGIN_SECONDS - 1
    engine.tick()
    assert control.read()["phase"] == "CONNECTING"
    clock.now = supervisor.LOGIN_SECONDS
    engine.tick()
    assert control.read()["phase"] == "ERROR"
    assert "timed out" in control.read()["detail"]
    ready()
    engine.tick()
    assert control.read()["phase"] == "CONNECTED"
    assert not docker.actions


def test_newly_observed_executor_process_invalidates_previous_ready_heartbeat():
    intent(True)
    ready()
    docker = FakeDocker(running=True)
    docker.containers["execution-agent"] = replace(docker.containers["execution-agent"],
                                                  started_at=time.time())
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert control.read()["phase"] == "CONNECTING"
    assert control.read()["executor_started_at"] == docker.containers["execution-agent"].started_at
    ready()
    engine.tick()
    assert control.read()["phase"] == "CONNECTED"


def test_off_waits_without_holding_operation_lock_and_never_kills_unacknowledged_executor():
    intent(False)
    clock = Clock()
    docker = FakeDocker(running=True)
    engine = supervisor.Supervisor(docker, monotonic=clock)
    engine.tick()
    assert control.read()["phase"] == "DISCONNECTING"
    assert not getattr(orders._lock_state, "depth", 0)
    assert not docker.actions
    clock.now = supervisor.QUIESCE_SECONDS
    engine.tick()
    assert control.read()["phase"] == "ERROR"
    assert control.read()["desired_connected"] == 0
    assert not docker.actions
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET agent_quiesced_revision=revision,"
                     "agent_quiesced_instance=agent_instance")
    engine.tick()
    assert docker.actions == [("stop", name) for name in
                              ("execution-agent", "intraday-observer", "ib-gateway")]
    assert control.read()["phase"] == "DISCONNECTED"
    engine.tick()
    assert len(docker.actions) == 3


def test_off_stale_ack_is_not_accepted():
    intent(False, revision=3, ack=2)
    docker = FakeDocker(running=True)
    supervisor.Supervisor(docker).tick()
    assert not docker.actions
    assert control.read()["phase"] == "DISCONNECTING"


def test_restarting_executor_is_not_misreported_as_disconnected():
    intent(False)
    docker = FakeDocker()
    docker.containers["execution-agent"] = replace(docker.containers["execution-agent"], state="restarting")
    supervisor.Supervisor(docker).tick()
    assert control.read()["phase"] == "DISCONNECTING"
    assert not docker.actions


def test_partial_stop_retains_off_and_retries_only_remaining_containers():
    intent(False, ack=1)
    docker = FakeDocker(running=True)
    docker.fail = ("stop", "intraday-observer")
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert control.read()["phase"] == "ERROR"
    assert control.read()["desired_connected"] == 0
    assert docker.containers["ib-gateway"].running
    docker.fail = None
    engine.tick()
    assert control.read()["phase"] == "DISCONNECTED"
    assert docker.actions.count(("stop", "execution-agent")) == 1
    assert ("start", "ib-gateway") not in docker.actions


def test_off_stopped_executor_needs_no_ack():
    intent(False)
    docker = FakeDocker(running=True)
    docker.containers["execution-agent"] = replace(docker.containers["execution-agent"],
                                                  running=False, state="exited")
    supervisor.Supervisor(docker).tick()
    assert docker.actions == [("stop", "intraday-observer"), ("stop", "ib-gateway")]
    assert control.read()["phase"] == "DISCONNECTED"


def test_steady_disconnected_poll_never_publishes_transient_busy_phase(monkeypatch):
    intent(False)
    docker = FakeDocker()
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert control.read()["phase"] == "DISCONNECTED"
    phases, inspections = [], []
    report = control.report
    inspect = docker.inspect

    def recorded_report(revision, phase, *args, **kwargs):
        phases.append(phase)
        return report(revision, phase, *args, **kwargs)

    def recorded_inspect(name):
        inspections.append(name)
        return inspect(name)

    monkeypatch.setattr(control, "report", recorded_report)
    monkeypatch.setattr(docker, "inspect", recorded_inspect)
    engine.tick()
    assert phases == ["DISCONNECTED"]
    assert all(inspections.count(name) == 2 for name in supervisor.SERVICES)
    assert not docker.actions
    assert "not cancelled by this control; review IBKR order status" in control.read()["detail"]


def test_slow_read_only_inspection_does_not_hold_trade_operation_lock(monkeypatch):
    intent(True)
    ready()
    docker = FakeDocker(running=True)
    inspect = docker.inspect
    entered, release = threading.Event(), threading.Event()

    def blocking_inspect(name):
        assert not getattr(orders._lock_state, "depth", 0)
        if name == "ib-gateway":
            entered.set()
            assert release.wait(3)
        return inspect(name)

    monkeypatch.setattr(docker, "inspect", blocking_inspect)
    runner = threading.Thread(target=supervisor.Supervisor(docker).tick)
    runner.start()
    try:
        assert entered.wait(2)
        with orders.operation():
            assert not release.is_set()
    finally:
        release.set()
        runner.join(3)
    assert not runner.is_alive()
    assert control.read()["phase"] == "CONNECTED"


@pytest.mark.parametrize("change", ["revision", "maintenance"])
def test_observation_rechecks_intent_and_maintenance_after_unlocked_inspections(monkeypatch, change):
    intent(True)
    docker = FakeDocker()
    inspect = docker.inspect

    def changed_while_inspecting(name):
        result = inspect(name)
        if name == "intraday-observer":
            if change == "revision":
                intent(False, revision=2)
            else:
                control.maintenance(True)
        return result

    monkeypatch.setattr(docker, "inspect", changed_while_inspecting)
    supervisor.Supervisor(docker).tick()
    assert not docker.actions
    assert control.read()["observed_revision"] == (1 if change == "revision" else 0)
    assert control.read()["phase"] == ("DISCONNECTING" if change == "revision" else "CONNECTING")


def test_explicit_on_retry_restarts_previously_parked_executor():
    intent(True, revision=2, ack=1)
    docker = FakeDocker(running=True)
    ready()
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert docker.actions == [("stop", "execution-agent"), ("start", "execution-agent")]
    assert control.read()["agent_quiesced_revision"] == -1
    assert control.read()["phase"] == "CONNECTING"
    ready()
    engine.tick()
    assert control.read()["phase"] == "CONNECTED"


def test_external_executor_started_after_on_request_is_not_killed_for_old_park_ack():
    intent(True, revision=2, ack=1)
    ready()
    docker = FakeDocker(running=True)
    docker.containers["execution-agent"] = replace(docker.containers["execution-agent"],
                                                  started_at=time.time())
    register_agent(NEW_AGENT_INSTANCE)
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert not docker.actions
    assert control.read()["agent_quiesced_revision"] == -1
    assert control.read()["phase"] == "CONNECTING"
    ready()
    engine.tick()
    assert control.read()["phase"] == "CONNECTED"


def test_on_retry_newer_than_active_executor_start_does_not_reuse_old_process_ack():
    intent(True, revision=3, ack=1, instance=NEW_AGENT_INSTANCE, quiesced_instance=AGENT_INSTANCE)
    docker = FakeDocker(running=True)
    docker.containers["execution-agent"] = replace(docker.containers["execution-agent"],
                                                  started_at=time.time() - 10)
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert docker.containers["execution-agent"].started_at < control.read()["requested_at"]
    assert not docker.actions
    assert control.read()["phase"] == "CONNECTING"
    ready()
    engine.tick()
    assert control.read()["phase"] == "CONNECTED"


@pytest.mark.parametrize("instance", [None, "", NEW_AGENT_INSTANCE])
def test_off_matching_revision_without_matching_process_identity_never_stops_executor(instance):
    intent(False, ack=1, instance=instance, quiesced_instance=AGENT_INSTANCE)
    docker = FakeDocker(running=True)
    supervisor.Supervisor(docker).tick()
    assert not docker.actions
    assert control.read()["phase"] == "DISCONNECTING"


@pytest.mark.parametrize("connected", [True, False])
def test_stop_action_rechecks_process_identity_under_operation_lock(connected):
    intent(connected, ack=1)
    docker = FakeDocker(running=True)
    engine = supervisor.Supervisor(docker)
    row = engine._observe(control.read())
    register_agent(NEW_AGENT_INSTANCE)
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET agent_quiesced_revision=1,agent_quiesced_instance=?",
                     (AGENT_INSTANCE,))
    with pytest.raises(supervisor.StateChanged):
        engine._action(row, "execution-agent", "stop")
    assert not docker.actions


@pytest.mark.parametrize("connected", [True, False])
def test_heartbeat_does_not_refresh_accepted_container_observation(connected):
    intent(connected)
    if connected:
        ready()
    engine = supervisor.Supervisor(FakeDocker(running=connected))
    engine.tick()
    assert control.read()["phase"] == ("CONNECTED" if connected else "DISCONNECTED")
    old = time.time() - control.CONTROLLER_MAX_AGE - 1
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE gateway_control SET observed_at=?,controller_seen=?", (old, old))
    control.heartbeat()
    row = control.read()
    assert row["observed_at"] == old
    assert row["controller_seen"] > old
    assert control.status()["phase"] not in {"CONNECTED", "DISCONNECTED"}


@pytest.mark.parametrize("running", [True, False])
def test_bootstrap_adopts_actual_gateway_without_creating_login(running):
    docker = FakeDocker()
    docker.containers["ib-gateway"] = replace(docker.containers["ib-gateway"],
                                            running=running, state="running" if running else "exited")
    supervisor.Supervisor(docker).tick()
    assert bool(control.read()["desired_connected"]) is running
    assert ("start", "ib-gateway") not in docker.actions
    assert docker.actions == ([("start", "execution-agent"), ("start", "intraday-observer")]
                              if running else [])


def test_initial_missing_gateway_does_not_consume_bootstrap_or_auto_login_after_repair():
    docker = FakeDocker()
    gateway = docker.containers.pop("ib-gateway")
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert control.read()["phase"] == "ERROR"
    assert control.read()["observed_revision"] == -1
    docker.containers["ib-gateway"] = gateway
    engine.tick()
    assert control.read()["desired_connected"] == 0
    assert control.read()["phase"] == "DISCONNECTED"
    assert not docker.actions


def test_missing_client_after_bootstrap_preserves_adopted_off():
    docker = FakeDocker()
    observer = docker.containers.pop("intraday-observer")
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert control.read()["phase"] == "ERROR"
    assert control.read()["desired_connected"] == 0
    docker.containers["intraday-observer"] = observer
    engine.tick()
    assert not docker.actions
    assert control.read()["phase"] == "DISCONNECTED"


def test_restart_policy_is_disabled_before_any_lifecycle_action():
    intent(True)
    docker = FakeDocker(policy="always")
    supervisor.Supervisor(docker).tick()
    assert docker.actions[:3] == [("disable_restart", name) for name in supervisor.SERVICES]
    assert all(item.restart_policy == "no" for item in docker.containers.values())


def test_missing_watchtower_exclusion_warns_without_recreating_gateway(caplog):
    intent(True)
    ready()
    docker = FakeDocker(running=True)
    docker.containers["ib-gateway"] = replace(docker.containers["ib-gateway"], watchtower_excluded=False)
    engine = supervisor.Supervisor(docker)
    engine.tick()
    row = control.read()
    assert row["phase"] == "CONNECTED"
    assert "Watchtower exclusion label is missing on ib-gateway" in row["detail"]
    assert "operator-controlled recreation" in row["detail"]
    assert not docker.actions
    engine.tick()
    assert caplog.text.count("Watchtower exclusion label is missing") == 1


def test_maintenance_only_heartbeats_and_defers_bootstrap():
    control.maintenance(True)
    docker = FakeDocker(policy="always")
    engine = supervisor.Supervisor(docker)
    engine.tick()
    row = control.read()
    assert row["controller_seen"] is not None
    assert row["observed_revision"] == -1
    assert not docker.actions
    control.maintenance(False)
    engine.tick()
    assert control.read()["desired_connected"] == 0
    assert not any(action == "start" for action, _ in docker.actions)


@pytest.mark.parametrize("change", ["revision", "desired_connected", "maintenance"])
def test_actions_recheck_intent_under_shared_lock(change):
    intent(True)
    docker = FakeDocker()
    engine = supervisor.Supervisor(docker)
    row = engine._observe(control.read())
    with control.connection(writable=True) as conn:
        conn.execute(f"UPDATE gateway_control SET {change}=?", (2 if change == "revision" else
                                                               0 if change == "desired_connected" else 1,))
    with pytest.raises(supervisor.StateChanged):
        engine._action(row, "ib-gateway", "start")
    assert not docker.actions


def test_state_change_between_actions_prevents_remaining_starts(monkeypatch):
    intent(True)
    docker = FakeDocker()
    start = docker.start
    def raced(item):
        result = start(item)
        intent(False, revision=2)
        return result
    monkeypatch.setattr(docker, "start", raced)
    supervisor.Supervisor(docker).tick()
    assert docker.actions == [("start", "ib-gateway")]
    assert control.read()["revision"] == 2
    assert control.read()["phase"] == "DISCONNECTING"


def test_stop_does_not_change_orders_cash_mode_ownership_or_entry_permission():
    intent(False, ack=1)
    tables = ["entry_control", "management_mode", "manual_ownership", "manual_cash",
              "manual_orders", "ui_protection", "ownership_authority", "position_policy"]
    with control.connection(writable=True) as conn:
        conn.execute("UPDATE entry_control SET live_entries_enabled=1")
        conn.execute("INSERT INTO manual_cash VALUES(1,'{\"available_cents\":5000}')")
        conn.execute("INSERT INTO manual_ownership VALUES('TEST','OFFLINE',1,'request')")
        conn.execute("INSERT INTO ui_protection VALUES('stop','TEST','OFFLINE',1,2,3,'STP')")
        before = {table: [tuple(row) for row in conn.execute("SELECT * FROM " + table)] for table in tables}
    supervisor.Supervisor(FakeDocker(running=True)).tick()
    with control.connection() as conn:
        after = {table: [tuple(row) for row in conn.execute("SELECT * FROM " + table)] for table in tables}
    assert before == after


def test_unknown_errors_are_sanitized_and_loop_can_continue(monkeypatch, caplog):
    intent(True)
    docker = FakeDocker()
    original = docker.inspect
    monkeypatch.setattr(docker, "inspect", lambda _: (_ for _ in ()).throw(
        RuntimeError("secret environment and raw Docker body")))
    engine = supervisor.Supervisor(docker)
    engine.tick()
    assert control.read()["phase"] == "ERROR"
    assert "secret" not in control.read()["detail"] + caplog.text
    monkeypatch.setattr(docker, "inspect", original)
    engine.tick()
    assert control.read()["phase"] == "CONNECTING"


def test_singleton_rejects_another_controller_and_releases(isolated_entry_control):
    path = isolated_entry_control
    with supervisor.singleton(path):
        with pytest.raises(RuntimeError, match="Another gateway controller"):
            with supervisor.singleton(path):
                pytest.fail("second controller admitted")
    with supervisor.singleton(path):
        pass


def test_independent_heartbeat_continues_during_blocking_action(monkeypatch):
    intent(True)
    docker = FakeDocker()
    start = docker.start
    entered, release = threading.Event(), threading.Event()
    beats = []
    heartbeat = control.heartbeat
    def pulse():
        heartbeat()
        beats.append(time.monotonic())
    def blocking(item):
        if item.name == "ib-gateway":
            entered.set()
            assert release.wait(3)
        return start(item)
    monkeypatch.setattr(control, "heartbeat", pulse)
    monkeypatch.setattr(supervisor, "HEARTBEAT_SECONDS", 0.02)
    monkeypatch.setattr(docker, "start", blocking)
    runner = threading.Thread(target=supervisor.Supervisor(docker).run,
                              args=(threading.Event(),), kwargs={"once": True})
    runner.start()
    try:
        assert entered.wait(2)
        before = len(beats)
        deadline = time.monotonic() + 2
        while len(beats) < before + 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert len(beats) >= before + 2
    finally:
        release.set()
        runner.join(3)
    assert not runner.is_alive()


def inspect_document(name="ib-gateway", **changes):
    doc = {"Id": "a" * 64, "Name": "/" + name,
           "Config": {"Labels": {"com.docker.compose.service": name,
                                  "com.docker.compose.project": "ai-trading-bot",
                                  "com.centurylinklabs.watchtower.enable": "false"}},
           "State": {"Running": False, "Status": "exited", "StartedAt": "0001-01-01T00:00:00Z"},
           "HostConfig": {"RestartPolicy": {"Name": "always"}}}
    doc.update(changes)
    return doc


@pytest.mark.parametrize("field,value", [
    ("Name", "/unrelated"), ("Id", "not-an-immutable-id"),
    ("Config", {"Labels": {"com.docker.compose.service": "web",
                           "com.docker.compose.project": "ai-trading-bot"}}),
    ("Config", {"Labels": {"com.docker.compose.service": "ib-gateway",
                           "com.docker.compose.project": "foreign"}}),
    ("Config", {"Labels": None}), ("State", {"Running": "false", "Status": "running"}),
    ("State", {"Running": True, "Status": "running", "Health": {"Status": "unknown"}}),
])
def test_adapter_rejects_wrong_identity_labels_and_status(monkeypatch, field, value):
    adapter = supervisor.Docker()
    monkeypatch.setattr(adapter, "_request", lambda *args, **kwargs: inspect_document(**{field: value}))
    with pytest.raises(supervisor.DockerError):
        adapter.inspect("ib-gateway")


def test_adapter_rejects_arbitrary_names_before_http():
    with pytest.raises(supervisor.DockerError, match="allowlist"):
        supervisor.Docker().inspect("trading-bot")


@pytest.mark.parametrize("label,excluded", [(None, False), ("true", False), ("false", True)])
def test_adapter_extracts_watchtower_exclusion_without_exposing_other_labels(monkeypatch, label, excluded):
    adapter = supervisor.Docker()
    document = inspect_document()
    document["Config"]["Labels"]["com.centurylinklabs.watchtower.enable"] = label
    document["Config"]["Labels"]["private"] = "not-for-status"
    monkeypatch.setattr(adapter, "_request", lambda *args, **kwargs: document)
    result = adapter.inspect("ib-gateway")
    assert result.watchtower_excluded is excluded
    assert "not-for-status" not in repr(result.public())


@pytest.mark.parametrize("name", list(supervisor.SERVICES))
def test_adapter_uses_immutable_id_fixed_update_and_stop_deadline(monkeypatch, name):
    adapter = supervisor.Docker()
    document = inspect_document(name)
    requests = []
    def request(method, path, **kwargs):
        requests.append((method, path, kwargs))
        if path.endswith("/update"):
            document["HostConfig"]["RestartPolicy"]["Name"] = "no"
        elif path.endswith("/start"):
            document["State"].update(Running=True, Status="running")
        elif "/stop?" in path:
            document["State"].update(Running=False, Status="exited")
        return document
    monkeypatch.setattr(adapter, "_request", request)
    item = adapter.disable_restart(adapter.inspect(name))
    item = adapter.start(item)
    adapter.stop(item)
    writes = [r for r in requests if r[0] == "POST"]
    prefix = "/containers/" + "a" * 64
    assert [r[1] for r in writes] == [prefix + "/update", prefix + "/start",
                                     prefix + f"/stop?t={supervisor.STOP_SECONDS[name]}"]
    assert writes[0][2]["body"] == {"RestartPolicy": {"Name": "no", "MaximumRetryCount": 0}}
    assert writes[-1][2]["timeout"] == supervisor.STOP_SECONDS[name] + 10
    assert all(r[1] == f"/containers/{name}/json" for r in requests if r[0] == "GET")


@pytest.mark.parametrize("when", ["before", "after"])
def test_adapter_rejects_replacement_before_or_after_action(monkeypatch, when):
    adapter = supervisor.Docker()
    document = inspect_document()
    writes = []
    def request(method, path, **kwargs):
        if method == "POST":
            writes.append(path)
            document["Id"] = "b" * 64
        return document
    monkeypatch.setattr(adapter, "_request", request)
    item = adapter.inspect("ib-gateway")
    if when == "before":
        document["Id"] = "b" * 64
    with pytest.raises(supervisor.DockerError, match="replaced"):
        adapter.start(item)
    assert bool(writes) is (when == "after")


def test_adapter_rechecks_process_start_before_stop_even_when_container_id_is_unchanged(monkeypatch):
    adapter = supervisor.Docker()
    document = inspect_document()
    writes = []
    def request(method, path, **kwargs):
        if method == "POST":
            writes.append(path)
        return document
    monkeypatch.setattr(adapter, "_request", request)
    item = adapter.inspect("ib-gateway")
    document["State"]["StartedAt"] = datetime.now(timezone.utc).isoformat()
    with pytest.raises(supervisor.DockerError, match="process restarted"):
        adapter.stop(item)
    assert not writes


@pytest.mark.parametrize("status,body,expected_message", [
    (404, b'{"secret":"env"}', "missing"),
    (500, b'{"secret":"env"}', "HTTP 500"),
    (302, b"redirect-secret", "HTTP 302"),
    (200, b"invalid-secret", "invalid response"),
    (200, b"x" * 2_000_001, "limit"),
])
def test_http_errors_are_bounded_sanitized_and_closed(monkeypatch, status, body, expected_message):
    class Response:
        def read(self, limit):
            assert limit == 2_000_001
            return body[:limit]
    response = Response()
    response.status = status
    class Client:
        sock = None
        closed = False
        def request(self, *args, **kwargs):
            pass
        def getresponse(self):
            return response
        def close(self):
            self.closed = True
    client = Client()
    monkeypatch.setattr(supervisor, "_UnixHTTP", lambda *args: client)
    with pytest.raises(supervisor.DockerError, match=expected_message) as error:
        supervisor.Docker().inspect("ib-gateway")
    assert "secret" not in str(error.value)
    assert client.closed
