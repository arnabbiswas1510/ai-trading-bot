# Operator purchases and position management

The **Manual purchases** dashboard tab sends authenticated, durable requests to
the execution agent. The web container never connects to IBKR. Only the operator
selects tickers, dollar allocations and confirmations. Previewing is not buying;
`confirmed` is not a fill; a pending mode transition is not a completed change.
Neither research calibration completion nor position management mode enables
the separate automated-buy permission.

## Deploy before using the tab

1. Apply `migrations/20261211_manual_position_ownership.sql` in the **live
   Supabase** SQL editor, not research PostgreSQL. It is re-runnable; both
   verification rows must report OK.
2. The execution agent's existing Supabase client must use a **service-role**
   credential. Anonymous/authenticated roles cannot see the capability sentinel
   or ownership table. An empty sentinel response is a failure, never permission
   to assume there are no UI holdings. Keep credentials server-side.
3. Configure an explicit, verified `IBKR_ACCOUNT` in the execution container.
   Configure a separate `MANUAL_ORDER_TOKEN` of at least 32 characters in the web
   container, different from `TRADING_CONTROL_TOKEN`. Use your secret manager;
   never put the actual value in git. The UI holds the operator token in memory,
   not browser local storage. Use the existing HTTPS/Cloudflare access boundary.
4. Preserve and back up the shared `trading-control` Docker volume. It now holds
   ownership, mode, request identities, cash reservations, fill basis and bot
   protective-order identities, in addition to the automated-buy permission.
5. Deploy matching web and execution images **before making any request**. Stop
   the old executor before starting the new one; do not overlap versions. Confirm
   the tab reports a ready protocol-1 execution agent. An old executor cannot
   advertise this capability. Do not roll back to an executor without ownership
   support while UI claims exist: it could import those holdings as automatic.
   The protocol handshake is not permission to run mixed executor versions.
6. Confirm automated buying is OFF. Do not enable it as a workaround for a manual
   order failure. Existing non-UI bot positions retain their normal protection.

Missing ownership/schema/control storage blocks new broker writes rather than
guessing ownership. Existing resting broker orders are not cancelled on startup.
An inaccessible control volume can therefore also prevent repairing **legacy**
positions' stops; restore it promptly and inspect IBKR. A heartbeat alone does
not prove protection. Deployment must be schema-first.
Protective authorization uses verified ownership, not the command-service
heartbeat's 90-second freshness timer: a long monitor pass does not expire its
own protection permission. New entries also require verified ownership.

## Allocation and confirmation

Enter an arbitrary supported USD stock/ETF ticker and a positive dollar cap with
at most two decimals. There are no recommended tickers or hard-coded portfolio
amounts. Buy the fixed allocations **one at a time**, then select **remaining
conservative settled cash** for SPY or another ticker you choose. This is not an
atomic basket: every ticker has a separate preview and confirmation, and later
quotes can change. One unresolved request blocks another; at most
`MAX_POSITIONS` actual stock holdings may be open, including manual holdings.

The executor qualifies exactly one USD stock contract and requires a real-time
bid/ask no older than five seconds. Delayed/frozen data, prices below $1, spreads
wider than 2%, ambiguous contracts and unknown fee estimates are rejected.
Regular NYSE trading hours are required, with at least two minutes before close.

The server computes whole shares at a cent-rounded ask limit. The cap includes
a cash/fee allowance of the larger of **$5 or 1%** of the cap; the allowance must
cover twice the broker's maximum commission estimate. Preview lifetime is
**60 seconds**. The executor rechecks quote, account, contract, mode and cash
before submission; it never raises the approved limit or share quantity.
Principal is limited by the order; actual fees and market outcomes are not
guaranteed. This does not guarantee exact dollar spending or a fill.

Cash is the minimum of fresh USD `SettledCash`, `TotalCashValue`,
`AvailableFunds`, and `NetLiquidation - GrossPositionValue`, less retained manual
purchase reservations. Equity minus gross exposure also caps cash that still
includes money committed to an unsettled purchase outside this queue. Margin buying
power is never used by itself; negative currency cash balances block buying.
Unknown/open orders block purchases except identified bot GTC protective sells.
Reservations remain through **two completed subsequent trading sessions** after
a terminal purchase outcome (zero-fill broker-confirmed cancellations release
their reservation). This deliberately can subtract a purchase twice after cash
tags have already updated. The remaining-cash option is conservative, not “spend
the exact cash balance”; it never recycles an unfilled or unknown purchase.

Review account suffix, ticker, whole shares, limit, principal, fee allowance,
total reservation, management mode and expiry. Check the acknowledgement and
confirm the browser's real-purchase prompt. The executor submits an **IOC
(immediate-or-cancel) limit order**: available shares may fill immediately, and
the unfilled remainder is cancelled. Partial and zero fills are normal.

