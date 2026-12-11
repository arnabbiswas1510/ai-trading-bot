from zoneinfo import ZoneInfo
"""
conftest.py — Shared pytest fixtures and test helpers for the trading bot test suite.

All fixtures here are available to every test file without import.
Key design decisions:
  - ib.portfolio() is always used (never ib.positions()) — Bug 5 compliance
  - PortfolioItem mock uses .averageCost (not .avgCost) — PortfolioItem API
  - Supabase mock uses side_effect per table name for clean isolation
  - ibkr_fills table is mocked in make_supabase_mock() — fill persistence tests
"""

import datetime
import sys
import os
import contextlib
from itertools import count
import pytest
import pandas as pd
from unittest.mock import MagicMock, patch, call

# Make the project root importable from tests/
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# ...and this directory, so test modules can `from conftest import patch_everywhere`.
# pytest loads conftest.py by path, which does not put it on sys.path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def isolated_entry_control(monkeypatch, tmp_path):
    """Legacy strategy tests explicitly permit entries in an isolated local store.

    No test may inherit operator permission or touch the deployment control file.
    Permission-specific tests can switch this store off or remove it.
    """
    import trading_control
    path = tmp_path / "trading-control.sqlite3"
    monkeypatch.setenv("TRADING_CONTROL_PATH", str(path))
    assert "error" not in trading_control.set_entries_enabled(True)
    import manual_orders
    manual_orders.ownership_verified(True)
    manual_orders.service_status("Offline test fixture: ownership verified", [], ready=True)
    return path


# ── Cross-module constant/function patching ───────────────────────────────────

@contextlib.contextmanager
def patch_everywhere(name: str, value):
    """Patch `name` on EVERY loaded project module that binds it.

    Python imports constants BY VALUE: `from exit_rules import PROVE_IT_ENABLED`
    gives the importing module its own binding. So patching a single module only
    reaches the readers that happen to live in that module -- which makes the
    test silently dependent on which FILE a function currently sits in.

    That dependency bit during the 2026-09-18 split of execution_agent.py. Six
    tests patched `execution_agent.<CONST>`; two broke instantly because their
    reader moved to exit_rules.py, and the other four kept passing only because
    their reader happened to stay behind. Re-pointing those four at exit_rules
    would have broken them the opposite way. There is no single correct module to
    patch -- so patch them all.

    Use this for any constant or function read across module boundaries. It stays
    correct when code moves, which a module-specific patch cannot.
    """
    targets = []
    for mod in list(sys.modules.values()):
        f = getattr(mod, "__file__", None)
        if not f or not f.startswith(_PROJECT_ROOT) or f"{os.sep}tests{os.sep}" in f:
            continue
        if name in getattr(mod, "__dict__", {}):
            targets.append((mod, mod.__dict__[name]))
    if not targets:
        raise AssertionError(
            f"patch_everywhere({name!r}) matched no module -- the name was "
            f"renamed or deleted, so this test is asserting nothing."
        )
    try:
        for mod, _ in targets:
            setattr(mod, name, value)
        yield targets
    finally:
        for mod, original in targets:
            setattr(mod, name, original)


# ── PortfolioItem mock ────────────────────────────────────────────────────────

def make_portfolio_item(symbol: str, position: int = 100,
                        avg_cost: float = 100.0, sec_type: str = "STK",
                        market_price: float | None = None,
                        market_value: float | None = None,
                        unrealized_pnl: float | None = None) -> MagicMock:
    """
    Mimics an ib_insync PortfolioItem.
    IMPORTANT: uses .averageCost (PortfolioItem) NOT .avgCost (Position).
    This distinction is Bug #5 — never revert.

    marketPrice/marketValue/unrealizedPNL are set explicitly rather than left to
    MagicMock's auto-attributes, which coerce to 1.0 under float() and would make
    the IBKR valuation sync appear to work while asserting nothing meaningful.
    """
    item = MagicMock()
    item.account = "U12941651"
    item.contract.symbol = symbol
    item.contract.secType = sec_type
    item.contract.conId = int.from_bytes(symbol.encode(), "big")
    item.position = position
    item.averageCost = avg_cost
    item.marketPrice = avg_cost if market_price is None else market_price
    item.marketValue = (
        item.marketPrice * position if market_value is None else market_value
    )
    item.unrealizedPNL = (
        item.marketValue - (avg_cost * position)
        if unrealized_pnl is None else unrealized_pnl
    )
    return item


