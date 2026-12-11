"""Opt-in SQL tests in an isolated, network-disabled local PostgreSQL container.

MANUAL_TRADING_SQL_TESTS=1 uses an ALREADY PRESENT postgres:17 image, never pulls,
never connects to an operator database, and removes its own container afterward.
"""
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest


pytestmark = pytest.mark.skipif(
    os.environ.get("MANUAL_TRADING_SQL_TESTS") != "1",
    reason="Opt-in disposable local PostgreSQL test (no network) not requested.",
)
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def sql():
    name = f"manual130-sql-test-{uuid4().hex[:12]}"

    def run(statement, *, fail=False):
        result = subprocess.run(
            ["docker", "exec", "-i", name, "psql", "-h", "127.0.0.1", "-X", "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-At"],
            input=statement, text=True, capture_output=True, timeout=30,
        )
        if fail:
            assert result.returncode, result.stdout
        else:
            assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    subprocess.run(["docker", "run", "--pull=never", "--network=none", "--rm", "-d", "--name", name,
                    "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:17"],
                   check=True, capture_output=True, timeout=30)
    try:
        for _ in range(60):
            probe = subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
                                   capture_output=True, timeout=5)
            if probe.returncode == 0:
                break
            time.sleep(0.25)
        else:
            pytest.fail("Disposable local PostgreSQL did not become ready.")
        run("""
            CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role;
            CREATE TABLE portfolio_positions (
                ticker text PRIMARY KEY, shares numeric NOT NULL, buy_price numeric NOT NULL,
                buy_date timestamptz NOT NULL, buy_reason text, buy_source text,
                hwm_price numeric,hwm_date date,highest_unrealized_pct numeric,
                closed_above_entry boolean,scaled_out boolean,scaled_out_at timestamptz,buy_commission numeric
            );
            CREATE TABLE trade_history (
                id bigserial PRIMARY KEY,ticker text,shares numeric,buy_price numeric,buy_date timestamptz,
                buy_reason text,sell_price numeric,sell_date timestamptz,sell_reason text,
                profit_loss numeric,percent_return numeric,buy_commission numeric,sell_commission numeric,
                net_profit_loss numeric GENERATED ALWAYS AS
                  (profit_loss-coalesce(buy_commission,0)-coalesce(sell_commission,0)) STORED
            );
        """)
        run((ROOT / "migrations/20260801_add_ibkr_fills.sql").read_text())
        first = (ROOT / "migrations/20261211_manual_position_ownership.sql").read_text()
        second = (ROOT / "migrations/20261211_standalone_manual_trading.sql").read_text()
        run(first)
        run(second)
        run(second)
        yield run
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=30, check=True)


def literal(value):
    return "'" + json.dumps(value).replace("'", "''") + "'::jsonb"


def audit(sql, request, ticker, action, policy, plan, entry="MANUAL"):
    sql(f"""INSERT INTO manual_order_audit(request_id,ticker,account_id,action,order_origin,
            entry_origin,management_policy,plan)
            VALUES('{request}','{ticker}','TEST','{action}','MANUAL','{entry}','{policy}',{literal(plan)});""")


def payload(request, filled, price, commission=2):
    return {"request_id": request, "state": "cancelled", "filled": filled, "average_price": price,
            "first_fill": "2026-12-11T15:00:00Z", "last_fill": "2026-12-11T15:01:00Z",
            "commission": commission, "executions": [{"exec_id": request, "shares": filled, "price": price, "commission": commission}]}


def test_migration_reruns_and_permissions_are_private(sql):
    assert sql("SELECT version FROM manual_order_schema") == "2"
    assert sql("SELECT has_function_privilege('anon','apply_manual_order(jsonb)','EXECUTE')") == "f"
    assert sql("SELECT has_function_privilege('service_role','apply_manual_order(jsonb)','EXECUTE')") == "t"
    assert sql("SELECT has_table_privilege('anon','manual_order_audit','SELECT')") == "f"


