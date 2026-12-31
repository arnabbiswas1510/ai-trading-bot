"""The agent container must contain every module execution_agent.py imports.

WHY THIS EXISTS
---------------
Dockerfile.agent copies source files INDIVIDUALLY rather than `COPY . .`, so a
new module is not deployed unless someone remembers to extend that line. There is
no error at build time -- the gap only appears when the container starts and the
import fails, i.e. in production, on the live trading agent.

Worse, an import guarded by `try/except ImportError` does not fail at all: it
silently degrades. That is exactly what happened to flex_query_sync.py, which was
absent from the image for its entire life. Its import is wrapped in a no-op stub
commented "not available in test environments" -- but it was equally unavailable
in PRODUCTION, so Tier 3 of the sell-price reconstruction ladder (authoritative
IBKR TradeConfirm fills) always returned None and reconciliation fell through to
an FMP estimate. That is the likely origin of the NBIX mis-price repaired on
2026-09-15 (see decisions/2026-09-15_nbix-reconstructed-sell-price.md).

This test walks the real import closure, so it fails the moment a module is added
without extending the COPY line -- including modules imported only indirectly.

See decisions/2026-09-18_execution-agent-split.md.
"""
import ast
import json
import os
from pathlib import Path
import re
import shutil
import site
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _local_modules():
    return {f[:-3] for f in os.listdir(ROOT) if f.endswith(".py")}


def _import_closure(entry: str) -> set:
    """Every project-local module reachable from `entry` by static import."""
    local, seen = _local_modules(), set()

    def walk(mod):
        path = os.path.join(ROOT, mod + ".py")
        if mod in seen or not os.path.exists(path):
            return
        seen.add(mod)
        for node in ast.walk(ast.parse(open(path).read())):
            if isinstance(node, ast.Import):
                for a in node.names:
                    head = a.name.split(".")[0]
                    if head in local:
                        walk(head)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                head = node.module.split(".")[0]
                if head in local:
                    walk(head)

    walk(entry)
    return seen


def _copied_modules() -> set:
    df = open(os.path.join(ROOT, "Dockerfile.agent")).read()
    copied = set()
    # Line continuations make COPY multi-line; flatten first.
    flat = re.sub(r"\\\s*\n", " ", df)
    for m in re.finditer(r"^COPY\s+(.+?)\s+\./\s*$", flat, re.M):
        copied |= set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\.py", m.group(1)))
    return copied