def make_ib_mock(symbols: list | None = None, avg_cost: float = 100.0) -> MagicMock:
    """
    Creates a mock IB instance whose portfolio() always returns the given symbols.
    Includes stubs for placeOrder, qualifyContracts, sleep, accountValues, openTrades.

    Portfolio items are given marketPrice=0.0 (no live IBKR mark) so that
    get_position_price() falls through to its FMP fallback — the branch monitor
    tests drive by patching execution_agent.get_live_price. Tests that need a
    live IBKR mark build their own items (see make_portfolio_item(market_price=...)).
    """
    ib = MagicMock()
    items = [
        make_portfolio_item(s, avg_cost=avg_cost, market_price=0.0)
        for s in (symbols or [])
    ]
    ib.portfolio.return_value = items
    ib.positions.return_value = items          # ibkr_target_positions() reads this
    ib.reqPositions.side_effect = lambda: ib.positions()
    ib.isConnected.return_value = True
    ib.RequestTimeout = 0
    ib.managedAccounts.return_value = ["U12941651"]
    # reqPnLSingle default models "no live mark" (NaN), so items with
    # market_price=0.0 fall through build_ibkr_price_map() to the FMP fallback
    # exactly as they did before the multi-account reqPnLSingle path existed.
    _nan_pnl = MagicMock()
    _nan_pnl.value = float("nan")
    _nan_pnl.unrealizedPnL = float("nan")
    ib.reqPnLSingle.return_value = _nan_pnl
    ib.cancelPnLSingle.return_value = None
    ib.accountValues.return_value = []
    ib.sleep.return_value = None
    def qualify(*contracts):
        for contract in contracts:
            contract.conId = int.from_bytes(contract.symbol.encode(), "big")
        return list(contracts)
    ib.qualifyContracts.side_effect = qualify
    ib.placeOrder.return_value = MagicMock()
    ib.reqExecutions.return_value = []
    ib.openTrades.return_value = []   # No open SELL orders by default
    ib.reqAllOpenOrders.side_effect = lambda: [
        t for t in ib.openTrades()
        if t.orderStatus.status not in ("Filled", "Cancelled", "ApiCancelled")
    ]
    ib.client.clientId = 1
    ib.client.getReqId.side_effect = count(100)
    ib.cancelOrder.return_value = None
    return ib


@pytest.fixture(autouse=True)
def _reset_ibkr_price_map_cache():
    """Clear the module-level IBKR price-map TTL cache before every test.

    build_ibkr_price_map() memoizes its result for a few seconds so a single
    monitoring cycle makes one broker round-trip. That cache is global, so
    without this reset one test's marks would leak into the next.
    """
    import execution_agent
    execution_agent._IBKR_PRICE_MAP_CACHE.update({"ts": 0.0, "map": {}})
    yield
    execution_agent._IBKR_PRICE_MAP_CACHE.update({"ts": 0.0, "map": {}})


@pytest.fixture(autouse=True)
def _reset_unfilled_slot_latch():
    """Clear buying's in-process unfilled-slot latch before every test.

    maybe_report_unfilled_slots latches the ET date in a module global so a
    denied DB write cannot cause a re-send within a running process. That global
    is shared across tests, so without this reset one test's latched date leaks
    into the next and suppresses a summary a later test expects to fire.
    """
    import buying
    buying._slot_report_latched_date = None
    yield
    buying._slot_report_latched_date = None


# ── Supabase position / trigger factories ─────────────────────────────────────