def test_purchase_and_partial_sale_keep_policy_origin_fees_and_exactly_once_accounting(sql):
    audit(sql, "buy", "XYZ", "BUY", "BOT", {"shares": 10})
    p = payload("buy", 10, 90, commission=10)
    assert sql(f"SELECT apply_manual_order({literal(p)})") == "t"
    assert sql(f"SELECT apply_manual_order({literal(p)})") == "t"
    assert sql("SELECT shares,buy_price,buy_commission,entry_origin,management_policy FROM portfolio_positions WHERE ticker='XYZ'") == "10|90|10|MANUAL|BOT"
    plan = {"shares": 4, "initial_shares": 10, "position": {"buy_date": p["first_fill"], "buy_price": 90}}
    audit(sql, "sell", "XYZ", "SELL", "BOT", plan)
    sale = payload("sell", 4, 100, commission=2)
    assert sql(f"SELECT apply_manual_order({literal(sale)})") == "t"
    assert sql(f"SELECT apply_manual_order({literal(sale)})") == "t"
    assert sql("SELECT shares,buy_commission FROM portfolio_positions WHERE ticker='XYZ'") == "6|6.0000000000000000"
    assert sql("SELECT count(*) FROM trade_history WHERE manual_order_id='sell'") == "1"
    assert sql("SELECT profit_loss,buy_commission,sell_commission,net_profit_loss,entry_origin,exit_origin "
               "FROM trade_history WHERE manual_order_id='sell'") == "40.00|4.0000000000000000|2|34.0000000000000000|MANUAL|MANUAL"


def test_unknown_external_acquisition_creates_audit_not_invented_profit(sql):
    audit(sql, "external", "EXT", "SELL", "MANUAL", {"shares": 2, "initial_shares": 2, "position": None},
          entry="UNKNOWN")
    assert sql(f"SELECT apply_manual_order({literal(payload('external',2,100))})") == "t"
    assert sql("SELECT count(*) FROM trade_history WHERE ticker='EXT'") == "0"
    assert sql("SELECT filled,applied FROM manual_order_audit WHERE request_id='external'") == "2|t"


def test_ledger_conflict_rolls_back_audit_and_sale(sql):
    audit(sql, "bad", "XYZ", "SELL", "BOT", {"shares": 2, "initial_shares": 999,
          "position": {"buy_date": "2026-12-11T15:00:00Z", "buy_price": 90}})
    sql(f"SELECT apply_manual_order({literal(payload('bad',2,100))})", fail=True)
    assert sql("SELECT applied FROM manual_order_audit WHERE request_id='bad'") == "f"
    assert sql("SELECT count(*) FROM trade_history WHERE manual_order_id='bad'") == "0"


def test_legacy_policy_can_initialize_but_never_change_afterward(sql):
    sql("INSERT INTO manual_position_ownership(ticker,account_id,con_id,request_id) VALUES('FIX','TEST',10,'fixed')")
    sql("UPDATE manual_position_ownership SET management_policy='MANUAL' WHERE ticker='FIX'")
    sql("UPDATE manual_position_ownership SET management_policy='BOT' WHERE ticker='FIX'", fail=True)
    assert sql("SELECT management_policy FROM manual_position_ownership WHERE ticker='FIX'") == "MANUAL"


def test_late_fees_follow_execution_ids_and_split_entry_cost_over_sale_and_remainder(sql):
    audit(sql, "latebuy", "LATE", "BUY", "MANUAL", {"shares": 10})
    p = payload("latebuy", 10, 90, commission=None)
    sql(f"SELECT apply_manual_order({literal(p)})")
    audit(sql, "latesell", "LATE", "SELL", "MANUAL", {"shares": 4, "initial_shares": 10,
          "position": {"buy_date": p["first_fill"], "buy_price": 90}})
    sql(f"SELECT apply_manual_order({literal(payload('latesell',4,100,commission=None))})")
    assert sql("SELECT sync_manual_commission('latebuy',10)") == "1"
    assert sql("SELECT sync_manual_commission('latesell',2)") == "1"
    assert sql("SELECT sync_manual_commission('unrelated',999)") == "0"
    assert sql("SELECT buy_commission FROM portfolio_positions WHERE ticker='LATE'") == "6.0000000000000000"
    assert sql("SELECT buy_commission,sell_commission,net_profit_loss FROM trade_history "
               "WHERE manual_order_id='latesell'") == "4.0000000000000000|2|34.0000000000000000"


