# Operator-confirmed purchases and reversible UI position management

Date: 2026-12-11
Status: Superseded in part by [standalone fixed-policy manual trading](2026-12-11_standalone-manual-trading.md)

> 2026-12-11: Global UI-holding takeover/cancellation, the automated-buy-OFF
> requirement and the additional manual credential are superseded. Management is
> fixed per purchase; mode changes affect new purchases only. `/manual` supports
> confirmed purchases and sales under the existing site access boundary in both
> modes. Execution, ownership and no-resubmission safeguards remain, with protocol-2
> upgrades described in the linked decision. The original body remains historical.

## Context

The operator needs custom dollar purchases, including a final ticker funded
from remaining own cash, while automated buying is off. Permanent manual
ownership is insufficient: the operator explicitly selected takeover of existing
UI holdings on entering LIVE, and return to manual management with cancellation
of their bot protection on entering CALIBRATING. Research calibration and
automated entry permission are separate concerns.

## Decision

Keep the web process broker-free. Authenticated requests and confirmations go to
the shared SQLite control volume; only the executor contacts IBKR. Persist UI
origin in a service-role-only Supabase table before buys can fill. Introduce a
service-role-readable protocol sentinel and a fresh executor capability lease.
Deploy schema first and never run an old executor against UI-owned positions.

Use sequential, independently confirmed whole-share IOC limit purchases, not an
atomic portfolio rebalance. A fresh quote and conservative settled-cash budget
determine quantity, with explicit fee allowance and retained reservations.
Unknown broker outcomes are never replayed. Each ticker remains a single
ownership domain; no silent merging, automatic repurchase or claim deletion.
Retire reconciliation's automatic import of unknown broker holdings: quarantine
and alert instead of inventing acquisition age and granting automatic management.

CALIBRATING is the initial management mode. It suppresses bot actions on UI
positions only; legacy positions keep their existing management. LIVE adopts
existing UI positions after fresh acquisition/inventory checks and broker-
confirmed protection. Actual fill cost/age are retained; only observed high
water and closing evidence are used. A crossed exit level requires operator
resolution before takeover.

Both mode directions require fresh scope preview and explicit authenticated
confirmation. Pending transitions freeze new bot actions on UI holdings.
Returning to CALIBRATING cancels only positively registered, scoped bot
protective orders and waits for broker confirmation and unchanged inventory.
Missing/partial outcomes are visible blocked transitions requiring a new
confirmation, not optimistic success. No startup or calibration callback
changes mode or cancels orders.

Extend the existing entry-control reservation to a shared cross-process
operation lock. The entry-permission check still uses a SQLite transaction, but
releases it before broker calls so protective-order identities can be durably
committed before transmission. Permission setters share the operation lock;
mode changes cannot interleave with sell cancellation/replacement. Cooperative
manual polling occurs only at daemon idle boundaries, not in every `ib.sleep`.

## Consequences

- The operator, not an assistant or research engine, confirms real purchases.
- Manual orders require automated entry permission OFF. Unmanaged UI positions,
  active manual orders and mode transitions also block automated entries.
  Mode itself never enables or disables that permission.
- Every actual stock holding occupies a position slot, including manual ones.
  Dollar amounts remain operator choices, not strategy recommendations.
- Preserving the control volume is mandatory. Missing verified ownership
  fails closed even when that prevents repair of a legacy position's stops;
  already resting broker orders remain in place. This qualifies the previous
  “unavailable entry control never affects protective execution” invariant:
  missing **entry permission alone** is not missing **ownership authority**.
  Stale command-service liveness alone does not expire protection authorization.
- Transition failure is not atomic rollback. Some stops may have been placed,
  cancelled or filled; the UI must say blocked and show the last completed mode.
- IOC orders limit the lifetime of an unprotected remainder, but cannot eliminate
  the interval between a fill and protection. LIVE is not a promise of zero loss.
- Two subsequent trading sessions of retained purchase reservations deliberately
  understate spendable cash when broker cash has already incorporated the debit.
  The remaining-cash option is not a guarantee of investing every dollar.
- No production orders, cancellations, mode writes or schema applications are
  performed as part of authoring/testing this patch. Validation uses mocks.

Current operator instructions: `docs/manual_trading.md`. Buy/sell/configuration
docs and README link there; the research calibration engine is unchanged.

## 2026-12-11 implementation addendum: completed-order evidence

The final implementation reconciles IOC outcomes using executions deduplicated
by execution ID and scoped to the account, contract and request reference.
IBKR's completed-order response reports quantity through `order.filledQuantity`;
its freshly constructed `orderStatus.filled` can still be zero. Treating that
default as confirmed zero would leave a valid partial purchase unresolved and
prevent LIVE management from adopting the purchased shares.

Completed-order quantities corroborate executions; they do not replace them.
A missing quantity is not a confirmed zero. Conflicting quantities or incomplete
execution evidence retain the unresolved state and cash reservation, without
resubmission. A cancelled remainder with matching fill evidence is terminal,
and its purchased shares remain subject to the confirmed management authority.
This implements the original unknown-outcome policy without relaxing ownership,
cash, confirmation or mode-transition safeguards.

## 2026-12-11 deployment addendum: explicit image dependencies

Production inspection found the executor repeatedly failing at
`from manual_orders import guarded_sell`: the explicit `Dockerfile.agent` copy
list omitted `manual_orders.py`, `manual_order_worker.py` and
`position_management.py`. The shared SQLite file still contained only
`entry_control` and `agent_status`, so the web's manual-order access endpoint
reported storage unavailable. The executor never reached the existing
idempotent initialization. This was an image-packaging defect, not permission
to reset the database or weaken ownership checks.

The repair copies all three modules and installs the exchange calendar needed
by their purchase-time checks. A broker-free image-build smoke check imports
them and evaluates a known trading session. The existing import-closure guard
is supplemented by an isolated copied-image test that initializes a legacy
control database twice while preserving its entry permission and heartbeat.

The Manual purchases route also omits the unrelated automated-entry control
panel, which otherwise displayed its separate token prompt above the new form.
The panel remains available on other routes and its permission is unchanged.
No live order, mode transition or protection rule is changed by this repair.
See `docs/manual_trading.md` for recovery without deleting prior state.
