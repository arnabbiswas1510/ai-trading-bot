# Executor-only private Supabase credential

Date: 2026-12-14
Status: Accepted

## Context

After the manual-trading migrations became available, the executor still could
not publish cash: its ownership capability read failed with SQLSTATE `42501`
(permission denied). The host `.env`, running executor and Bitwarden
`SUPABASE_KEY` agreed, but that key used the `anon` role. Successful reads of
ordinary portfolio tables had not proved access to the private manual tables.
The same Bitwarden project already held a same-Supabase-project `service_role`
credential as `INTRADAY_SUPABASE_KEY`; read-only requests with it could read the
protocol-2 capability and required ownership columns.

## Decision

In `docker-compose.yml`, explicitly set only `execution-agent`'s `SUPABASE_KEY`
from `${INTRADAY_SUPABASE_KEY:?...}`. This overrides both shared environment
files for that container without changing the host's ordinary key or the
dashboard, observer, shadow worker, calibration worker and reporter bindings.
The existing Python client remains unchanged. This is a server-side credential
mapping, not a new secret, schema migration or trading-rule change.

Missing or empty private-key input fails Compose configuration before the
deployment helper changes containers. Nonempty input is not proof of privilege
or project identity: the existing worker's database checks remain authoritative.
An unresolved `@bws` sentinel is not a usable credential. The operator must supply
the resolved same-project service-role value in the host `.env`, including when
research uses local PostgreSQL. There is no fallback to the ordinary key.

Do not grant manual-table access to `anon`, expose credentials to the browser,
or replace the shared ordinary key across all services. Do not automatically
render the entire `.env`: that would overwrite unrelated host settings. Recreate
the executor to load the mapping while retaining its control volume and the
gateway session. This patch does not change production credentials or deploy.

## Consequences

All Supabase clients inside the executor, including its operational diagnostics,
now use the private credential. This deliberately narrows the independent-key
diagnostic guarantee recorded in
`decisions/2026-10-03_independent-research-diagnostics.md` for this container only;
other services and the cloud watchdog retain their existing key selection.
The private key has project-wide service-role authority, not grants limited to
manual trading. Reusing the existing server secret avoids inventing another
credential but requires keeping it within trusted backend configuration.

Tests exercise actual Compose configuration without a Docker daemon: private-key
precedence over the shared files, unchanged other-service keys, and rejection of
missing/empty input. A successful configuration does not prove a usable broker
cash snapshot; the worker must still pass ownership and broker checks.

See `docs/manual_trading.md` for activation and `docs/configuration.md` for the
current credential contract.
