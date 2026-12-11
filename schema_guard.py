"""Startup schema assertion — fail LOUD when a risk rule's columns are missing.

WHY THIS EXISTS
---------------
On 2026-08-13 an audit found that migrations believed to be applied were not.
`portfolio_positions.closed_above_entry`, `hwm_rs_score` and `highest_rs_score`
were all absent from the live Supabase project. The consequence was not a crash
and not an alert — it was silence:

  * The Prove-It Stop reads `closed_above_entry` to confine Phase 1 to breakouts
    that never followed through. A missing column reads as None, so the code took
    its conservative fallback (any INTRADAY poke above entry counts as
    follow-through) and the rule was effectively disabled. NBIX and DELL were
    both exempted this way; neither ever closed above entry.
  * Rule 1 (RS Decay) compares `live_rs_score` against `hwm_rs_score`. With no
    anchor column the rule was skipped entirely and never fired once.

Both rules degraded into a fallback path rather than failing, so nothing in the
logs or Telegram indicated that two shipped risk controls were inert. That is
the failure mode this module exists to make impossible.

DESIGN: DEGRADE, DO NOT DIE
---------------------------
The obvious response — abort at boot — is wrong for a trading daemon. Exiting
would stop position monitoring, trailing-stop maintenance and exits entirely,
which is strictly more dangerous than running with one rule impaired.

Instead this mirrors the margin-loan block in run_market_open_buys(): when a
CRITICAL column is missing the agent keeps monitoring and exiting existing
positions, but refuses to open NEW ones. Taking on fresh risk while the risk
controls are degraded is the thing worth preventing.

ADVISORY objects (analytics archives) only warn; they never block trading.

Because the check is cheap it re-runs each buy cycle, so applying the migration
clears the degraded state automatically without a container restart.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Columns a live risk rule depends on. Missing => block new buys.
CRITICAL_COLUMNS: dict[str, dict[str, str]] = {
    "manual_position_ownership": {
        "request_id": "UI ownership must be known before any adoption or order "
                      "(migrations/20261211_manual_position_ownership.sql)",
    },
    "manual_order_schema": {
        "version": "Protocol capability and service-role access required "
                   "(migrations/20261211_manual_position_ownership.sql)",
    },
    "portfolio_positions": {
        "closed_above_entry":
            "Prove-It Stop phase discriminator — without it the stop fails safe to "
            "an intraday-poke test, which treats almost every position as proven "
            "and effectively disables Phase 1 "
            "(migrations/20260809_add_closed_above_entry.sql)",
        "hwm_rs_score":
            "Rule 1 (RS Decay) anchor — without it RS breakdown never triggers an "
            "exit (migrations/20260716_add_hwm_rs_score.sql)",
        "highest_rs_score":
            "Rule 1 (RS Decay) peak tracker "
            "(migrations/20260719_add_highest_rs_score.sql)",
    },
}

# Columns that no risk rule reads, but that the dashboard reports from. Missing
# => warn only. Trading is unaffected (the agent prices positions from IBKR live
# via ib.portfolio(), not from these columns), but the operator-facing numbers
# are silently wrong, which is its own kind of dangerous.
ADVISORY_COLUMNS: dict[str, dict[str, str]] = {
    "portfolio_positions": {
        "current_price":
            "IBKR mark used for dashboard position values — without it the "
            "dashboard falls back to COST BASIS, so Invested Portfolio Value "
            "shows what you paid and Unrealized P&L shows $0.00 "
            "(migrations/20260904_add_ibkr_position_values.sql)",
        "market_value":
            "IBKR PortfolioItem.marketValue for dashboard totals "
            "(migrations/20260904_add_ibkr_position_values.sql)",
        "unrealized_pnl":
            "IBKR PortfolioItem.unrealizedPNL for dashboard totals "
            "(migrations/20260904_add_ibkr_position_values.sql)",
        "ibkr_synced_at":
            "'as of' timestamp for the three columns above — without it the "
            "dashboard cannot distinguish a stale broker mark from a "
            "never-synced position (migrations/20260904_add_ibkr_position_values.sql)",
    },
    "account_balances": {
        # One probe stands for both health columns — same migration. Advisory,
        # not critical: a missing column degrades operator visibility into the
        # alert channel, never a risk rule. The agent writes these as a separate
        # best-effort update, so an unapplied migration cannot fail the balance
        # sync that the dashboard and exit sizing depend on.
        "telegram_consecutive_failures":
            "Telegram alert-channel health (with telegram_last_success) — "
            "without it a dead alert channel is invisible outside the container "
            "logs, which is how the 2026-09-18 outage went unnoticed through "
            "five buys and a close "
            "(migrations/20260918_add_telegram_health.sql)",
    },
    "agent_logs": {
        # Diagnostics only. A missing table means the agent's log stays on the
        # host, where it is unreadable from a network that cannot reach it --
        # degraded visibility, never degraded trading. flush_logs_to_supabase()
        # swallows the insert error, so an unapplied migration cannot interrupt
        # the monitor cycle.
        #
        # Probed on `message` rather than the newer columns so the check still
        # passes on a host that has applied only the first migration: shipping
        # degrades gracefully there (the extra columns are simply rejected),
        # whereas a missing table means nothing ships at all.
        "message":
            "shipped execution-agent log lines — without the agent_logs table, "
            "the agent's log is readable only via `docker logs` on the "
            "production host "
            "(migrations/20260918_add_agent_logs.sql, then "
            "migrations/20260918_expand_agent_logs.sql)",
    },
    "trigger_history": {
        # One probe stands for all three shadow columns — they ship in the same
        # migration, so probing each would cost three round trips to learn one
        # fact. Research-only: no risk rule and no dashboard number reads them,
        # so a miss degrades the 2026-10-19 RS review, never trading. The
        # screener strips these and retries on insert failure, so an unapplied
        # migration cannot interrupt live screening either.
        #
        # Probed on trigger_history rather than daily_triggers for two reasons:
        # the archive is what research/rs_percentile_review.py actually reads,
        # and daily_triggers sits in the buy path, which the startup guard has
        # no business touching before the market-direction gate has run.
        "rs_percentile":
            "shadow relative-strength rank (with rs_excess_return and "
            "rs_12w_return) — without it the saturated rs_score cannot be "
            "evaluated and decisions/provisional_decisions.json entry "
            "'rs-percentile-shadow' has no data to review "
            "(migrations/20260917_add_rs_percentile.sql)",
    },
}

# Analytics/archive objects. Missing => warn only, never block trading.
ADVISORY_TABLES: dict[str, str] = {
    "trigger_history":
        "point-in-time trigger archive — without it the screener truncates daily "
        "and the rejected-candidate control group is destroyed "
        "(migrations/20260809_add_trigger_history.sql)",
    "trigger_decisions":
        "buy/skip audit log (migrations/20260809_add_trigger_history.sql)",
    "watchlist_history":
        "point-in-time fundamental screen archive "
        "(migrations/20260809_add_watchlist_history.sql)",
    "exit_requests":
        "Smart OCA managed-exit queue — without it request_exit.py cannot queue "
        "an exit and the agent falls back to the automated ladder only "
        "(migrations/20260818_add_exit_requests.sql)",
}

REPAIR_SCRIPT = "migrations/20260813_apply_missing_migrations.sql"

# Tables whose whole purpose is to be WRITTEN, where a read probe cannot tell
# you whether that works.
#
# Under row-level security a denied SELECT returns 200 with zero rows, not an
# error. So `_probe` — which only selects — reports a table that the agent
# cannot write to as perfectly healthy, and "empty because nothing shipped" is
# indistinguishable from "empty because RLS rejects every insert".
#
# That is not hypothetical. agent_logs shipped on 2026-09-18 with a policy
# scoped `TO service_role` while the agent authenticates with the publishable
# key, so every flush failed 42501 for a full day while this guard reported the
# table present. The failure was visible only on stderr inside the container —
# the one place the operator could not reach, which is the exact problem log
# shipping exists to solve.
#
# Probing writability costs one insert and one delete per buy cycle. That is
# worth paying only where a silent write failure destroys the point of the
# table, so this list is deliberately short.
ADVISORY_WRITABLE: dict[str, dict] = {
    "agent_logs": {
        "row": {
            "logged_at": "1970-01-01T00:00:00+00:00",
            "level": "INFO",
            "message": "schema_guard writability probe",
            "session_id": "__schema_guard_probe__",
            "seq": 0,
        },
        "why":
            "shipped execution-agent log lines — the table exists but REJECTS "
            "WRITES, so nothing is reaching Supabase and the agent's log is "
            "readable only via `docker logs` on the production host. Usually an "
            "RLS policy scoped to a role the agent does not authenticate as "
            "(migrations/20260918_relax_agent_logs_rls.sql)",
    },
}


@dataclass
class SchemaReport:
    missing_critical: list[tuple[str, str, str]] = field(default_factory=list)
    missing_advisory: list[tuple[str, str]] = field(default_factory=list)
    missing_advisory_columns: list[tuple[str, str, str]] = field(default_factory=list)
    # Table exists and reads fine, but rejects INSERTs — the RLS failure mode a
    # SELECT probe cannot see.
    unwritable: list[tuple[str, str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.missing_critical

    @property
    def degraded(self) -> bool:
        return bool(self.missing_critical)

    def summary(self) -> str:
        if (self.ok and not self.missing_advisory
                and not self.missing_advisory_columns and not self.unwritable):
            return "✅ Schema check passed — all risk-rule columns present."
        lines = []
        if self.missing_critical:
            lines.append("🚨 *SCHEMA DEGRADED — NEW BUYS BLOCKED*")
            lines.append("")
            lines.append("Missing columns that live risk rules depend on:")
            for table, col, why in self.missing_critical:
                lines.append(f"• `{table}.{col}`\n  {why}")
        if self.missing_advisory_columns:
            if lines:
                lines.append("")
            lines.append("Missing reporting columns (trading unaffected, "
                         "dashboard numbers wrong):")
            for table, col, why in self.missing_advisory_columns:
                lines.append(f"• `{table}.{col}`\n  {why}")
        if self.missing_advisory:
            if lines:
                lines.append("")
            lines.append("Missing analytics tables (not blocking):")
            for table, why in self.missing_advisory:
                lines.append(f"• `{table}` — {why}")
        if self.unwritable:
            if lines:
                lines.append("")
            lines.append("Tables that exist but REJECT WRITES (not blocking, "
                         "but the data they should hold is being lost):")
            for table, why, err in self.unwritable:
                lines.append(f"• `{table}` — {why}\n  {err}")
        lines.append("")
        lines.append(f"Fix: run `{REPAIR_SCRIPT}` in the Supabase SQL Editor.")
        lines.append("The agent keeps monitoring and exiting existing positions "
                     "and will re-check automatically each buy cycle.")
        return "\n".join(lines)


def _probe(client, table: str, column: str | None = None) -> tuple[bool, str]:
    """True if the table (and column, if given) is queryable."""
    try:
        client.table(table).select(column or "*").limit(1).execute()
        return True, ""
    except Exception as e:            # supabase-py raises APIError
        return False, str(e)[:200]


def _probe_writable(client, table: str, row: dict) -> tuple[bool, str]:
    """True if a row can actually be INSERTed into `table`.

    A read probe cannot answer this: under RLS a denied SELECT returns 200 with
    zero rows, so an unwritable table looks identical to an empty one.

    The sentinel row is deleted immediately. Cleanup is best-effort and runs in
    its own try block: a probe row that survives is harmless (logged_at is the
    epoch, so the agent's own retention sweep removes it on the next pass),
    whereas an exception escaping here would reach the buy cycle.
    """
    try:
        client.table(table).insert(row).execute()
    except Exception as e:
        return False, str(e)[:200]
    try:
        key = "session_id" if "session_id" in row else next(iter(row))
        client.table(table).delete().eq(key, row[key]).execute()
    except Exception:
        pass
    return True, ""


def check_schema(client) -> SchemaReport:
    """Probe every object a risk rule or archive depends on."""
    report = SchemaReport()
    if client is None:
        report.errors.append("no Supabase client — schema check skipped")
        return report

    for table, cols in CRITICAL_COLUMNS.items():
        table_ok, err = _probe(client, table)
        if not table_ok:
            # The table itself is unreachable. Report every column against it
            # rather than guessing, but do not spam a transport error as drift.
            report.errors.append(f"{table}: {err}")
            continue
        for col, why in cols.items():
            ok, _ = _probe(client, table, col)
            if not ok:
                report.missing_critical.append((table, col, why))

    for table, cols in ADVISORY_COLUMNS.items():
        table_ok, _err = _probe(client, table)
        if not table_ok:
            # Already reported against CRITICAL_COLUMNS if relevant; do not
            # double-report a transport failure as reporting drift.
            continue
        for col, why in cols.items():
            ok, _ = _probe(client, table, col)
            if not ok:
                report.missing_advisory_columns.append((table, col, why))

    for table, why in ADVISORY_TABLES.items():
        ok, _ = _probe(client, table)
        if not ok:
            report.missing_advisory.append((table, why))

    for table, spec in ADVISORY_WRITABLE.items():
        ok, _ = _probe(client, table)
        if not ok:
            # Absent entirely — already the ADVISORY_TABLES story, and a
            # writability failure against a missing table is not a distinct
            # fact. Report it once.
            report.missing_advisory.append((table, spec["why"]))
            continue
        writable, err = _probe_writable(client, table, spec["row"])
        if not writable:
            report.unwritable.append((table, spec["why"], err))

    return report
