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
            CREATE TABLE ibkr_fills(exec_id text PRIMARY KEY);
        """)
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
