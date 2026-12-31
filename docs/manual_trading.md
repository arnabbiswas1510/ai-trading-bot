# Standalone manual trading

Open **https://trading.abiswas.us/manual** directly or follow **Manual trading**
from the dashboard. Reloads and bookmarks work. This independent screen does not
mount the dashboard, poll its portfolio APIs, or display its automated-entry
control. The web container never connects to IBKR; the execution agent handles
all broker operations.

## IBKR connection

The **Connect IBKR / Disconnect IBKR** control releases the Gateway's trading
login so the operator can use a personal IBKR session. It is not the dashboard's
new-buy permission switch. Both changes require explicit confirmation.

Disconnect waits for a safe executor boundary, then stops the executor,
independent observer and Gateway. During that period the page says Disconnecting;
only verified stopped services produce Disconnected. Bot monitoring and automatic
exits, manual-site orders and fresh broker observations are unavailable while
disconnected. Existing broker-held orders are **not cancelled** and may still
fill. IBKR can take time to release the remote login after the local stop.

Finish or discard a pending manual request and resolve incomplete accounting or
protection recovery before disconnecting. A busy protected operation may reject
the command; that is not a successful disconnect. Controller errors and stale
observations remain visible, with a retry action where appropriate.

Log out of the personal IBKR trading session before selecting Connect. The page
waits for fresh broker connection and executor readiness, not merely running
containers; login approval may be required. Saved entry permission, purchase
management and existing holding policies are preserved. Already-enabled automatic
trading may resume after startup reconciliation.

Disconnect lasts until **Connect** or the **scheduled 6:00 a.m. New York restart**,
which automatically requests reconnection without changing saved entry permission.
The compact page shows status, a toggle and `Reconnects at 6 a.m. ET` while OFF;
safety details are in the confirmation dialog, not a permanent banner.
Ordinary deployments and host reboots preserve OFF. The dashboard stays available, including labelled last-known
holdings. Site access authorizes this control just as it authorizes manual
orders; restrict the HTTPS/Cloudflare perimeter and direct backend access.
The web has no Docker socket: a separate network-isolated controller applies
the fixed lifecycle actions. See
`decisions/2026-12-30_manual-ibkr-connection-control.md` for why.

## Access and meaning of the purchase mode

The existing HTTPS/Cloudflare access protection is the authorization boundary.
**Anyone with access to the site can confirm real purchases and sales.** Restrict
direct backend access. There is no additional application password or unlock
step in either mode. Same-origin, JSON and versioned request-header checks defend
browser commands; they are not a replacement for authentication at the perimeter.
The separate dashboard `TRADING_CONTROL_TOKEN` remains unchanged.

Both modes use **real money**, never a simulated account:

* **CALIBRATING**, the initial purchase default: new purchases are MANUAL-managed.
  The bot does not monitor, stop, scale out, rotate or sell those holdings.
* **LIVE**: new purchases are BOT-managed, including automatic sales. The order
  preview requires acknowledgement of automatic exits. Actual acquisition fills seed protection.
  There is an interval between the fill and verified protection; an error or the
  mode label alone must never be treated as proof that stops are working.

Management is fixed **at purchase time**. Changing the purchase default does not
transfer existing holdings or cancel any protection. A mode change after a buy
preview invalidates that preview. The browser has no purchase-mode picker.
Removing it does not reset the saved default; each order preview still states
the purchase policy and requires its matching acknowledgement. Backend mode
endpoints remain for protocol compatibility and do not enable automated buying
or change the research calibration engine.
Existing bot-origin holdings retain bot management. Unknown external holdings
remain quarantined from automatic management but can be explicitly sold here.

## Buy: cash first, then preview and confirm

Available cash appears **before entering a ticker**, including when there are no
holdings. The compact display shows the amount without permanent explanations
or a cash account/timestamp line. The page polls automatically every five seconds;
there is no manual refresh button or purchase-default panel.
Order-specific acknowledgements and real-order confirmations remain
mandatory. The API retains the IBKR source, account suffix and timestamp for
freshness enforcement. Missing tags,
conflicting open orders or stale data show **Unavailable**, never an invented
zero or the dashboard's estimated balance. Snapshots older than 90 seconds cannot
authorize a purchase. The worker refreshes them after requests and outcomes.

Conservative available USD cash is:

```
max(0, min(settled USD cash, USD currency-ledger cash, TotalCashValue, AvailableFunds,
           NetLiquidation - GrossPositionValue) - retained purchase reservations)
```