def make_position(ticker: str,
                  buy_price: float = 100.0,
                  days_ago: int = 5,
                  buy_source: str = "daily_triggers",
                  shares: int = 100,
                  stop_loss: float | None = None,
                  hwm_date: str | None = None,
                  # Legacy compat (ignored by new code, but harmless for old tests)
                  high_water_mark: float | None = None,
                  is_power_hold: bool = False,
                  power_hold_expiry: str | None = None,
                  profit_target: float | None = None,
                  # Plateau rotation fields
                  entry_rs_score: int | None = None,
                  entry_final_score: int | None = None,
                  hwm_rs_score: int | None = None,
                  days_since_hwm: int | None = None,
                  live_rs_score: int | None = None,
                  top_trigger_score: int | None = None,
                  rotation_recommendation: str | None = None,
                  buy_date: str | None = None,
                  stop_loss_pct: float | None = None,
                  highest_unrealized_pct: float | None = None) -> dict:
    """Factory for a portfolio_positions Supabase row.

    hwm_rs_score: RS score on the day the position last made a new HWM.
                  Rule 1 (RS Decay) compares live_rs_score vs this value.
                  Distinct from entry_rs_score (RS at buy day).
    """
    if buy_date is None:
        buy_date = (
            datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=days_ago)
        ).isoformat()
    # Default hwm_date to today if not provided
    if hwm_date is None:
        from zoneinfo import ZoneInfo
        hwm_date = datetime.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    return {
        "ticker": ticker,
        "shares": shares,
        "buy_price": buy_price,
        "buy_date": buy_date,
        "buy_source": buy_source,
        "buy_reason": f"Test: {ticker}",
        "stop_loss_pct": stop_loss_pct if stop_loss_pct is not None else 0.07,
        "highest_unrealized_pct": highest_unrealized_pct if highest_unrealized_pct is not None else 0.0,
        "hwm_date": hwm_date,
        "entry_rs_score":          entry_rs_score,
        "entry_final_score":       entry_final_score,
        "days_since_hwm":          days_since_hwm,
        "live_rs_score":           live_rs_score,
        "top_trigger_score":       top_trigger_score,
        "rotation_recommendation": rotation_recommendation,
    }


def make_trigger(ticker: str,
                 close_price: float = 100.0,
                 volume_surge: float = 1.5,
                 pivot_distance_pct: float = -0.5,
                 days_ago: int = 0,
                 final_score: int | None = 75,
                 rs_score: int | None = None) -> dict:
    """
    Factory for a daily_triggers Supabase row.

    final_score defaults to 75 (a normally AI-vetted trigger that clears both
    MIN_TRIGGER_SCORE and MIN_PRE_BREAKOUT_SCORE). Pass final_score=None to
    simulate a trigger that ai_evaluator.py failed to rate — the buy gate must
    fail closed and skip those.
    """
    triggered_at = (
        datetime.datetime.now(ZoneInfo('America/New_York')).date() - datetime.timedelta(days=days_ago)
    ).isoformat()
    return {
        "ticker": ticker,
        "triggered_at": triggered_at,
        "close_price": close_price,
        "volume_surge": volume_surge,
        "pivot_distance_pct": pivot_distance_pct,
        "final_score": final_score,
        "rs_score": rs_score,
    }


def make_ibkr_fill(ticker: str, price: float, shares: float,
                   side: str = "SLD", fill_date: str = "2026-07-17",
                   exec_id: str | None = None,
                   fill_time: str | None = None,
                   commission: float = 0.0) -> dict:
    """Factory for an ibkr_fills Supabase row.

    fill_time: full ISO timestamp override. Needed by tests that exercise the
               lot-window logic, where fills minutes apart must be told apart.
    """
    return {
        "exec_id":    exec_id or f"test-{ticker}-{side}-{shares}",
        "ticker":     ticker,
        "side":       side,
        "shares":     shares,
        "price":      price,
        "commission": commission,
        "fill_time":  fill_time or f"{fill_date}T13:30:00",
        "order_id":   1234,
        "account_id": "U12941651",
    }


# ── Supabase mock ─────────────────────────────────────────────────────────────

class _RowQuery:
    """A tiny in-memory Supabase query builder for tests.

    Honours eq/gt/gte/lt/lte + order + limit + execute so filters are applied
    for real instead of being waved through by MagicMock's default truthy
    return. Shared by the trade_history and ibkr_fills table mocks.
    """

    def __init__(self, rows):
        self._rows = list(rows)
        self._limit = None

    def select(self, *a, **k):
        return self

    def _cmp(self, col, val, op):
        def keep(f):
            left = f.get(col)
            if left is None:
                return False
            return op(str(left), str(val))
        q = _RowQuery([f for f in self._rows if keep(f)])
        q._limit = self._limit
        return q

    def eq(self, col, val):
        q = _RowQuery([f for f in self._rows if f.get(col) == val])
        q._limit = self._limit
        return q

    def in_(self, col, values):
        return _RowQuery([f for f in self._rows if f.get(col) in values])

    def gt(self, col, val):
        return self._cmp(col, val, lambda a, b: a > b)

    def gte(self, col, val):
        return self._cmp(col, val, lambda a, b: a >= b)

    def lt(self, col, val):
        return self._cmp(col, val, lambda a, b: a < b)

    def lte(self, col, val):
        return self._cmp(col, val, lambda a, b: a <= b)

    def order(self, col, desc=False):
        q = _RowQuery(
            sorted(self._rows, key=lambda f: str(f.get(col, "")), reverse=bool(desc))
        )
        q._limit = self._limit
        return q

    def limit(self, n):
        q = _RowQuery(self._rows)
        q._limit = n
        return q

    def execute(self):
        rows = self._rows[: self._limit] if self._limit else self._rows
        res = MagicMock()
        res.data = rows
        return res


