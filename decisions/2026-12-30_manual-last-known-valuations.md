# Retain last-known broker valuations on the manual trading page

Date: 2026-12-30
Status: Accepted

## Context

The manual page displayed shares and acquisition cost but blank price, market
value and profit/loss columns. Its reader used only `ib.portfolio()`, bypassing
the existing `build_ibkr_price_map` linked-account path. That path obtains
server-calculated position values through `reqPnLSingle` when the legacy
portfolio stream is unavailable. Each failed manual read also discarded earlier
values and assigned a new timestamp to rows with no mark.

The operator requested last-known values rather than blanks and removal of the
Purchase management default panel. A read-only production API inspection
confirmed the manual response contained null valuation fields; it did not
submit trades or change production state.

## Decision

Reuse the existing IBKR price-map builder for manual holdings, bypassing its
short in-memory cache when capturing a new display snapshot. Accept only marks
matching the current broker account, contract, symbol and quantity, with finite
positive prices/values and finite profit/loss. This neither opens another broker
connection nor changes the executor's account subscription.

The manual reader bounds synchronous broker requests at 10 seconds and restores
the caller's timeout. The shared PnL adapter rejects quantity changes between
position and valuation snapshots and IBKR unset-value sentinels; dividing a
new smaller position's value by an old larger quantity would fabricate a price.
Missing PnL is identified separately from a genuine zero.

Store successful display snapshots in `manual_position_marks` in the shared
local control SQLite database, keyed by account and contract ID. Startup creates
the table idempotently; no Supabase migration or new credential is needed.
Missing/invalid updates do not overwrite good values. An observed closed
position removes its saved mark. Different accounts, contracts and symbols
cannot inherit the saved valuation.

For unchanged quantity and cost, reuse the broker's recorded price, value and
profit/loss. If quantity or average acquisition cost changes, apply only the
saved price to the current broker quantity and cost, labelling the resulting
value/profit as an estimate. The IBKR price-map adapter exposes whether its
profit/loss was actually reported; an absent broker profit must not appear as a
false zero on this page. Valid existing live-pricing values remain unchanged;
incoherent quantities and unavailable-value sentinels are no longer marks.

Retained values keep their original observation timestamp and are labelled
`IBKR · last known`; calculated values additionally say `estimate`. That
timestamp describes when the executor observed the broker snapshot, not a
claimed exchange-tick time. Values with no trustworthy history remain
unavailable. There is no invented cost-basis quote and no unlabelled FMP value.

The saved values are display-only. They do not authorize a purchase, price an
order, prove sellable quantity, or update a protection peak. Cash, fresh quotes,
current inventory and explicit confirmations keep their existing checks.

Remove the browser's purchase-mode picker without resetting the saved default
or any holding's fixed policy. Backend protocol-2 mode endpoints remain for
compatibility; existing requests retain their original protocol semantics.
Every purchase preview still states management and requires its specific
real-order acknowledgement. No mode or trading permission is changed by deploy.

## Consequences

Holdings can display broker values for linked accounts and retain them across
temporary missing updates and executor restarts. A previously empty cache needs
one valid broker mark before it can retain anything. Old values are informative,
not executable quotes, and the UI exposes their timestamp in the source tooltip.

The local control volume must continue to be preserved. The existing retained
purchase reservations, manual ownership and execution-recovery data are not
altered. No live threshold, strategy setting or automatic-management rule changes.

See `docs/manual_trading.md` for current behavior and `docs/retired_code.md`
for the replaced lookup and removed UI panel.
