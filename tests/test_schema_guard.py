"""
tests/test_schema_guard.py

Tests for the startup schema assertion.

Context: on 2026-08-13 an audit found `portfolio_positions.closed_above_entry`,
`hwm_rs_score` and `highest_rs_score` missing from the live Supabase project.
Neither the Thesis Stop nor Rule 1 (RS Decay) failed — both silently degraded to
a fallback path, so two shipped risk controls were inert with no alert. These
tests lock in the behaviour that makes that impossible.

The central design property under test: a degraded schema must BLOCK NEW BUYS
while leaving monitoring and exits untouched. Aborting the daemon would stop
trailing-stop maintenance and exits, which is strictly more dangerous.
"""

from unittest.mock import MagicMock, patch

import schema_guard


class _FakeQuery:
    def __init__(self, table, missing_tables, missing_cols, unwritable=()):
        self._t = table
        self._mt = missing_tables
        self._mc = missing_cols
        self._uw = unwritable
        self._col = None
        self._writing = False

    def select(self, col):
        self._col = col
        return self

    def limit(self, _n):
        return self

    def insert(self, _row):
        # Models RLS: the table reads fine, but rejects the write.
        self._writing = True
        return self

    def delete(self):
        self._writing = False
        self._col = None
        return self

    def eq(self, _k, _v):
        return self

    def execute(self):
        if self._writing and self._t in self._uw:
            raise Exception(
                '{"code":"42501","message":"new row violates row-level '
                f'security policy for table \\"{self._t}\\""}}'
            )
        if self._t in self._mt:
            raise Exception(
                f'{{"code":"PGRST205","message":"Could not find the table '
                f'\'public.{self._t}\' in the schema cache"}}'
            )
        if self._col and self._col != "*" and (self._t, self._col) in self._mc:
            raise Exception(
                f'{{"code":"42703","message":"column {self._t}.{self._col} '
                f'does not exist"}}'
            )
        return MagicMock(data=[])


def _client(missing_tables=(), missing_cols=(), unwritable=()):
    c = MagicMock()
    c.table.side_effect = lambda t: _FakeQuery(
        t, set(missing_tables), set(missing_cols), set(unwritable))
    return c


# ── check_schema ──────────────────────────────────────────────────────────────

class TestSchemaHealthy:
    def test_all_present_is_ok_and_not_degraded(self):
        r = schema_guard.check_schema(_client())
        assert r.ok
        assert not r.degraded
        assert r.missing_critical == []
        assert r.missing_advisory == []
        assert r.missing_advisory_columns == []
        assert "passed" in r.summary()


class TestCriticalColumns:
    def test_missing_closed_above_entry_is_critical(self):
        r = schema_guard.check_schema(
            _client(missing_cols=[("portfolio_positions", "closed_above_entry")]))
        assert r.degraded
        assert not r.ok
        assert [c for _, c, _ in r.missing_critical] == ["closed_above_entry"]

    def test_missing_rs_decay_anchors_are_critical(self):
        r = schema_guard.check_schema(
            _client(missing_cols=[("portfolio_positions", "hwm_rs_score"),
                                  ("portfolio_positions", "highest_rs_score")]))
        assert r.degraded
        assert set(c for _, c, _ in r.missing_critical) == {"hwm_rs_score", "highest_rs_score"}

    def test_summary_names_column_and_repair_script(self):
        r = schema_guard.check_schema(
            _client(missing_cols=[("portfolio_positions", "closed_above_entry")]))
        s = r.summary()
        assert "closed_above_entry" in s
        assert schema_guard.REPAIR_SCRIPT in s
        assert "BUYS BLOCKED" in s

    def test_the_live_2026_08_13_drift_is_detected(self):
        """The exact drift found in production must be reported as degraded."""
        r = schema_guard.check_schema(_client(
            missing_tables=["trigger_history", "trigger_decisions", "watchlist_history"],
            missing_cols=[("portfolio_positions", "closed_above_entry"),
                          ("portfolio_positions", "highest_rs_score"),
                          ("portfolio_positions", "hwm_rs_score")]))
        assert r.degraded
        assert len(r.missing_critical) == 3
        assert len(r.missing_advisory) == 3


class TestAdvisoryColumns:
    """The 20260904_add_ibkr_position_values.sql migration going unrun silently turned
    Invested Portfolio Value into cost basis and Unrealized P&L into $0.00.
    Nothing detected it, because these columns feed reporting rather than a
    risk rule. They must warn without ever blocking trading."""

    IBKR_COLS = [
        ("portfolio_positions", "current_price"),
        ("portfolio_positions", "market_value"),
        ("portfolio_positions", "unrealized_pnl"),
        ("portfolio_positions", "ibkr_synced_at"),
    ]

    def test_missing_ibkr_value_columns_are_detected(self):
        r = schema_guard.check_schema(_client(missing_cols=self.IBKR_COLS))
        found = {(t, c) for t, c, _ in r.missing_advisory_columns}
        assert found == set(self.IBKR_COLS)

    def test_missing_ibkr_value_columns_never_block_trading(self):
        r = schema_guard.check_schema(_client(missing_cols=self.IBKR_COLS))
        assert r.ok
        assert not r.degraded
        assert r.missing_critical == []

    def test_summary_explains_the_cost_basis_symptom(self):
        r = schema_guard.check_schema(_client(missing_cols=self.IBKR_COLS))
        out = r.summary()
        assert "current_price" in out
        assert "20260904_add_ibkr_position_values.sql" in out
        # The operator-visible symptom must be named, not just the column.
        assert "COST BASIS" in out or "cost basis" in out
        assert "$0.00" in out

    def test_partial_migration_reports_only_what_is_missing(self):
        r = schema_guard.check_schema(
            _client(missing_cols=[("portfolio_positions", "ibkr_synced_at")]))
        assert [(t, c) for t, c, _ in r.missing_advisory_columns] == [
            ("portfolio_positions", "ibkr_synced_at")]