def make_supabase_mock(
    daily_triggers: list | None = None,
    portfolio: list | None = None,
    trade_history_recent: list | None = None,
    cash_balance: float | None = None,
    ibkr_fills: list | None = None,
    trigger_decisions: list | None = None,
    slot_report_sent: bool = False,
    slot_report_write_denied: bool = False,
) -> MagicMock:
    """
    Returns a MagicMock Supabase client where each table's queries return
    realistic data without leaking across tables.

    IMPORTANT: table mocks are CACHED — every call to client.table("X") returns
    the SAME mock object, allowing post-hoc assertions on .insert, .update, etc.

    ibkr_fills: list of fill dicts (use make_ibkr_fill()). Defaults to [].
                Supports .select().eq("ticker",x).eq("side","SLD").order().execute()
                chain used by Case 1 three-tier sell-price lookup.
    """
    daily_triggers       = daily_triggers or []
    portfolio            = portfolio or []
    trade_history_recent = trade_history_recent or []
    ibkr_fills_data      = ibkr_fills or []
    trigger_decisions_data = trigger_decisions or []

    stock_positions = portfolio

    # Cache: same table name → same mock object. Required for post-call assertions.
    _cache: dict[str, MagicMock] = {}

    def _table(name: str) -> MagicMock:
        if name in _cache:
            return _cache[name]

        t = MagicMock()

        if name == "daily_triggers":
            t.select.return_value.gte.return_value.execute.return_value.data = daily_triggers
            t.select.return_value.eq.return_value.execute.return_value.data = daily_triggers
            t.insert.return_value.execute.return_value = MagicMock()
            t.delete.return_value.lt.return_value.execute.return_value = MagicMock()

            t.insert.return_value.execute.return_value = MagicMock()
            t.delete.return_value.lt.return_value.execute.return_value = MagicMock()

        elif name == "portfolio_positions":
            # Default select (no filter): full portfolio
            t.select.return_value.execute.return_value.data = portfolio

            # .neq("buy_source", "etf_parking") → stock positions only
            t.select.return_value.neq.return_value.execute.return_value.data = stock_positions

            # .eq() dispatch: filter by buy_source correctly
            def _eq_side_effect(column, value):
                m = MagicMock()
                if column == "buy_source" and value == "etf_parking":
                    m.execute.return_value.data = etf_positions
                elif column == "buy_source":
                    m.execute.return_value.data = [
                        p for p in portfolio if p.get("buy_source") == value
                    ]
                else:
                    m.execute.return_value.data = portfolio
                m.gte.return_value.execute.return_value.data = portfolio
                m.lt.return_value.execute.return_value.data = portfolio
                return m

            t.select.return_value.eq.side_effect = _eq_side_effect

            t.insert.return_value.execute.return_value = MagicMock()
            t.update.return_value.eq.return_value.execute.return_value = MagicMock()
            t.delete.return_value.eq.return_value.execute.return_value = MagicMock()
            t.delete.return_value.lt.return_value.execute.return_value = MagicMock()

        elif name == "trade_history":
            # Reason-aware cooling-off (cooling_off.compute_cooled_map) queries
            # trade_history with .select(...).gte("sell_date", cutoff)
            #   .order("sell_date", desc=True).execute() — NO .eq(ticker). The
            # builder below honours gte/order/limit/eq so the window and the
            # most-recent-per-ticker logic are exercised for real, not waved
            # through by a truthy MagicMock.
            t.select.return_value = _RowQuery(trade_history_recent)
            t.insert.return_value.execute.return_value = MagicMock()

        elif name == "account_balances":
            bal_data = [{"value": str(cash_balance)}] if cash_balance else []
            m_select = MagicMock()
            m_eq = MagicMock()
            m_order = MagicMock()
            m_limit = MagicMock()
            m_limit.execute.return_value.data = bal_data
            m_order.limit.return_value = m_limit
            m_eq.order.return_value = m_order
            m_eq.execute.return_value.data = bal_data
            m_select.eq.return_value = m_eq
            t.select.return_value = m_select
            t.upsert.return_value.execute.return_value = MagicMock()

        elif name == "manual_position_ownership":
            t.select.return_value.execute.return_value.data = []

        elif name == "manual_order_schema":
            t.select.return_value.eq.return_value.execute.return_value.data = [{"version": 2}]

        elif name == "cash_flows":
            t.insert.return_value.execute.return_value = MagicMock()

        elif name == "ibkr_fills":
            # A real (tiny) query builder rather than nested MagicMocks: the
            # agent now filters fills with eq/gt/gte/lt/lte + order + limit in
            # several different orders, and MagicMock's default truthy return
            # would silently satisfy filters it never actually applied.
            t.select.return_value = _RowQuery(ibkr_fills_data)
            t.upsert.return_value.execute.return_value = MagicMock()
            t.update.return_value.eq.return_value.execute.return_value = MagicMock()

        elif name == "trigger_decisions":
            # Read by buying._summarize_today_skips (.select(...).eq(decision_date)).
            t.select.return_value.eq.return_value.execute.return_value.data = trigger_decisions_data
            t.upsert.return_value.execute.return_value = MagicMock()

        elif name == "daily_notifications":
            # Once-per-day dedup ledger for maybe_report_unfilled_slots.
            # .select(...).eq(report_type).eq(report_date).limit(1).execute()
            _sent = [{"report_date": "x"}] if slot_report_sent else []
            (t.select.return_value.eq.return_value.eq.return_value
             .limit.return_value.execute.return_value.data) = _sent
            if slot_report_write_denied:
                # Reproduce the live RLS failure (42501): the SELECT latch probe
                # returns empty, but the UPSERT that records the send is refused.
                t.upsert.return_value.execute.side_effect = Exception(
                    'new row violates row-level security policy for table '
                    '"daily_notifications"')
            else:
                t.upsert.return_value.execute.return_value = MagicMock()

        _cache[name] = t
        return t

    client = MagicMock()
    client.table.side_effect = _table
    return client