Request UUIDs are durable and bound to the instructions. Ownership is stored
in Supabase and locally **before** submission. A `submitting` fence is committed
before the broker call. Lost responses, crashes and `unknown` outcomes are never
automatically resubmitted. Refresh status rather than creating a replacement.
Discard only withdraws an intent not yet submitted; it is not a broker cancel.
Use IBKR for direct manual sales/cancellations. An already claimed ticker cannot
be merged, repurchased automatically, or silently reassigned.

## Two explicit position-management modes

**CALIBRATING (initial default)**: UI holdings are excluded from automated
monitoring, stop repair, scale-outs, sells, managed-exit requests and rotation.
They still consume actual account cash/exposure and position slots. Legacy
bot-origin positions remain managed. This mode does not start/stop research
calibration. There is **no bot loss protection** for these manual holdings.

**LIVE**: UI purchases are eligible for the normal bot exit rules, including
automatic sales. Existing UI holdings are taken over too, only after an operator
confirms their fresh scope and the broker confirms protection. New purchases
in LIVE are adopted after their IOC outcome and acquisition fills are resolved.
There is a real interval between a fill and confirmed protection; the tab reports
manual/transition until adoption succeeds. Failed/unknown protection requires
operator inspection; never assume that the mode label proves each lot protected.

Takeover uses actual execution-weighted purchase price and the first execution
timestamp, **not** a new day-zero purchase or IBKR's potentially round-trip-
contaminated average cost. The high-water mark is the maximum of recorded
observations, cost and the current quote; unobserved historical peaks are not
invented. No historical close-above-entry evidence is fabricated. Existing
ledger state is retained across mode changes. Missing fills, fractional shares,
ledger conflicts or external quantity changes block takeover for reconciliation.
The existing trailing/static OCA bracket is used; both legs, their quantities,
blocking group and broker statuses must be confirmed. A price already below the
required exit level blocks takeover rather than triggering an unexpected sell
inside the transition. Once LIVE completes, ordinary exit rules can sell without
another human confirmation.

### LIVE → CALIBRATING

Request a scope preview. It lists every UI ticker, current shares, open-order
identities and already filled quantities, distinguishing positively registered
bot protection from unrelated orders. Explicitly acknowledge cancellation.

Confirmation immediately freezes new bot actions on UI holdings. The executor,
at an idle boundary (never re-entrantly inside another sell), cancels **only**
the listed, positively registered bot GTC protective orders. Other accounts,
legacy bot holdings and unrelated orders are not cancelled. A shared
cross-process operation lock serializes transitions, entry permissions and
sell submission/cancellation. Pre-existing in-flight operations may complete
before the confirmation is accepted.

Only broker cancellation acknowledgement, a fresh order snapshot and unchanged
inventory allow `applied`. Partial fills/new fills, missing acknowledgement,
new orders or changed quantities leave the transition **blocked**, not complete.
Some orders may already have cancelled or filled; no rollback is promised.
Review IBKR, request a fresh scope and explicitly confirm again. The old blocked
request is superseded only by that confirmation. Old managed-exit requests for
the UI tickers are cancelled in the ledger after broker checks finish.

### CALIBRATING → LIVE

Preview and explicitly authorize takeover. All UI holdings must pass acquisition,
inventory and bracket verification before the completed mode changes. An
incomplete takeover remains blocked; some broker stops may already exist.
Unrelated orders block takeover and are never removed to make it pass.

Neither transition changes automated-buy permission. Unmanaged UI positions or
active manual requests/transitions also veto automated entries, even if an old
permission remains ON. After successful LIVE adoption, the operator may separately
enable automated entries; ordinary entry gates and account slot limits still
apply. No calibration process automatically does either action.

## Accounting and recovery

The tab shows broker position marks with source and timestamp. Account equity
remains anchored to IBKR `NetLiquidation`; manual assets are not spendable cash.
CALIBRATING holdings are shown separately from strategy positions. LIVE-managed
UI positions appear in the strategy ledger, without double-counting their
unrealized P&L. Quotes/marks may be stale; do not confuse them with an executable
preview.

An unrecognized broker holding without an existing strategy lot or UI claim is
quarantined and alerted, not automatically imported with an invented purchase
date. Its asset value still contributes to account equity. Resolve ownership
and acquisition evidence explicitly; simply appearing in IBKR does not authorize
the bot to sell it.

On restart, outstanding buy intents reconcile by account, contract, unique order
reference and execution IDs. Unknown results retain their full reservation.
Executions are deduplicated by execution ID. Completed-order quantities must
agree with those executions; a missing quantity is not treated as zero. A
broker-confirmed cancelled remainder can still leave purchased shares: the tab
reports their filled quantity, and LIVE adoption uses those actual fills.
Conflicting or incomplete evidence remains unresolved and is never resubmitted.

Cloud ownership can restore **origin**, not missing local execution/order
evidence. Losing the shared volume therefore does not automatically transfer
management or cancel anything. Restore its backup and reconcile discrepancies;
never delete claims or fabricate fills to unblock an order. This release has no
automated claim deletion/lot merging or arbitrary broker-order cancellation API.

See `decisions/2026-12-11_operator-orders-and-management-modes.md` for why.