def stored_fill(sql, request, ticker, action, *, exec_id=None, shares=2, price=100, fee=None,
                account="TEST", reference=None, fill_time="2026-12-11T15:01:00Z"):
    sql(f"""INSERT INTO ibkr_fills(exec_id,ticker,account_id,side,shares,price,fill_time,commission,order_ref)
        VALUES('{exec_id or request}','{ticker}','{account}','{"BOT" if action=="BUY" else "SLD"}',
            {shares},{price},'{fill_time}',{fee if fee is not None else 0},'manual:{reference or request}')
        ON CONFLICT(exec_id) DO UPDATE SET commission=excluded.commission;""")


@pytest.mark.parametrize("action", ["BUY", "SELL"])
@pytest.mark.parametrize("callback_before_audit", [False, True])
def test_prebooking_fee_callback_survives_stale_terminal_payload(sql, action, callback_before_audit):
    ticker = f"RACE_{action}_{callback_before_audit}"
    request = ticker.lower()
    if action == "SELL":
        sql(f"INSERT INTO portfolio_positions(ticker,shares,buy_price,buy_date,entry_origin) "
            f"VALUES('{ticker}',10,90,'2026-12-11T15:00:00Z','AUTOMATED')")
    plan = {"shares": 2, "initial_shares": 10,
            "position": {"buy_date": "2026-12-11T15:00:00Z", "buy_price": 90}}
    if not callback_before_audit:
        audit(sql, request, ticker, action, "BOT", plan, entry="AUTOMATED")
    stored_fill(sql, request, ticker, action, fee=2)
    assert sql(f"SELECT sync_manual_commission('{request}',2)") == "0"
    if callback_before_audit:
        audit(sql, request, ticker, action, "BOT", plan, entry="AUTOMATED")
    p = payload(request, 2, 100, commission=None)
    assert sql(f"SELECT apply_manual_order({literal(p)})") == "t"
    assert sql(f"SELECT commission,executions->0->>'commission' FROM manual_order_audit "
               f"WHERE request_id='{request}'") == "2|2"
    target, column, predicate = (("portfolio_positions", "buy_commission", f"ticker='{ticker}'")
                                 if action == "BUY" else
                                 ("trade_history", "sell_commission", f"manual_order_id='{request}'"))
    assert sql(f"SELECT {column} FROM {target} WHERE {predicate}") == "2"
    assert sql(f"SELECT sync_manual_commission('{request}',3)") == "1"
    assert sql(f"SELECT apply_manual_order({literal(p)})") == "t"
    assert float(sql(f"SELECT {column} FROM {target} WHERE {predicate}")) == 3


@pytest.mark.parametrize("mismatch", ["account", "ticker", "reference", "side", "shares", "price"])
def test_fee_lookup_requires_exact_execution_identity(sql, mismatch):
    request = f"identity-{mismatch}"
    ticker = f"IDENTITY_{mismatch}"
    audit(sql, request, ticker, "BUY", "BOT", {"shares": 2})
    stored_fill(sql, request, ticker if mismatch != "ticker" else "OTHER",
                "SELL" if mismatch == "side" else "BUY", fee=99,
                shares=1 if mismatch == "shares" else 2, price=101 if mismatch == "price" else 100,
                account="OTHER" if mismatch == "account" else "TEST",
                reference="OTHER" if mismatch == "reference" else request)
    sql(f"SELECT apply_manual_order({literal(payload(request,2,100,commission=None))})")
    assert sql(f"SELECT buy_commission IS NULL FROM portfolio_positions WHERE ticker='{ticker}'") == "t"


