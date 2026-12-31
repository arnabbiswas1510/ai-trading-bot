import React, { useEffect, useRef, useState } from 'react';
import { activeOrderStates, createManualOrdersSession, gatewayToggle, holdingPerformance, orderLabel, purchaseBlocked, validatePurchase } from '../lib/manualOrders';

const dollars = cents => (cents / 100).toLocaleString('en-US', { style: 'currency', currency: 'USD' });
const amount = value => value === null ? '—' : dollars(value * 100);
const field = { display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 16 };
const warning = { color: 'var(--danger, #ef4444)' };
const policyName = value => value === 'BOT' ? 'Bot-managed: automatic exits' :
  value === 'MANUAL' ? 'Manually managed: no automatic exits' : 'Legacy policy — inspect the holding';

export default function ManualOrders() {
  const [view, setView] = useState({ data: null, error: '', checking: true });
  const [tab, setTab] = useState('BUY');
  const [ticker, setTicker] = useState('');
  const [allocation, setAllocation] = useState('');
  const [remaining, setRemaining] = useState(false);
  const [quantity, setQuantity] = useState('');
  const [acknowledged, setAcknowledged] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [now, setNow] = useState(Date.now() / 1000);
  const session = useRef(null);
  const requestId = useRef(null);
  const inFlight = useRef(false);
  const gatewayRequest = useRef(null);

  useEffect(() => {
    const client = createManualOrdersSession(setView);
    session.current = client;
    client.refresh();
    const poll = setInterval(() => { if (!inFlight.current) client.refresh(); }, 5000);
    const clock = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => { client.dispose(); clearInterval(poll); clearInterval(clock); };
  }, []);

  async function action(fn) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try { await fn(); await session.current.refresh(); }
    catch (err) { setError(`${err.message} Wait for status to update before retrying; a lost response does not prove an order failed.`); }
    finally { inFlight.current = false; setBusy(false); }
  }

  const data = view.data;
  const gateway = gatewayToggle(data);
  const blocked = purchaseBlocked(data, now);
  const stale = !data?.ready || !data?.agent_seen || now < data.agent_seen || now - data.agent_seen > 90;
  const cash = data?.cash;
  const cashFresh = cash?.available_cents != null && !cash.error && now - cash.as_of <= 90 && now >= cash.as_of && !stale;
  const selected = data?.holdings.find(p => p.ticker === ticker);
  const visible = data?.orders.filter((o, i) => i === 0 || activeOrderStates.has(o.state) ||
    (o.protocol === 2 && o.order_id != null && !o.booked)) || [];
  function change(setter, value) { setter(value); requestId.current = null; }

  async function toggleGateway(retry = false) {
    if (gateway.blocked || inFlight.current) return;
    const connected = retry ? data.gateway.desired_connected : !data.gateway.desired_connected;
    const message = connected ?
      'Connect IBKR? Log out of your personal IBKR trading session first. Bot monitoring and any already-enabled automated trading will resume after reconciliation. Login approval may be required.' :
      'Disconnect IBKR to use your personal trading login? Bot monitoring, automatic exits and manual-page orders will pause. Existing broker orders will NOT be cancelled and may still fill. IBKR will reconnect automatically at the scheduled 6:00 a.m. New York restart, or when you press Connect.';
    if (!window.confirm(message)) return;
    const key = `${connected}:${data.gateway.revision}`;
    if (gatewayRequest.current?.key !== key) {
      gatewayRequest.current = { key, id: crypto.randomUUID() };
    }
    await action(async () => {
      await session.current.command('/gateway', {
        connected, revision: data.gateway.revision, request_id: gatewayRequest.current.id,
        acknowledgement: connected ? 'CONNECT IBKR' : 'DISCONNECT IBKR AND PAUSE MONITORING',
      });
      gatewayRequest.current = null;
    });
  }

  async function preview(event) {
    event.preventDefault();
    if (blocked) return;
    if (tab === 'BUY') {
      const errors = validatePurchase(ticker, allocation, remaining);
      if (Object.keys(errors).length) { setError(Object.values(errors).join(' ')); return; }
      if (!cashFresh) { setError('Fresh available cash is required before reviewing a purchase.'); return; }
    } else if (!selected || !/^[1-9][0-9]*$/.test(quantity) || Number(quantity) > selected.available_to_sell) {
      setError('Select a holding and a whole-share quantity no greater than its available shares.'); return;
    }
    await action(async () => {
      if (!requestId.current) requestId.current = crypto.randomUUID();
      await session.current.command('', {
        request_id: requestId.current, ticker: ticker.trim(), action: tab,
        ...(tab === 'BUY' ? { allocation: remaining ? null : allocation, remaining } : { quantity: Number(quantity) }),
      });
      requestId.current = null;
      setAcknowledged('');
    });
  }

  function orderCard(order) {
    const plan = order.plan;
    const sale = order.action === 'SELL';
    const expired = plan && now > plan.expires;
    return <article key={order.id} style={{ borderTop: '1px solid var(--border-color)', padding: '20px 0' }}>
      <h3>{order.action} {order.ticker} — {orderLabel(order.state)}</h3>
      <p>{order.detail}</p>
      {plan && <>
        <p><strong>{plan.shares} whole shares · {sale ? 'minimum sale limit' : 'maximum purchase limit'} {dollars(plan.limit_cents)} / share</strong><br />
          Account ending {plan.account_hint} · {policyName(plan.management_policy)}</p>
        {sale ? <>
          <p>Estimated gross proceeds at the limit: {dollars(plan.estimated_proceeds_cents)}.
            Broker fee estimate: {dollars(plan.fee_buffer_cents)}. Actual proceeds depend on fills and fees;
            sale proceeds are not immediately available for another purchase.</p>
          <p>Entry origin: {plan.entry_origin || 'unknown external holding'}. This sale is recorded as manually placed.</p>
          <p>{plan.protection.length ? `${plan.protection.length} identified bot protective order(s) will be cancelled and checked before selling.
            Any bot-managed remainder receives replacement protection; cancellation can race a broker fill.` :
            'No identified protective orders will be cancelled.'}</p>
          {!plan.position && <p>Acquisition history is unknown. Actual sale fills are audited, but no invented entry date or realized profit is recorded.</p>}
        </> : <p>Maximum reserved: {dollars(plan.reserved_cents)}, including {dollars(plan.fee_buffer_cents)} fee/cash allowance.
          Allocation cap: {dollars(plan.budget_cents)}. Management stays fixed for this purchase even if the mode changes later.</p>}
        <p>Preview expires {new Date(plan.expires * 1000).toLocaleTimeString()}.</p>
      </>}
      {order.state === 'preview' && <>
        <label style={{ display: 'block', margin: '16px 0' }}>
          <input type="checkbox" checked={acknowledged === order.id}
            onChange={event => setAcknowledged(event.target.checked ? order.id : '')} />
          I checked the account, symbol, shares, limit and management.
          {sale ? ' I authorize this sale and cancellation/replacement of the listed bot protection only.' :
            plan.management_policy === 'BOT' ? ' I authorize automatic exits on this purchase.' :
              ' I accept that this purchase has NO automatic exit protection.'}
        </label>
        <button className="btn btn-primary" disabled={busy || stale || expired || acknowledged !== order.id || data.automation_locked}
          onClick={() => {
            if (!window.confirm(`Submit a REAL ${order.action} of ${plan.shares} ${order.ticker} shares at limit ${dollars(plan.limit_cents)}?`)) return;
            action(() => session.current.command(`/${order.id}/confirm`, {
              acknowledgement: sale ? 'SELL AND REPLACE LISTED BOT PROTECTION' :
                plan.management_policy === 'BOT' ? 'BUY WITH AUTOMATIC EXITS' : 'BUY WITHOUT AUTOMATIC EXITS',
            }));
          }}>Confirm real {sale ? 'sale' : 'purchase'}</button>
        {expired && <p>Expired. Discard and review a new order.</p>}
      </>}
      {['quote_requested', 'preview', 'confirmed'].includes(order.state) &&
        <button className="btn btn-secondary" disabled={busy} onClick={() => action(() => session.current.command(`/${order.id}/discard`, {}))}>Discard if not submitted</button>}
      <p>Confirmed fills: {order.filled} shares{order.avg_price ? ` at average $${order.avg_price.toFixed(4)}` : ''}.
        {order.state === 'cancelled' && ' Only the unfilled remainder was cancelled; the filled shares were traded.'}</p>
      {order.protocol === 2 && order.order_id != null && !order.booked && <p role="alert" style={warning}>
        Broker outcome, accounting or protection recovery is not complete. Check status and IBKR; do not submit a replacement order.
      </p>}
      <details><summary>Request identifier</summary>{order.id}</details>
    </article>;
  }

  return <main style={{ maxWidth: 1050, margin: '0 auto', padding: '32px 20px' }}>
    <header className="header-actions" style={{ gap: 16, flexWrap: 'wrap' }}>
      <div className="title-area"><h1>Manual trading</h1><p>Real account · stocks and ETFs</p></div>
      <a className="btn btn-secondary" href="/" style={{ textDecoration: 'none' }}>Back to dashboard</a>
    </header>
    <section className="card" style={{ padding: 24 }}>
      {(error || view.error) && <p role="alert" style={warning}>{error || view.error}</p>}
      {view.checking && <p>Loading account status…</p>}
      <section aria-label="IBKR connection" style={{ marginBottom: 24 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 16, flexWrap: 'wrap' }}>
          <strong>IBKR · {gateway.state}</strong>
          <button className="btn btn-secondary" disabled={busy || gateway.blocked} onClick={() => toggleGateway()}>
            {gateway.label}
          </button>
          {data?.gateway?.phase === 'ERROR' && <button className="btn btn-secondary" disabled={busy || gateway.blocked}
            onClick={() => toggleGateway(true)}>Retry {data.gateway.desired_connected ? 'connection' : 'disconnect'}</button>}
        </div>
        {['ERROR', 'UNAVAILABLE'].includes(data?.gateway?.phase) && <p role="status" style={{ color: 'var(--text-secondary)', marginTop: 8 }}>
          {data?.gateway?.detail || 'Waiting for gateway controller status.'}
        </p>}
        {data?.gateway?.warning && <p role="alert" style={warning}>{data.gateway.warning}</p>}
        {data?.gateway?.desired_connected === false && <p style={{ color: 'var(--text-secondary)', marginTop: 8 }}>
          Reconnects at 6 a.m. ET
        </p>}
        {data?.gateway?.desired_connected && gateway.blocked && data.orders.some(order =>
          activeOrderStates.has(order.state) || (order.protocol === 2 && order.order_id != null && !order.booked)) &&
          <p style={warning}>Finish or discard the current order before disconnecting.</p>}
      </section>
      <div role="tablist" aria-label="Order action" style={{ display: 'flex', gap: 12, marginBottom: 24 }}>
        {['BUY', 'SELL'].map(value => <button key={value} role="tab" aria-selected={tab === value}
          className={`btn ${tab === value ? 'btn-primary' : 'btn-secondary'}`}
          disabled={busy} onClick={() => { change(setTab, value); change(setTicker, ''); setAcknowledged(''); setError(''); }}>
          {value === 'BUY' ? 'Buy' : 'Sell'}</button>)}
      </div>
      {tab === 'BUY' && <aside aria-label="Available cash" style={{ marginBottom: 24 }}>
        <h2 style={{ fontSize: '0.9rem', color: 'var(--text-secondary)' }}>Available cash</h2>
        <strong style={{ fontSize: cashFresh ? '1.8rem' : '1rem', fontFamily: 'var(--font-display)' }}>
          {cashFresh ? dollars(cash.available_cents) : 'Unavailable — awaiting a fresh broker snapshot'}
        </strong>
        {cash?.error && <p role="alert">{cash.error}</p>}
      </aside>}
      <form noValidate onSubmit={preview}>
        {tab === 'BUY' ? <>
          <label style={field}>Symbol<input className="form-control" value={ticker} maxLength={15} disabled={busy || Boolean(blocked)}
            placeholder="Stock or ETF symbol" onChange={event => change(setTicker, event.target.value.toUpperCase())} /></label>
          <label style={field}>Amount (USD)<input className="form-control" inputMode="decimal" value={allocation} disabled={remaining || busy || Boolean(blocked)}
            placeholder="Maximum dollars including fee allowance" onChange={event => change(setAllocation, event.target.value)} /></label>
          <label style={{ display: 'block', marginBottom: 16 }}><input type="checkbox" checked={remaining} disabled={busy || Boolean(blocked)}
            onChange={event => change(setRemaining, event.target.checked)} />Use remaining available cash</label>
        </> : <>
          <label style={field}>Account holding<select className="form-control" value={ticker} disabled={busy || Boolean(blocked)}
            onChange={event => { change(setTicker, event.target.value); setQuantity(''); }}>
            <option value="">Choose a holding</option>
            {data?.holdings.map(p => <option key={p.ticker} value={p.ticker}>{p.ticker} — {p.shares} held, {p.available_to_sell} available</option>)}
          </select></label>
          {selected && <p>{selected.entry_origin} · {policyName(selected.management)}. {selected.sell_blocked_reason}</p>}
          <label style={field}>Whole shares to sell<input className="form-control" inputMode="numeric" value={quantity}
            disabled={busy || Boolean(blocked)} onChange={event => change(setQuantity, event.target.value)} /></label>
          <button className="btn btn-secondary" type="button" disabled={busy || Boolean(blocked) || !selected?.available_to_sell}
            onClick={() => change(setQuantity, String(selected.available_to_sell))}>Sell all available shares</button>
        </>}
        <button className="btn btn-primary" disabled={busy || Boolean(blocked) || (tab === 'BUY' && !cashFresh)}>Review {tab === 'BUY' ? 'purchase' : 'sale'}</button>
        {blocked && <p role="alert" style={warning}>{blocked}</p>}
      </form>
      {visible.map(orderCard)}
      <h2 style={{ marginTop: 32 }}>Holdings</h2>
      <div className="table-container"><table aria-label="Account holdings">
        <thead><tr><th>Ticker</th><th>Shares</th><th>Buy Price</th><th>Current Price</th><th>Market Value</th><th>Profit/Loss ($)</th><th>Return (%)</th></tr></thead>
        <tbody>{data?.holdings.map(p => {
          const performance = holdingPerformance(p);
          const syncedAt = Date.parse(p.ibkr_synced_at);
          const markStale = stale || !Number.isFinite(syncedAt) || now * 1000 < syncedAt || now * 1000 - syncedAt > 90000;
          const lastKnown = p.price_status === 'LAST_KNOWN' || markStale;
          const source = performance.price === null ? 'No broker quote' : `IBKR${lastKnown ? ' · last known' : ''}${p.valuation_estimated ? ' · estimate' : ''}`;
          return <tr key={p.ticker}>
            <td>
              <details>
                <summary style={{ cursor: 'pointer', fontWeight: 700, fontFamily: 'var(--font-display)', color: performance.color }}>{p.ticker}</summary>
                <div style={{ fontSize: '0.75rem', color: 'var(--text-secondary)', marginTop: 8 }}>
                  <p>{policyName(p.management)}</p>
                  <p>Entry origin: {p.entry_origin || 'Unknown'}</p>
                  <p>{p.available_to_sell} available to sell</p>
                  {p.sell_blocked_reason && <p style={warning}>{p.sell_blocked_reason}</p>}
                </div>
              </details>
            </td>
            <td>{p.shares}</td>
            <td>{amount(performance.buyPrice)}</td>
            <td style={{ color: performance.color }}>
              {amount(performance.price)}
              <div style={{ fontSize: '0.68rem', color: lastKnown ? 'var(--color-warn)' : 'var(--text-muted)' }}
                title={Number.isFinite(syncedAt) ? `Broker snapshot: ${new Date(syncedAt).toLocaleString()}` : 'Broker timestamp unavailable'}>
                {source}
              </div>
            </td>
            <td style={{ fontWeight: 600 }}>{amount(performance.value)}</td>
            <td style={{ fontWeight: 600, color: performance.color }} title="Unrealized gain or loss since purchase">
              {performance.pnl > 0 ? '+' : ''}{amount(performance.pnl)}
            </td>
            <td style={{ fontWeight: 600, color: performance.color }} title="Unrealized gain or loss divided by purchase cost">
              {performance.percent === null ? '—' : `${performance.percent > 0 ? '+' : ''}${performance.percent.toFixed(2)}%`}
            </td>
          </tr>;
        })}
          {data && data.holdings.length === 0 && <tr><td colSpan={7} style={{ textAlign: 'center', color: 'var(--text-muted)' }}>No holdings</td></tr>}
        </tbody>
      </table></div>
      <details style={{ marginTop: 24 }}><summary>Order history and execution details</summary>
        <p>Whole shares, regular market hours, immediate-or-cancel limit orders. Partial or zero fills are possible.
          Cash and inventory are rechecked before execution. Unknown outcomes are never automatically resubmitted.</p>
        <p>Executor: {data?.agent_detail || 'Unavailable'}{stale && ' — stale or not ready'}.</p>
        {data?.orders.filter(o => !visible.includes(o)).map(orderCard)}
      </details>
    </section>
  </main>;
}
