# Standalone manual purchases and sales with fixed purchase management

Date: 2026-12-11
Status: Accepted; browser mode picker superseded by [last-known valuations and picker removal](2026-12-30_manual-last-known-valuations.md)

> UI and valuation clarification - 2026-12-30: the browser no longer offers a
> purchase-mode picker. The saved default, fixed holding policies and per-order
> acknowledgements remain unchanged; protocol-2 mode endpoints remain compatible.
> Manual holdings now retain labelled last-known broker values for display only.
> See `2026-12-30_manual-last-known-valuations.md`.

> Cash integration clarification - 2026-12-30: fresh cash uses request-scoped
> account downloads, supports today's dated settlement field, and checks both
> currency-ledger tag formats. The no-borrowing contract is unchanged; actual USD
> ledger cash additionally caps the budget. See
> `2026-12-30_ibkr-manual-cash-snapshots.md`. The original decision below remains
> the record of the standalone trading design.

> Implementation clarification — 2026-12-11, before patch 130 delivery:
> manual trims use recorded execution IDs, not an advanced timestamp cutoff,
> to separate their proceeds and fees from later automatic exits. Acknowledged
> replacement protection and its verified fills survive accounting retries in
> the local recovery journal; the acknowledgement is not permission to ignore
> unexplained inventory changes. Terminal booking resolves commissions from
> matching persisted broker fills as well as local evidence, including callbacks
> that preceded audit booking. These corrections preserve the decision's
> fixed-management, explicit-origin and no-duplicate-order contracts.

## Context

The operator requested a separate site at `/manual`, purchases and sales of any
account holding, and available cash before an order is entered. After explicit
clarification, the operator chose management fixed at purchase time, sales of
bot-origin holdings with preview/confirmation, and removal of the extra LIVE
password. These supersede the earlier global handover/cancellation and password
decisions; their original bodies remain historical records.

## Decision

Render the standalone React screen at `/manual`, independently of dashboard data
polling and automated-entry controls. Existing HTTPS/Cloudflare protection is the
access boundary in both modes. Keep same-origin JSON/versioned-header checks and
two-stage real-order confirmations, not an extra password.

LIVE manual purchases have MANUAL entry origin and BOT management. CALIBRATING
purchases have MANUAL origin and MANUAL management. Persist these separately in
Supabase and mirror them locally. Global mode changes only select the default
for new purchases, never alter existing holdings or cancel stops. Automatic buys
record AUTOMATED origin. A manual sale records MANUAL exit origin independently
of the lot's acquisition origin.

Keep the web broker-free and use durable execution-agent requests with immutable
previews, explicit account selection, whole-share IOC limits, fresh quotes, cash
and inventory checks, and unknown-outcome no-resubmission fences. Show broker
cash snapshots before ticker entry. Conservative purchase reservations also fence
automatic new entries until released, preventing the older automated sizing path
from spending unsettled manually committed cash.

Permit explicit sales of any long USD stock/ETF holding. Cancel only positively
registered, previewed protection for that holding, verify cancellation and fresh
inventory, then submit. Restore previewed bot protection for a confirmed remainder
independently of cloud accounting availability; never duplicate uncertain orders.
All new bot sell submissions receive durable identities. Unregistered legacy or
external orders require operator resolution in IBKR, not client-ID inference.

Use a private Supabase order audit and an idempotent transactional booking RPC
for terminal fills, positions and realized sales. Preserve actual acquisition
basis, partial-sale cutoff and proportionate commissions. Unknown external
acquisition histories produce an audited sale, not invented profit or entry age.
Pending accounting/recovery fences new commands and automatic actions on the lot.
Late commission callbacks update the audit and allocated costs by execution ID.
Explicit execution references distinguish automatic entries/protection from
operator CLI entries/exits; unrecognized historical origins stay unknown.

Upgrade to protocol 2 with an additive, re-runnable migration. Reject old
unsubmitted commands; block unresolved legacy orders or partly-applied handovers
for reconciliation. Initialize legacy policy only from matching confirmed local
management, never the latest mode. Preserve the shared volume and deploy web and
executor together.

## Consequences and limits

Anyone allowed through site protection can confirm real trades; direct backend
access must remain restricted. Both modes are real-money. No live configuration,
calibration evidence, production database or broker transaction is changed while
authoring this implementation.

Broker submission and SQL accounting cannot be globally atomic. Unknown results,
late fills, lost local evidence and ambiguous legacy orders may require operator
reconciliation. Whole shares only; no short selling, lot merging or automatic
reuse of retained UI claims. Conservative cash reservations may temporarily stop
automatic new entries without disabling protection or changing saved permission.
There is a real interval before protection is confirmed. These are execution
constraints, not return claims or strategy parameter tuning.

Current operating behavior and deployment steps are in `docs/manual_trading.md`;
related buy/sell, configuration, trading-control and README pages are synchronized.
The retired mechanisms are recorded in `docs/retired_code.md`.