class TestAgentImageCompleteness:

    def test_every_imported_module_is_copied_into_the_image(self):
        missing = sorted(_import_closure("execution_agent") - _copied_modules())
        assert not missing, (
            "Dockerfile.agent does not COPY these modules that execution_agent.py "
            f"imports: {missing}. The container will crash on startup -- or, if the "
            "import is wrapped in try/except ImportError, will silently run with a "
            "no-op stub in production. Add them to the COPY line."
        )

    def test_flex_query_sync_is_deployed(self):
        """Regression: its absence silently disabled Tier 3 sell-price recovery.

        Named explicitly because the failure mode is invisible -- the module is
        optional at import time, so nothing breaks loudly when it is missing.
        """
        assert "flex_query_sync" in _copied_modules()

    def test_gateway_controller_import_closure_is_packaged(self):
        assert "gateway_supervisor" in _copied_modules()
        assert "gateway_control" in _copied_modules()
        assert not _import_closure("gateway_supervisor") - _copied_modules()
        image = Path(ROOT, "Dockerfile.agent").read_text()
        assert 'LABEL io.ai-trading-bot.gateway-control="1"' in image
        assert 'RUN python -c "import gateway_control, gateway_supervisor"' in image

    def test_gateway_controller_and_host_helpers_need_no_packages_or_network(self, tmp_path):
        for module in ("gateway_control", "gateway_supervisor", "manual_orders", "trading_control"):
            shutil.copyfile(Path(ROOT, module + ".py"), tmp_path / (module + ".py"))
        script = """
import os
from pathlib import Path
import sys
def offline(event, args):
    if event == 'socket.connect':
        raise AssertionError('Controller import/helper must not contact any service')
sys.addaudithook(offline)
sys.path.insert(0, sys.argv[1])
os.environ['TRADING_CONTROL_PATH'] = str(Path(sys.argv[1]) / 'control.sqlite3')
import gateway_control, gateway_supervisor
sys.argv = ['gateway_control.py', 'desired']
gateway_control.main()
"""
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-c", script, str(tmp_path)],
            cwd=tmp_path, text=True, capture_output=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "connected"

    def test_closure_finds_the_extracted_modules(self):
        """Guards the guard: if the closure walker silently returned very little,
        the assertions above would pass while checking nothing."""
        closure = _import_closure("execution_agent")
        for m in ("exit_rules", "indicators", "market_calendar", "config",
                  "manual_orders", "manual_order_worker", "position_management"):
            assert m in closure, f"{m} missing from computed import closure"

    def test_manual_order_image_bootstraps_existing_control_store(self, tmp_path):
        for module in _copied_modules():
            shutil.copyfile(Path(ROOT, module + ".py"), tmp_path / (module + ".py"))
        script = """
import asyncio
import json
import os
from pathlib import Path
import sqlite3
import sys

def no_network(event, args):
    if event == 'socket.connect':
        raise AssertionError('Image smoke test must not contact external services')
sys.addaudithook(no_network)
sys.path.insert(0, sys.argv[1])
# Share installed dependencies, but never the checkout's source search path.
sys.path.extend(json.loads(sys.argv[2]))
asyncio.set_event_loop(asyncio.new_event_loop())
import manual_orders, manual_order_worker, position_management
from market_calendar import session_bounds
assert session_bounds('2026-12-11') is not None
assert session_bounds('2026-12-25') is None

path = Path(sys.argv[1]) / 'legacy-control.sqlite3'
os.environ['TRADING_CONTROL_PATH'] = str(path)
with sqlite3.connect(path) as conn:
    conn.executescript('''
        CREATE TABLE entry_control (id INTEGER PRIMARY KEY,
            live_entries_enabled INTEGER NOT NULL, revision INTEGER NOT NULL);
        INSERT INTO entry_control VALUES (1, 0, 9);
        CREATE TABLE agent_status (id INTEGER PRIMARY KEY, last_seen TEXT NOT NULL,
            observed_revision INTEGER NOT NULL, broker_connected INTEGER NOT NULL);
        INSERT INTO agent_status VALUES (1, '2026-12-11T16:00:00+00:00', 9, 0);
    ''')
manual_orders.initialize()
manual_orders.initialize()
with sqlite3.connect(path) as conn:
    assert conn.execute('SELECT * FROM entry_control').fetchall() == [(1, 0, 9)]
    assert conn.execute('SELECT * FROM agent_status').fetchall() == [
        (1, '2026-12-11T16:00:00+00:00', 9, 0)]
    assert conn.execute('SELECT * FROM manual_orders').fetchall() == []
    assert conn.execute('SELECT * FROM manual_ownership').fetchall() == []
    assert conn.execute('SELECT * FROM management_mode').fetchall() == [(1, 'CALIBRATING', 0)]
status = manual_orders.status()
assert status['mode']['mode'] == 'CALIBRATING'
assert status['automated_entries_enabled'] is False
assert status['ready'] is False
"""
        result = subprocess.run(
            [sys.executable, "-I", "-c", script, str(tmp_path),
             json.dumps(site.getsitepackages() + [site.getusersitepackages()])],
            cwd=tmp_path, capture_output=True, text=True, timeout=60,
            env={key: value for key, value in os.environ.items()
                 if key in ("PATH", "HOME", "SYSTEMROOT")},
        )
        assert result.returncode == 0, result.stderr

    def test_build_checks_manual_modules_and_calendar_dependency(self):
        dockerfile = Path(ROOT, "Dockerfile.agent").read_text()
        calendar_pin = next(line for line in Path(ROOT, "requirements-shadow.txt").read_text().splitlines()
                            if line.startswith("exchange-calendars=="))
        assert calendar_pin in dockerfile
        assert 'RUN python -c "import manual_orders, manual_order_worker, position_management;' in dockerfile
        assert "assert session_bounds('2026-12-11') is not None" in dockerfile
