import React, { useEffect, useRef, useState } from 'react';
import { activeOrderStates, createManualOrdersSession, orderLabel, purchaseBlocked, validatePurchase } from '../lib/manualOrders';

const dollars = cents => (cents / 100).toLocaleString('en-US', { style: 'currency', currency: 'USD' });
const field = { display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 12 };
const warning = { color: 'var(--danger, #ef4444)' };

export default function ManualOrders() {
  const [view, setView] = useState({ access: null, data: null, error: '', checking: true });
  const [password, setPassword] = useState('');
  const [wantLive, setWantLive] = useState(false);
  const [ticker, setTicker] = useState('');
  const [allocation, setAllocation] = useState('');
  const [remaining, setRemaining] = useState(false);
  const [touched, setTouched] = useState({});
  const [acknowledged, setAcknowledged] = useState('');
  const [modeAck, setModeAck] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(Date.now() / 1000);
  const session = useRef(null);
  const requestId = useRef(null);
  const inFlight = useRef(false);

  useEffect(() => {
    const client = createManualOrdersSession(setView);
    session.current = client;
    client.refresh();
    const poll = setInterval(() => { if (!inFlight.current) client.refresh(); }, 5000);
    const clock = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => { client.dispose(); clearInterval(poll); clearInterval(clock); };
  }, []);

  useEffect(() => {
    setPassword('');
    setWantLive(false);
    setAcknowledged('');
    setModeAck('');
  }, [view.access?.mode, view.access?.revision]);

  async function action(fn, refreshAfter = true) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try { await fn(); if (refreshAfter) await session.current.refresh(); }
    catch (err) {
      setError(`${err.message}${[401, 403, 429, 503].includes(err.status) ? '' :
        ' Refresh status before retrying; a lost response does not mean an order failed.'}`);
    } finally { inFlight.current = false; setBusy(false); }
  }

  const { access, data } = view;
  const live = (data?.mode.mode || access?.mode) === 'LIVE';
  const active = data?.orders.some(order => activeOrderStates.has(order.state));
  const stale = !data?.ready || !data?.agent_seen || now - data.agent_seen > 90;
  const blocked = purchaseBlocked(data, now);
  const errors = validatePurchase(ticker, allocation, remaining);
  const locked = !data && access?.password_required && !session.current?.unlocked;
  const visibleOrders = data?.orders.filter((order, index) => index === 0 || activeOrderStates.has(order.state)) || [];
  const changes = data?.transitions.filter((change, index) => index === 0 ||
    ['quote_requested', 'preview', 'confirmed', 'applying', 'blocked'].includes(change.state)) || [];
  const modeBusy = data?.transitions.some(change => ['confirmed', 'applying'].includes(change.state));

  function previewMode(target) {
    return session.current.command('/mode/preview', { request_id: crypto.randomUUID(), target });
  }

  function passwordForm(forTakeover = false) {
    return <form onSubmit={event => {
      event.preventDefault();
      const submitted = password;
      setPassword('');
      action(async () => {
        if (await session.current.unlock(submitted)) {
          setWantLive(false);
          if (forTakeover) await previewMode('LIVE');
        }
      });
    }}>
      <h3>{forTakeover ? 'Unlock LIVE management' : 'Unlock Manual purchases'}</h3>
      <p>{access?.transition_pending ? 'A management change is pending. The LIVE password is required until CALIBRATING completes safely.' :
        'The LIVE password is required to view and manage this screen.'}</p>
      {access?.password_configured === false ? <p role="alert" style={warning}>
        LIVE is locked. Set MANUAL_ORDER_PASSWORD privately in the server configuration; no password is supplied by this patch.
      </p> : <>
        <label style={field}>LIVE password
          <input type="password" autoComplete="off" value={password} disabled={busy}
            onChange={event => setPassword(event.target.value)} />
        </label>
        <button className="btn-primary" disabled={busy || !password}>
          {forTakeover ? 'Unlock and review LIVE scope' : 'Unlock'}
        </button>
      </>}
      {forTakeover && <button type="button" disabled={busy} onClick={() => { setPassword(''); setWantLive(false); }}>Cancel</button>}
    </form>;
  }

  function orderCard(order) {
    const expired = order.plan && now > order.plan.expires;
    const confirmReason = data?.automation_locked ? 'Finish the management change first.' :
      data?.automated_entries_enabled ? 'Turn automated buying OFF first.' :
        stale ? 'Wait for a ready execution-agent update.' : expired ? 'Preview expired. Discard it and review a new order.' :
          acknowledged !== order.id ? 'Check the account and order acknowledgement to confirm.' : '';
    return <article key={order.id} style={{ borderTop: '1px solid var(--border-color)', padding: '16px 0' }}>
      <h3>{order.ticker} — {orderLabel(order.state)}</h3>
      {order.detail && <p>{order.detail}</p>}
      {order.plan && <>
        <p><strong>{order.plan.shares} whole shares · maximum reserved {dollars(order.plan.reserved_cents)}</strong><br />
          Account ending {order.plan.account_hint} · limit {dollars(order.plan.limit_cents)} / share<br />
          Management: {order.plan.mode}{order.plan.mode === 'CALIBRATING' ? ' — no automatic exits' : ' — automatic exits after protection is confirmed'}
        </p>
        <details><summary>Cost and quote details</summary>
          <p>Maximum principal {dollars(order.plan.shares * order.plan.limit_cents)};
            fee/cash allowance {dollars(order.plan.fee_buffer_cents)}.
            Allocation cap {dollars(order.plan.budget_cents)}.
            Preview expires {new Date(order.plan.expires * 1000).toLocaleTimeString()}.</p>
        </details>
      </>}
      {order.state === 'preview' && <>
        <label style={{ display: 'block', margin: '12px 0' }}>
          <input type="checkbox" checked={acknowledged === order.id}
            onChange={event => setAcknowledged(event.target.checked ? order.id : '')} />
          I checked this account, symbol, shares and dollar limit.
          {live ? ' I authorize automatic exits after broker-confirmed protection.' : ' I accept NO automatic exit protection.'}
        </label>
        <button className="btn-primary" disabled={busy || Boolean(confirmReason)}
          onClick={() => {
            if (!window.confirm(`Submit a REAL BUY for ${order.plan.shares} ${order.ticker} shares at a limit of ${dollars(order.plan.limit_cents)}? Management: ${order.plan.mode}.`)) return;
            action(() => session.current.command(`/${order.id}/confirm`, {
              acknowledgement: live ? 'BUY WITH AUTOMATIC EXITS' : 'BUY WITHOUT AUTOMATIC EXITS',
            }));
          }}>Confirm real purchase</button>
        {confirmReason && <p>{confirmReason}</p>}
      </>}
      {['quote_requested', 'preview', 'confirmed'].includes(order.state) &&
        <button disabled={busy} onClick={() => action(() => session.current.command(`/${order.id}/discard`, {}))}>Discard if not submitted</button>}
      <p>Confirmed fills: {order.filled} shares{order.avg_price ? ` at average $${order.avg_price.toFixed(4)}` : ''}.
        {order.state === 'cancelled' && ' Only the unfilled remainder was cancelled; any filled shares remain yours.'}</p>
      {['unknown', 'working', 'partial', 'submitting'].includes(order.state) && <p role="alert" style={warning}>
        Execution is unresolved. Check IBKR before doing anything else; do not place a replacement order.
        Cancel in IBKR if necessary. This page never cancels unrelated orders.
      </p>}
      <details><summary>Request details</summary><p>{order.id}</p></details>
    </article>;
  }

  return <section className="card" style={{ padding: 24 }}>
    <h2>Manual purchases</h2>
    <p role="note" style={{ ...warning, fontWeight: 600 }}>
      Real money. CALIBRATING: you manage these holdings, with no automatic exits.
      LIVE: the bot can protect and sell them automatically.
    </p>
    <p>Position management: <strong>{access?.mode || 'Checking…'}</strong>
      {access?.transition_pending && ' — change pending, not completed'}</p>
    {(error || view.error) && <p role="alert" style={warning}>{error || view.error}</p>}
    {view.checking && <p>Loading current mode and order status…</p>}
    {locked && passwordForm()}
    {!data && !locked && !view.checking && <button disabled={busy} onClick={() => action(() => session.current.refresh(), false)}>Retry status</button>}
    {data && <>
      <div style={{ display: 'flex', gap: 12, marginBottom: 16 }}>
        <button disabled={busy} onClick={() => action(() => session.current.refresh(), false)}>Refresh status</button>
        {session.current?.unlocked && <button disabled={busy} onClick={() => {
          session.current.lock(); setPassword(''); setWantLive(false); setError('');
          setAcknowledged(''); setModeAck('');
        }}>Lock LIVE access</button>}
      </div>
      {data.automation_locked && <p role="alert" style={warning}>
        Management change incomplete. Bot actions on UI holdings are frozen; some protection may still be live or already filled.
        Review “Manage position mode” below and check IBKR.
      </p>}
      <form noValidate onSubmit={event => {
        event.preventDefault();
        setTouched({ ticker: true, allocation: true });
        if (Object.keys(errors).length || blocked) return;
        action(async () => {
          if (!requestId.current) requestId.current = crypto.randomUUID();
          await session.current.command('', { request_id: requestId.current, ticker: ticker.trim(),
            allocation: remaining ? null : allocation, remaining });
          requestId.current = null;
          setAcknowledged('');
        });
      }}>
        <label style={field}>Symbol
          <input value={ticker} maxLength={15} disabled={busy || active}
            placeholder="Stock or ETF symbol" aria-invalid={Boolean(touched.ticker && errors.ticker)}
            aria-describedby={touched.ticker && errors.ticker ? 'manual-symbol-error' : undefined}
            onBlur={() => setTouched(previous => ({ ...previous, ticker: true }))}
            onChange={event => { setTicker(event.target.value.toUpperCase()); requestId.current = null; }} />
        </label>
        {touched.ticker && errors.ticker && <p id="manual-symbol-error" style={warning}>{errors.ticker}</p>}
        <label style={field}>Amount (USD)
          <input inputMode="decimal" value={allocation} disabled={remaining || busy || active}
            placeholder="Maximum dollars, including fee allowance" aria-invalid={Boolean(touched.allocation && errors.allocation)}
            aria-describedby={touched.allocation && errors.allocation ? 'manual-amount-error' : undefined}
            onBlur={() => setTouched(previous => ({ ...previous, allocation: true }))}
            onChange={event => { setAllocation(event.target.value); requestId.current = null; }} />
        </label>
        {touched.allocation && errors.allocation && <p id="manual-amount-error" style={warning}>{errors.allocation}</p>}
        <label style={{ display: 'block', marginBottom: 16 }}>
          <input type="checkbox" checked={remaining} disabled={busy || active}
            onChange={event => { setRemaining(event.target.checked); requestId.current = null; }} />
          Use remaining available cash for this symbol (SPY or your chosen stock/ETF)
        </label>
        <button className="btn-primary" disabled={busy || Boolean(blocked)}>Review order</button>
        <p>{busy ? 'Waiting for the server…' : blocked || 'Ready. Review gets a quote; only your next confirmation can buy.'}</p>
      </form>
      {visibleOrders.map(orderCard)}
      <details style={{ marginTop: 16 }}><summary>Order history and execution details</summary>
        <p>One order at a time, whole shares only. IOC (immediate-or-cancel) limit orders may fill partly or not at all.
          Remaining cash is conservative settled cash after reservations and a fee buffer, not the displayed account balance.
          Live quotes, available cash and the account are checked again before submission.</p>
        <p>Execution agent: {data.agent_detail}{stale && ' — unavailable or stale'}</p>
        {data.orders.filter(order => !visibleOrders.includes(order)).map(orderCard)}
      </details>

      <details style={{ marginTop: 24 }}><summary>Manage position mode</summary>
        <p>Separate from the research calibration engine and automated-buy permission. Neither completing calibration
          nor changing mode enables buying. Manual purchases require automated buying OFF.</p>
        <p>LIVE also takes over existing UI holdings using actual acquisition age and fill cost; automatic sales can follow immediately.
          Returning to CALIBRATING cancels only the listed, identified bot protective orders. You then manage these holdings yourself.</p>
        <button disabled={busy || stale || active || modeBusy} onClick={() => {
          if (!session.current.unlocked) { setWantLive(true); return; }
          action(() => previewMode('LIVE'));
        }}>Review LIVE takeover</button>
        <button disabled={busy || stale || active || modeBusy || (!live && !data.automation_locked)}
          onClick={() => action(() => previewMode('CALIBRATING'))}>Review return to CALIBRATING</button>
        {(stale || active || modeBusy) && <p>{modeBusy ? 'Wait for the current transition to finish.' :
          active ? 'Finish or reconcile the outstanding order first.' : 'Wait for a ready execution agent.'}</p>}
        {wantLive && passwordForm(true)}
        {changes.map(change => <article key={change.id}>
          <h3>{change.target} — {orderLabel(change.state)}</h3>
          <p role={change.state === 'rejected' ? 'alert' : undefined}>{change.detail}</p>
          <ul>{change.scope.map(position => <li key={position.ticker}>
            {position.ticker}: {position.shares} shares
            <ul>{position.orders.map(order => <li key={`${order.client}-${order.id}`}>
              Order {order.id}, client {order.client}: {order.action} {order.shares} {order.type}
              {' · '}{order.filled} already filled
              {' — '}{order.protective ? 'bot protection (cancel on CALIBRATING)' : 'NOT authorized for cancellation'}
            </li>)}</ul>
          </li>)}</ul>
          {change.state === 'preview' && <>
            <label><input type="checkbox" checked={modeAck === change.id}
              onChange={event => setModeAck(event.target.checked ? change.id : '')} />
              {change.target === 'LIVE' ? 'I authorize automatic exits for these UI holdings.' :
                'I authorize cancellation of the listed bot protection and accept manual-only management.'}
            </label>
            <button disabled={busy || stale || active || modeBusy || modeAck !== change.id || now > change.expires}
              onClick={() => {
                if (!window.confirm(change.target === 'LIVE' ? 'Authorize real bot protective orders and automatic sales?' :
                  'Cancel the listed bot protection? You will manage these holdings yourself.')) return;
                action(() => session.current.command(`/mode/${change.id}/confirm`, {
                  acknowledgement: change.target === 'LIVE' ? 'ENABLE AUTOMATIC EXITS' : 'CANCEL BOT PROTECTION',
                }));
              }}>Confirm management change</button>
            <p>{now > change.expires ? 'Scope expired. Review a new scope above.' :
              modeAck !== change.id ? 'Review the scope and check the acknowledgement before confirming.' : ''}</p>
          </>}
          {change.state === 'blocked' && <p role="alert" style={warning}>
            Not complete. Some stops may still be live or already filled. Check IBKR, then review and confirm a fresh scope.
          </p>}
        </article>)}
      </details>

      <h3 style={{ marginTop: 24 }}>UI-purchased holdings</h3>
      <p>Broker snapshots, not executable quotes. Zero-share tickers retain their ownership record.</p>
      <div style={{ overflowX: 'auto' }}>
        <table><thead><tr><th>Symbol</th><th>Shares</th><th>Management</th><th>Market value</th><th>Unrealized P&amp;L</th><th>Source / as of</th></tr></thead>
          <tbody>{data.holdings.map(position => <tr key={position.ticker}>
            <td>{position.ticker}</td><td>{position.shares}</td><td>{position.management}</td>
            <td>{position.market_value == null ? 'Unavailable' : dollars(position.market_value * 100)}</td>
            <td>{position.unrealized_pnl == null ? 'Unavailable' : dollars(position.unrealized_pnl * 100)}</td>
            <td>{position.price_source} / {new Date(position.ibkr_synced_at).toLocaleString()}</td>
          </tr>)}</tbody>
        </table>
      </div>
    </>}
  </section>;
}