# ── OHLCV data factory for screener tests ─────────────────────────────────────

def make_ohlcv_data(n_days: int = 120,
                    base_price: float = 100.0,
                    base_volume: int = 1_000_000,
                    current_close: float | None = None,
                    current_volume: int | None = None,
                    rolling_high: float | None = None) -> list[dict]:
    """
    Generates synthetic OHLCV data (as a list of dicts, like FMP returns).
    Prices are stable around base_price, rolling high defaults to base_price * 1.01.
    Override last-day close/volume to trigger or suppress a breakout signal.
    """
    dates = pd.date_range(end=pd.Timestamp.today(), periods=n_days, freq="B")
    high_price = rolling_high if rolling_high is not None else base_price * 1.01

    closes  = [base_price] * n_days
    highs   = [high_price] * n_days
    volumes = [base_volume] * n_days

    if current_close is not None:
        closes[-1] = current_close
    if current_volume is not None:
        volumes[-1] = current_volume

    records = []
    for i, d in enumerate(dates):
        records.append({
            "date":   d.strftime("%Y-%m-%d"),
            "open":   closes[i] * 0.99,
            "high":   highs[i],
            "low":    closes[i] * 0.97,
            "close":  closes[i],
            "volume": volumes[i],
        })
    return records


# ── pytest fixtures ───────────────────────────────────────────────────────────

@pytest.fixture
def mock_ib():
    """Default IB mock with no open positions."""
    return make_ib_mock(symbols=[])


@pytest.fixture
def mock_supabase_empty():
    """Supabase mock with no data in any table."""
    return make_supabase_mock()


# ── CRITICAL: Silence real Telegram for all tests ─────────────────────────────
# execution_agent.notifier is a module-level TelegramNotifier singleton that
# initialises with live credentials when the module is imported on a server.
# Without this fixture, any test that exercises a successful buy/sell path
# will fire REAL Telegram messages to the user's phone.
#
# This fixture is autouse=True (applies to every test) and session-scoped
# (mocked once for the entire pytest run — efficient and always safe).
@pytest.fixture(autouse=True, scope="session")
def _silence_notifier():
    """Auto-mock execution_agent.notifier for every test in the suite."""
    with patch("execution_agent.notifier"):
        yield