def test_partial_fees_stay_unknown_until_every_execution_has_a_fee(sql):
    request, ticker = "partial-fees", "PARTIAL_FEES"
    audit(sql, request, ticker, "BUY", "BOT", {"shares": 4})
    p = payload(request, 4, 100, commission=None)
    p["executions"] = [{"exec_id": f"{request}-{i}", "shares": 2, "price": 100, "commission": None}
                       for i in range(2)]
    stored_fill(sql, request, ticker, "BUY", exec_id=f"{request}-0", fee=1)
    stored_fill(sql, request, ticker, "BUY", exec_id=f"{request}-1")
    sql(f"SELECT apply_manual_order({literal(p)})")
    assert sql(f"SELECT commission IS NULL FROM manual_order_audit WHERE request_id='{request}'") == "t"
    assert sql(f"SELECT buy_commission IS NULL FROM portfolio_positions WHERE ticker='{ticker}'") == "t"
    assert sql(f"SELECT sync_manual_commission('{request}-1',2)") == "1"
    assert sql(f"SELECT buy_commission FROM portfolio_positions WHERE ticker='{ticker}'") == "3.0000000000000000"


def test_manual_trim_records_all_execution_ids_and_preserves_same_timestamp_close(sql):
    from fills import sum_fill_commission
    from tests.conftest import _RowQuery
    from types import SimpleNamespace

    ticker, request = "TRIM_FEES", "trim-fees"
    sql(f"INSERT INTO portfolio_positions(ticker,shares,buy_price,buy_date,entry_origin) "
        f"VALUES('{ticker}',10,90,'2026-12-11T14:00:00Z','AUTOMATED')")
    plan = {"shares": 2, "initial_shares": 10,
            "position": {"buy_date": "2026-12-11T14:00:00Z", "buy_price": 90}}
    audit(sql, request, ticker, "SELL", "BOT", plan, entry="AUTOMATED")
    sale = payload(request, 2, 100, commission=2)
    sale["executions"] = [{"exec_id": f"trim-{i}", "shares": 1, "price": 100, "commission": 1}
                          for i in range(2)]
    for i in range(2):
        stored_fill(sql, request, ticker, "SELL", exec_id=f"trim-{i}", shares=1, fee=1,
                    fill_time=f"2026-12-11T15:0{i}:00Z")
    sql(f"SELECT apply_manual_order({literal(sale)})")
    assert sql(f"SELECT manual_sell_exec_ids FROM portfolio_positions WHERE ticker='{ticker}'") == "{trim-0,trim-1}"
    stored_fill(sql, "close", ticker, "SELL", shares=8, fee=3)
    stored_fill(sql, "other-account", ticker, "SELL", shares=8, fee=99, account="OTHER")
    stored_fill(sql, "other-time", ticker, "SELL", shares=8, fee=99, fill_time="2026-12-10T15:01:00Z")
    assert sql(f"SELECT scaled_out_at IS NULL FROM portfolio_positions WHERE ticker='{ticker}'") == "t"
    # Real migration output drives the preserved lot boundary and exact-ID fee helper.
    rows = json.loads(sql(f"""SELECT json_agg(f) FROM (
        SELECT * FROM ibkr_fills WHERE ticker='{ticker}' AND account_id='TEST' AND side='SLD'
        AND fill_time > (SELECT coalesce(scaled_out_at,buy_date) FROM portfolio_positions WHERE ticker='{ticker}')
        AND NOT exec_id=ANY((SELECT manual_sell_exec_ids FROM portfolio_positions WHERE ticker='{ticker}')::text[])
        ) f"""))
    assert [r["exec_id"] for r in rows] == ["close"]
    all_rows = json.loads(sql(f"SELECT json_agg(f) FROM ibkr_fills f WHERE ticker='{ticker}'"))
    client = SimpleNamespace(table=lambda _: _RowQuery(all_rows))
    fee = sum_fill_commission(client, ticker, "SLD", execution_ids=[r["exec_id"] for r in rows],
                              account_id="TEST")
    assert fee == 3
    assert float(sql(f"SELECT sell_commission FROM trade_history WHERE manual_order_id='{request}'")) + fee == 5
    assert sql(f"SELECT entry_origin,exit_origin FROM trade_history WHERE manual_order_id='{request}'") == "AUTOMATED|MANUAL"