class TestAdvisoryTables:
    def test_missing_archive_tables_do_not_block_trading(self):
        r = schema_guard.check_schema(_client(
            missing_tables=["trigger_history", "trigger_decisions", "watchlist_history"]))
        assert r.ok, "analytics archives must never block trading"
        assert not r.degraded
        assert len(r.missing_advisory) == 3

    def test_advisory_listed_in_summary_as_non_blocking(self):
        r = schema_guard.check_schema(_client(missing_tables=["trigger_history"]))
        assert "not blocking" in r.summary()


class TestNoClient:
    def test_missing_client_does_not_report_false_drift(self):
        r = schema_guard.check_schema(None)
        assert not r.degraded
        assert r.errors


# ── assert_schema_ok / buy gate ───────────────────────────────────────────────

class TestBuyGate:
    def _agent(self):
        import execution_agent
        execution_agent._schema_alert_sent = False
        return execution_agent

    def test_healthy_schema_allows_buys(self):
        ea = self._agent()
        assert ea.assert_schema_ok(_client()) is True

    def test_degraded_schema_blocks_buys(self):
        ea = self._agent()
        assert ea.assert_schema_ok(
            _client(missing_cols=[("portfolio_positions", "closed_above_entry")])) is False

    def test_advisory_only_still_allows_buys(self):
        ea = self._agent()
        assert ea.assert_schema_ok(_client(missing_tables=["trigger_history"])) is True

    def test_alert_sent_once_not_every_cycle(self):
        ea = self._agent()
        bad = _client(missing_cols=[("portfolio_positions", "closed_above_entry")])
        with patch.object(ea.notifier, "notify_error") as notify:
            for _ in range(5):
                assert ea.assert_schema_ok(bad) is False
            assert notify.call_count == 1, "must not spam every 15-min cycle"

    def test_recovery_re_enables_buys_and_notifies(self):
        ea = self._agent()
        bad = _client(missing_cols=[("portfolio_positions", "closed_above_entry")])
        with patch.object(ea.notifier, "notify_error") as notify:
            assert ea.assert_schema_ok(bad) is False
            assert ea.assert_schema_ok(_client()) is True          # migration applied
            assert notify.call_count == 2
            assert "restored" in notify.call_args[0][0].lower()
            # and it must not keep announcing recovery
            assert ea.assert_schema_ok(_client()) is True
            assert notify.call_count == 2

    def test_probe_failure_does_not_stop_trading(self):
        """A monitoring concern must never become a trading outage."""
        ea = self._agent()
        broken = MagicMock()
        broken.table.side_effect = RuntimeError("network down")
        assert ea.assert_schema_ok(broken) is True

    def test_notifier_failure_is_swallowed(self):
        ea = self._agent()
        original = ea.notifier.notify_error
        with patch.object(ea.notifier, "notify_error", side_effect=RuntimeError("telegram down")) as notify:
            assert ea.assert_schema_ok(
                _client(missing_cols=[("portfolio_positions", "closed_above_entry")])) is False
            notify.assert_called_once()
        assert ea.notifier.notify_error is original
        assert ea.notifier.notify_error.side_effect is None


# ── Writability (the RLS failure a SELECT probe cannot see) ───────────────────

class TestWritabilityProbe:
    """agent_logs shipped 2026-09-18 with a policy scoped `TO service_role`
    while the agent authenticates with the publishable key. Every flush failed
    42501 for a day, and because a denied SELECT under RLS returns 200 with zero
    rows, the read-only guard reported the table healthy the whole time."""

    def test_unwritable_table_is_detected(self):
        r = schema_guard.check_schema(_client(unwritable=["agent_logs"]))
        assert [t for t, _why, _err in r.unwritable] == ["agent_logs"]

    def test_unwritable_never_blocks_trading(self):
        """Losing logs is a visibility problem, never a reason to stop trading."""
        r = schema_guard.check_schema(_client(unwritable=["agent_logs"]))
        assert r.ok
        assert not r.degraded
        assert r.missing_critical == []

    def test_unwritable_is_reported_in_the_summary(self):
        r = schema_guard.check_schema(_client(unwritable=["agent_logs"]))
        s = r.summary()
        assert "REJECT WRITES" in s
        assert "agent_logs" in s
        assert "42501" in s          # the operator needs the actual error
        assert "passed" not in s     # must not read as healthy

    def test_missing_table_is_not_double_reported_as_unwritable(self):
        """A table that does not exist is one fact, not two."""
        r = schema_guard.check_schema(_client(missing_tables=["agent_logs"]))
        assert r.unwritable == []
        assert "agent_logs" in [t for t, _why in r.missing_advisory]

    def test_writable_table_produces_no_finding(self):
        r = schema_guard.check_schema(_client())
        assert r.unwritable == []
        assert "passed" in r.summary()
