# Request-scoped IBKR cash downloads for manual trading

Date: 2026-12-30
Status: Accepted

## Context

The manual trading screen could not display available cash even with a connected
gateway. Read-only production diagnosis reproduced two defects: repeated
`reqAccountUpdates` calls timed out on the already active legacy subscription,
and the gateway supplied `SettledCashByDate` rather than scalar `SettledCash`.
Its currency balances also used `$LEDGER-CashBalance`, which the old negative
currency check did not recognize.

Separate, request-scoped `reqAccountUpdatesMulti` downloads completed repeatedly
and returned the required account-wide cash fields. No orders, service restarts,
configuration changes or database writes were performed during diagnosis.

## Decision

`manual_order_worker.fresh_cash_values` uses a unique request ID, the explicitly
selected account and the empty (account-wide) model. Like the research observer's
download mechanism, it accepts only matching callbacks before the request's
completion, with a 10-second bound. It does not use the SDK's accumulated cache
as evidence of freshness. The temporary callback and request are cleaned up and
the subscription cancelled on success or failure; the executor's legacy stream
is untouched.

Accept the existing USD `SettledCash` scalar or the observed single-entry
`SettledCashByDate` representation `YYYYMMDD:amount`, dated today in
America/New_York. If both are supplied, their amounts must agree. Do not infer
USD from BASE, combine segment/model accounts, select a future settlement, or
guess an unsupported multi-entry schedule. Missing, malformed, stale, future
or conflicting evidence blocks purchases with an explicit error.

Recognize both currency-ledger tag names, require an unambiguous USD balance,
and reject negative or invalid balances in any reported non-BASE currency.
The actual USD ledger is also a cap: positive cash in another currency cannot
silently authorize borrowing USD. The budget is the minimum of settled cash,
USD ledger cash, TotalCashValue, AvailableFunds and NetLiquidation less gross
positions, minus retained purchase reservations, floored at zero. Margin
buying power alone never authorizes a purchase.

Cash-download timeouts publish unavailable cash with a specific reason instead
of leaving a previous amount looking usable. This cash-only failure does not
disable independently validated sales. Other worker failures remain blocked;
the page displays the reported worker reason when its heartbeat is fresh.
Stale or future-dated heartbeats remain unusable.

## Consequences

This repairs broker-data compatibility without changing order confirmation,
market hours, position limits, reservation retention, protective management,
automated-entry permission or calibration settings. Preview and submission
continue to download and validate cash independently.

Unsupported settlement schedules intentionally remain unavailable rather than
guessing a spendable amount. Supporting another format requires its documented
semantics and regression coverage first. No schema migration or new credential
is required. Deploy the executor and web artifacts through the normal pipeline;
do not restart the gateway to fix this application bug.

Current behavior is documented in `docs/manual_trading.md`,
`docs/buy_logic.md` and `README.md`. The replaced legacy path is recorded in
`docs/retired_code.md`. Offline tests exercise real SDK callbacks, request
isolation, cleanup, failure states, dated settlement and currency debt.
