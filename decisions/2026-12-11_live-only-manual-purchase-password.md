# Simple manual purchases with a LIVE-only password

Date: 2026-12-11
Status: Superseded by [standalone fixed-policy manual trading](2026-12-11_standalone-manual-trading.md)

> 2026-12-11: The extra LIVE password and global handover described below no
> longer apply. Both modes rely on existing site access protection, retain real
> order confirmation, and fix management at purchase time. The original decision
> body records the prior design and is not current setup guidance.

## Context

The operator found patch 127's all-mode machine-token screen and dense controls
unintuitive. The requested workflow is symbol plus dollars (or remaining cash),
validation, review, then personal confirmation. A human-chosen password should
protect LIVE, including the decision to enter LIVE, without blocking CALIBRATING.
No live order, production configuration or strategy change is authorized by this
UI/API change.

## Decision

Replace the all-mode token gate with server-side `MANUAL_ORDER_PASSWORD`, empty
by default and with no minimum length. Never commit a password, verifier or hash.
Missing configuration permits CALIBRATING but denies LIVE access and takeover.
The existing host `.env` is loaded by Compose; normal deployment preserves it.
Configuration must be supplied privately by the operator.

The minimal `/api/manual-orders/access` response contains only mode/revision,
whether a password is required/configured, and whether a transition is pending.
Every private manual API read/action authorizes under the shared reentrant
operation/file lock, using persisted mode and pending transitions. The read
transaction ends before invoking a store command; the operation lock remains
held, avoiding both a mode-check race and nested SQLite write deadlocks.
LIVE, confirmed/applying/blocked transitions, and every LIVE preview/confirmation
(including an older request UUID) require the password. CALIBRATING becomes
password-free only after safe completion with no pending transition.

Use constant-time verification of an empty-user HTTP Basic credential in the
Authorization header over HTTPS. This is a per-request password, not a browser
login cookie: no URL, browser storage, request-body password or persistent
browser session. The UI keeps it only in tab memory, clears it on lock, unmount
and completed mode/revision changes, and never attaches it outside manual API
calls. Public access polling sends no credential. Transient status failures
hide stale data but retain a valid in-memory password to avoid re-prompt loops.
Five incorrect provided passwords in 60 seconds trigger a bounded, process-local
one-minute retry response. Missing-password polling does not consume attempts.
This is modest throttling, not a replacement for Cloudflare Access.

The manual router rejects cross-origin/same-site browser requests, mismatched
Origin/Host and non-JSON writes, and requires a dedicated request header on
private reads/writes. It does not trust forwarded host/protocol headers.
Same-host HTTPS origins work through the existing HTTP TLS-proxy upstream;
same-origin HTTP works for local development. Vite preserves Host on this API's
proxy route. The dashboard's broad development CORS policy does not bypass
these handler checks.

## Consequences

- **Anyone allowed to access the dashboard can make personally confirmed
  CALIBRATING purchases.** Validation is not authentication. Keep Cloudflare
  Access and restrict direct dashboard/backend network access. The password
  protects the manual API, not every existing dashboard endpoint. Do not send it
  over untrusted HTTP or configure proxies to log Authorization.
- The main form is symbol, amount/remaining cash, **Review order**, a compact
  account/share/cost summary and explicit confirmation. Mode transitions and
  detailed history are disclosures, not mandatory reading before every quote.
  Partial/unknown fills and incomplete protection/cancellation stay prominent.
- The server still validates symbols, positive dollar amounts, quotes, fees,
  settled cash, account, positions, mode-specific acknowledgement and expiry.
  Ownership, execution, exit rules, partial fills and automated-buy permission
  are unchanged. No broker library is added to the web process.
- The former token, frontend gate and associated setup are recorded in
  `docs/retired_code.md`. This is an operator-requested access/UI decision, not a
  parameter selected from trading results; no provisional parameter is created.

Current instructions: `docs/manual_trading.md`, `docs/configuration.md`,
`docs/trading_control.md`, `docs/buy_logic.md`, and `README.md`.