Cash comes from a newly completed, request-scoped account download, not an
already active subscription or the SDK's accumulated cache. The worker uses
`reqAccountUpdatesMulti` for the explicitly selected account and account-wide
model, cancels its own subscription afterward, and leaves the executor's normal
account stream intact. Each download has a 10-second limit.

Settled USD cash accepts scalar `SettledCash` or the observed single-entry
`SettledCashByDate` format `YYYYMMDD:amount`, dated **today in America/New_York**.
Both must agree if present. BASE/segment/model values are not substitutes.
Stale or future dates, missing values, conflicting values and unsupported
multi-entry settlement schedules display an explicit unavailable reason rather
than authorizing spending.

Currency balances accept `CashBalance` and `$LEDGER-CashBalance`. An unambiguous
USD ledger is required and caps spending, so positive foreign-currency cash cannot
implicitly fund a USD purchase. Negative or invalid currency balances block purchases. Margin buying power is never
used alone. Sale proceeds are not immediately recycled. Reservations remain
through **two completed subsequent trading sessions** after a terminal buy,
except confirmed zero-fill cancellations. This intentionally can subtract a
purchase twice after cash tags update; “remaining cash” does not promise to spend
every last dollar. Automatic new entries also wait until these reservations are
released by the worker, so their older cash-sizing path cannot double-spend an
unsettled manual purchase. This does not turn the saved entry switch OFF or stop
protective exits.

A cash-download timeout displays its specific reason and clears the usable cash
amount; a previously displayed balance cannot authorize a new purchase. A
cash-only failure does not block an independently validated sale. For other
worker failures, a fresh heartbeat displays the worker's reported reason rather
than calling the whole executor stale. Stale or future-dated snapshots remain
unusable. See `decisions/2026-12-30_ibkr-manual-cash-snapshots.md` for why.

Enter an arbitrary supported USD stock/ETF symbol and a positive dollar cap with
up to two decimals, or choose **Use remaining available cash**. **Review purchase**
does not submit an order. Review the account suffix, whole shares, maximum price,
reserved principal plus fees, purchase policy and expiry. Check the acknowledgement,
then select **Confirm real purchase** and confirm the real-money prompt.

The executor requires exactly one qualified USD stock/ETF contract, a real-time
bid/ask at most five seconds old, price at least $1, spread at most 2%, and a
regular NYSE session at least two minutes before close. It computes whole shares
at a cent-rounded ask limit. The cap reserves max(**$5, 1%**) for fees/cash, which
must cover twice the broker's maximum commission estimate. Preview lifetime is
**60 seconds**. Account, contract, quote, cash, share count and policy are checked
again before submission, without raising the approved limit or quantity.

Manual confirmation works whether automated entry permission is ON or OFF.
Pending requests serialize with automatic entries and exits under the shared
operation lock; manual operations never toggle that permission. All actual
holdings count toward `MAX_POSITIONS`. Additions to an existing ticker and reuse
of a retained UI ownership claim are deliberately rejected rather than mixing
lots with different origins or policies. Each ticker needs a separate preview
and confirmation; there is no atomic basket.

## Sell: any account holding, explicit quantity and confirmation

The holdings table follows the dashboard's financial layout: ticker, shares,
buy price, latest known broker price, market value, dollar profit/loss and percentage
return since purchase. Dollar profit/loss prefers IBKR's unrealized value; percentage
return divides it by buy price times shares. Gains are green with a plus sign,
losses red with a minus sign, and unchanged values neutral.

The executor uses the same linked-account broker valuation path as ordinary
reconciliation: portfolio marks when available, otherwise server-computed
`reqPnLSingle` position values. Good marks are retained in the shared local
`manual_position_marks` table, keyed by account and contract. If a subsequent
read has no valid mark, the page keeps the last good numbers and their **original**
observation timestamp, including across executor restarts. `IBKR · last known`
labels retained or stale values; the timestamp is in its tooltip and is not an
exchange-tick timestamp.

If quantity or average acquisition cost changed, the saved price is applied to
the current broker quantity/cost and labelled `estimate`; the previous lot's
total or profit is not reused. Missing broker profit is likewise calculated and
labelled, not fabricated as zero. An observed closed position clears its cache.
Account/contract/symbol mismatches and invalid or future observation times cannot
supply a retained valuation. With no good mark ever recorded, values remain
dashes rather than invented quotes. A newly deployed empty cache must first
receive a valid broker mark.

These values are **display-only**. They never authorize an order, replace fresh
bid/ask or inventory checks, or drive protection. The local table is created
automatically on startup; no Supabase migration is needed. See
`decisions/2026-12-30_manual-last-known-valuations.md` for why.