@pytest.mark.parametrize("action", ["BUY", "SELL"])
def test_callback_fill_upsert_before_exec_details_and_audit_is_authoritative(sql, action):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from ib_insync import Execution, Fill, Stock, CommissionReport
    from fills import persist_fill, update_fill_commission

    class LocalFillClient:
        def table(self, name):
            assert name == "ibkr_fills"
            return self

        def upsert(self, values, on_conflict):
            assert on_conflict == "exec_id"
            columns = ",".join(values)
            updates = ",".join(f"{key}=excluded.{key}" for key in values if key != "exec_id")
            self.statement = (f"INSERT INTO ibkr_fills({columns}) SELECT {columns} FROM "
                              f"jsonb_populate_record(NULL::ibkr_fills,{literal(values)}) "
                              f"ON CONFLICT(exec_id) DO UPDATE SET {updates}")
            return self

        def update(self, values):
            self.statement = f"UPDATE ibkr_fills SET commission={values['commission']}"
            return self

        def eq(self, column, value):
            assert column == "exec_id"
            self.statement += f" WHERE exec_id='{value}'"
            return self

        def rpc(self, name, args):
            assert name == "sync_manual_commission"
            self.statement = f"SELECT sync_manual_commission('{args['p_exec_id']}',{args['p_commission']})"
            return self

        def execute(self):
            return SimpleNamespace(data=sql(self.statement))

    request, ticker = f"earlycallback-{action}", f"EARLY_{action}"
    client = LocalFillClient()
    stamp = datetime(2026, 12, 11, 15, 1, tzinfo=timezone.utc)
    fill = Fill(Stock(ticker, "SMART", "USD"), Execution(
        execId=request, acctNumber="TEST", orderId=10, orderRef=f"manual:{request}",
        side="BOT" if action == "BUY" else "SLD", shares=2, price=100, time=stamp),
        CommissionReport(execId=request, commission=2, currency="USD"), stamp)
    # This is the real commission callback's ordering, including recovery when
    # the execDetails persistence has not yet created a row.
    assert persist_fill(client, fill)
    assert update_fill_commission(client, request, 2)
    assert persist_fill(client, fill._replace(commissionReport=CommissionReport()))
    assert sql(f"SELECT commission,order_ref FROM ibkr_fills WHERE exec_id='{request}'") == f"2.0|manual:{request}"
    if action == "SELL":
        sql(f"INSERT INTO portfolio_positions(ticker,shares,buy_price,buy_date) "
            f"VALUES('{ticker}',2,90,'2026-12-11T15:00:00Z')")
    audit(sql, request, ticker, action, "BOT", {"shares": 2, "initial_shares": 2,
          "position": {"buy_date": "2026-12-11T15:00:00Z", "buy_price": 90}})
    sql(f"SELECT apply_manual_order({literal(payload(request,2,100,commission=None))})")
    assert float(sql(f"SELECT commission FROM manual_order_audit WHERE request_id='{request}'")) == 2


def test_migration_rerun_preserves_existing_accounting_and_execution_evidence(sql):
    def snapshot():
        return [sql(f"SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text),'[]') FROM {table} t")
                for table in ("portfolio_positions", "trade_history", "manual_order_audit", "ibkr_fills")]
    before = snapshot()
    assert "OK:" in sql((ROOT / "migrations/20261211_standalone_manual_trading.sql").read_text())
    assert snapshot() == before
