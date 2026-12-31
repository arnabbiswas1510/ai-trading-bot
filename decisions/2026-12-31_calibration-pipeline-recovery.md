# Repair calibration inputs and gate deployment on the complete test suite

Date: 2026-12-31
Status: Accepted

> **2026-12-31 compatibility erratum (patch 138):** patch 137's local pass used
> Python 3.13 / pytest 9.1.1, not Actions' Python 3.10.22 / pytest 9.2.0. Do not
> cite that local result as CI compatibility. The Actions run failed 22 tests:
> two asynchronous timeout cases and a cascade from tests deleting forwarded
> module attributes during pytest cleanup. Handle both timeout exception types,
> patch the canonical module, and pin the two test gates to Python 3.10.22 and
> pytest 9.2.0. This corrects compatibility, not any trading or research rule.
> The full Actions gate still must pass before image publication/deployment.

## Context

Production screening last succeeded on December 10. Fifteen later attempts
failed their test gate and skipped fundamental, technical and AI screening.
The first December failure was a calibration test that assumed selected hash
offsets would cover particular candidates. Later failures included leaking test
replacements, invalid mock order identifiers and unclassified manual-trading
tables in the backup inventory.

The research journal independently showed no simulated cycles during November
after a blocked acquisition requiring manual recovery. The current December
source subsequently recorded 300 buy cycles across twelve sessions with no
candidate inputs. Worker liveness and elapsed evaluation sessions therefore did
not demonstrate useful trade evidence. The current market-gate experiment is
explicitly research-only; neither time passing nor a working worker approves
live deployment.

## Decision

Repair causes, not safety assertions. Scope notifier/account replacements to
their tests, support restoration of lazy-proxy attributes, and supply actual
integer broker IDs in test fixtures. Test numeric-candidate rotation by
exhaustively controlled offsets rather than assuming a finite sample of hashes
hits specific offsets. No candidate-generation or trading-rule code changes.
The observer's deployment test follows its current controller-managed restart
contract. Backend research imports work both as a package and as the web
entrypoint, without depending on another test having modified the import path.

Require the complete Python 3.10 test gate before publishing application images,
using the same dependencies, command and offline environment as daily screening.
Keep the screener's gate intact: do not skip failures to generate trading inputs.
The image build cannot silently ship a change that fails the scheduled test
suite.

Classify the three manual-trading recovery tables as retained trading state,
bringing required weekly backup coverage from 13 to 16 tables:
`manual_order_audit` ordered by `request_id`, `manual_order_schema` by `id`,
and `manual_position_ownership` by `ticker`. Research exclusions remain.
The backup wrapper resolves the existing private `INTRADAY_SUPABASE_KEY` and
passes it only as the exporter child's `SUPABASE_KEY`; ordinary-key fallback is
forbidden. Missing private credentials or required-table access remains fatal.
No new credential, table migration or broader database grant is required.

Expose opportunity coverage separately from session counts. A prospective
training window with neither candidate inputs nor starting holdings waits for
usable inputs instead of launching a meaningless search. Starting holdings can
still support exit research without new entries. Malformed evidence is an
error, never interpreted as an empty dataset.

For an already-frozen evaluation, retain the original dates, every observed
session and its real modeled results. Do not discard empty sessions, extend the
window, reset its portfolio or select a new candidate based on interim results.
Record diagnostic activity outside the frozen strategy artifact, report
`waiting_for_data` when the window has no opportunities, and issue deduplicated
research notifications. Old campaigns can receive a health diagnosis without
rewriting their frozen artifact. Final eligibility and completion rules remain.

The replay engine, source-run configuration and automatic search/risk
fingerprints are not changed by these repairs. They do not require invalidating
the existing research run or silently resuming a deferred experiment.

## What waiting does and does not establish

The existing five training sessions select a candidate; the ten later sessions
test it unchanged on information unavailable at selection. They are a defense
against fitting yesterday's noise, not a guarantee of profit or a deadline to
enable trading. The existing completed-position, positive-profit and risk
requirements still apply. No observed result is deployed automatically.

Pipeline recovery and strategy qualification are separate outcomes. Deployment
must be followed by a successful complete screening run and confirmation that
fresh, genuinely dated inputs reach shadow evaluation. A legitimate zero-match
scan is not a feed failure but supplies no new entry opportunities. Missing
historical observations cannot be recovered using today's quotes.

No live orders, entry permission, management policy, risk threshold or historical
research data is changed by this patch. The production gateway's intentional
disconnect and scheduled morning reconnect remain independent.

See `docs/interactive_calibration.md`, `docs/backups.md`,
`docs/configuration.md` and `README.md` for operation and recovery.