Expand a ticker for its management policy, entry origin, available-to-sell shares
and any sale restriction. These details no longer occupy full table columns.
This layout does not import dashboard API polling or alter execution checks.

**Sell** lists all holdings in the explicitly configured account, not just
UI purchases. Choose positive whole shares or **Sell all available shares**.
The page shows entry origin and fixed management separately. Review the fresh
bid-based minimum limit, gross proceeds, broker fee estimate, account, quantity
and any identified protective orders. A separate acknowledgement and real-sale
confirmation are mandatory. No short sales, fractional liquidation, other-account
inventory or quantities exceeding fresh inventory are permitted.

Registered bot GTC protection on the chosen holding can be cancelled only as part
of that confirmed preview. Cancellation must be acknowledged, orders rechecked,
and inventory unchanged before the sale is submitted. A protective fill during
cancellation aborts the sale and requires reconciliation. An unrelated,
unregistered, other-client or already-executing order is never cancelled to force
a sale through. This includes pre-upgrade protection whose ownership cannot be
proved from durable identities: resolve such orders in IBKR first.

Both buys and sells use **IOC (immediate-or-cancel) limit orders**. Zero or partial
fills are normal; “cancelled” refers to the unfilled remainder, not to filled
shares. After a definitive sale outcome, previewed bot protection is restored
for the broker-confirmed remainder, without increasing its quantity or loosening
its saved prices/parameters. MANUAL-managed holdings do not acquire automatic
protection. Full closes need no replacement orders.

Protection restoration does not wait for Supabase accounting: the executor can
restore the exact approved protection using durable terminal evidence even during
a cloud outage. This narrowly scoped recovery permission does not authorize
other trading or change ownership. New commands remain fenced until accounting
and protection recovery both finish. Unknown replacement outcomes never cause
duplicate protective submissions. There is no atomic transaction spanning IBKR
and Supabase; a cancellation, disconnection or competing external order can still
require operator action.

The local recovery record separately retains an acknowledged replacement and its
verified execution IDs. If that replacement partially or fully fills while cloud
accounting is unavailable, the retry checks that **original remainder minus those
replacement fills equals current broker inventory**. Acknowledgement alone never
excuses an unexplained inventory change or a missing protective order. Execution
callbacks save this evidence locally before cloud I/O, so a cloud failure followed
by broker-session loss does not erase it. No retry resubmits an uncertain replacement.
The original manual sale is booked only for its own executions; replacement fills
are persisted separately as AUTOMATED exits for normal reconciliation. A still-open
partially filled protective exit can continue to require partial-fill reconciliation;
its proceeds are never silently merged into the earlier manual sale.

## Durable ownership, accounting and recovery

Supabase `manual_position_ownership` records immutable `entry_origin=MANUAL`
and `management_policy=BOT|MANUAL`. Automated purchases instead write
`entry_origin=AUTOMATED`, `management_policy=BOT` on `portfolio_positions`.
Legacy entry origin stays unknown unless supported by evidence. Management and
origin are different facts: a manually placed LIVE purchase is still manually
placed even though the bot manages it.

Broker executions carry explicit origin references for new automated buys,
protective exits, and operator CLI orders. Reconciled exits inherit an origin
only when all matched fills agree; old or unrecognized references stay unknown.
Commission callbacks update the request audit and realized/remaining entry
costs by execution ID even when fees arrive after order booking. Terminal booking
also resolves fees already persisted in `ibkr_fills`, checking account, ticker,
side, `order_ref`, shares and price. This covers callbacks arriving before the
audit or between terminal detection and booking: stale local NULL fees cannot
erase those known fees. Every execution must have a reported fee before an
aggregate is presented as complete. Missing fees remain unknown, not zero.

`manual_order_audit` records each submitted request's action, MANUAL order origin,
original entry origin, policy, account, approved plan and actual execution IDs.
The `apply_manual_order` database function atomically records terminal evidence,
creates a new purchase position or reduces/closes an existing sale position, and
inserts a sale's `trade_history` row exactly once. Manual sales have
`exit_origin=MANUAL` without rewriting entry origin. Known entry commissions are
allocated proportionately across partial sales; actual reported exit commissions
are recorded. Missing commissions remain NULL, not zero; net results remain
provisional until evidence exists.

An external holding without a known acquisition date/cost history can be sold,
but its sale remains in the audit rather than inventing a realized-profit trade.
A position with conflicting ledger quantity must be reconciled first. Partial
sales append their execution IDs to `portfolio_positions.manual_sell_exec_ids`,
without moving the legacy automated scale-out timestamp. A later automatic close
excludes precisely those IDs from proceeds and uses the **same remaining execution
IDs** for fees, restricted to the selected account. A legitimate protective fill
at the same timestamp as the manual trim is retained. Old lots keep their existing
time-window behavior; when no exact closing executions or complete fees exist,
the closing commission remains unknown.

SQLite in the shared control volume retains request UUIDs, fixed-policy mirrors,
execution-ID evidence, cash reservations and protective identities. The durable
submission fence is written before any broker submission/cancellation. Lost
responses, restarts and unknown outcomes never automatically reissue an order.
Discard withdraws only an intent that has not begun submission. Unknown/cancellation
races stay blocked: inspect IBKR and reconcile evidence rather than deleting rows
or creating a replacement request. Preserve and back up the shared volume.

## Deployment and upgrade

1. Apply `migrations/20261211_manual_position_ownership.sql` **if not already
   applied**, then `migrations/20261211_standalone_manual_trading.sql` in **live
   Supabase**, not local research PostgreSQL. Both are re-runnable; the second's
   verification rows must report OK. These scripts do not place broker orders.
2. Keep the ordinary `SUPABASE_KEY` unchanged. The host `.env` must also contain
   the resolved, same-project service-role credential from Bitwarden's
   `INTRADAY_SUPABASE_KEY`, plus explicit verified `IBKR_ACCOUNT`. Compose maps
   that private key to `SUPABASE_KEY` **inside execution-agent only**, overriding
   both shared environment files. This is required even with local research.
   Missing/empty input stops Compose configuration; an `@bws` placeholder or a
   nonempty wrong-role/wrong-project key is not usable. No new key, password or
   calibration setting is required. Old manual-password configuration is unused.
3. Preserve the `trading-control` volume. Deploy matching **protocol-2** web and
   executor images together; do not overlap executors. The protocol gate rejects
   old browser headers and mismatched schema/worker versions. Applying the new
   migration before the new executor intentionally fences old manual writes.
4. Old unsubmitted previews/confirmations are rejected, not reinterpreted.
   Partly applied/blocked legacy mode transitions and unresolved legacy broker
   orders must be reconciled before the new service becomes ready. Never erase
   them as an upgrade workaround.
5. Legacy cloud claims without a policy are initialized only from the original
   local claim's confirmed `managed` state, never from the latest global mode.
   A missing/mismatched volume blocks that conversion. Existing saved entry
   permission, mode, fills and request history are preserved.
6. Confirm `/manual` loads directly, the worker stays running, cash has a fresh
   broker timestamp, and existing broker protection remains intact. A heartbeat
   or dashboard reachability alone proves none of these. No production migration,
   deployment or real order is performed while authoring this patch.

The web remains broker-free. Executor packaging includes `manual_sales.py` and
the existing import/calendar build check; offline copied-image tests guard missing
dependencies. Cloud ownership does not replace lost local execution/recovery
evidence. Restore backups and reconcile discrepancies; do not delete claims,
fabricate fills or roll back to an executor without ownership protection.

### Cash blocked by database permissions

`permission denied for table manual_order_schema` (`42501`) means the worker
cannot pass ownership verification, so it has not reached cash publication.
An ordinary key can read existing portfolio tables without being authorized for
the private manual tables. Do not grant access to `anon` or replace the shared
ordinary key for every service.

Supply the existing private Bitwarden key in the host `.env` as
`INTRADAY_SUPABASE_KEY`, without printing it or regenerating unrelated host
settings. Deployment does not automatically render `.env` from Bitwarden.
After the patched Compose file reaches the host, normal deployment recreates
the executor when this environment mapping changes. If only the host credential
is updated afterward, use the intent-aware deployment helper from
`/home/pom/docker/ai-trading-bot`:

```bash
TRADING_RUNTIME_MODE=observe sh scripts/deploy_runtime.sh
```

This preserves gateway connection intent and the shared control volume; a
disconnected executor is staged stopped rather than silently resumed.
`docker restart` alone does not load changed environment values. Do not enable automated entries
or reset ownership to repair credentials. Confirm the manual status becomes
ready and cash has a fresh broker timestamp; another explicit broker error must
be resolved rather than substituting an estimated balance.

See `decisions/2026-12-14_executor-private-supabase-key.md` for why.

See `decisions/2026-12-11_standalone-manual-trading.md` for why.
