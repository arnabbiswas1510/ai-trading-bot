import React, { useEffect, useRef, useState } from 'react';

const dollars = cents => (cents / 100).toLocaleString('en-US', { style: 'currency', currency: 'USD' });
const activeStates = new Set(['quote_requested', 'preview', 'confirmed', 'submitting', 'working', 'partial', 'unknown']);

export default function ManualOrders() {
  const [token, setToken] = useState('');
  const [connected, setConnected] = useState(false);
  const [ticker, setTicker] = useState('');
  const [allocation, setAllocation] = useState('');
  const [remaining, setRemaining] = useState(false);
  const [acknowledged, setAcknowledged] = useState(false);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [modeAck, setModeAck] = useState('');
  const requestId = useRef(null);
  const inFlight = useRef(false);

  async function api(path = '', body) {
    const response = await fetch(`/api/manual-orders${path}`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      cache: 'no-store',
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Request rejected. Check inputs and refresh status.');
    return result;
  }

  async function refresh() {
    const result = await api();
    setData(result);
    setConnected(true);
    return result;
  }

  useEffect(() => {
    if (!connected) return undefined;
    let active = true;
    const timer = setInterval(() => {
      api().then(result => { if (active) setData(result); })
        .catch(err => { if (active) setError(`Status unavailable: ${err.message}. Do not assume an order failed.`); });
    }, 5000);
    return () => { active = false; clearInterval(timer); };
  }, [connected, token]);

  async function action(fn) {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try { await fn(); await refresh(); }
    catch (err) { setError(`${err.message} Refresh status before retrying; a lost response does not mean an order failed.`); }
    finally { inFlight.current = false; setBusy(false); }
  }

  const active = data?.orders.some(order => activeStates.has(order.state));
  const stale = !data?.ready || !data?.agent_seen || Date.now() / 1000 - data.agent_seen > 90;
  const live = data?.mode?.mode === 'LIVE';
  const field = { display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 12 };

  return <section className="card" style={{ padding: 24 }}>
    <h2>Manual purchases</h2>
    <p role="note" style={{ color: 'var(--danger, #ef4444)', fontWeight: 600 }}>
      Real money. CALIBRATING leaves UI purchases under your manual management.
      LIVE authorizes the bot to protect and automatically SELL these holdings, including existing UI purchases.
      Orders may lose money, fill partially, or fail. A pending transition is NOT completion.
    </p>
    <p>Position management mode is separate from the research calibration engine and the automated-buy
      permission. Neither calibration completion nor a mode switch enables buying. Manual purchases
      require automated buying OFF. Unmanaged UI holdings also block automated entries and occupy account slots.</p>
    <label style={field}>Separate manual-order operator token
      <input type="password" autoComplete="off" value={token} disabled={connected}
        onChange={event => setToken(event.target.value)} />
    </label>
    <button className="btn-primary" disabled={busy || !token}
      onClick={() => action(refresh)}>{connected ? 'Refresh status' : 'Unlock manual-order view'}</button>
    {connected && <button onClick={() => { setConnected(false); setToken(''); setData(null); }}>
      Lock view
    </button>}
    {error && <p role="alert" style={{ color: 'var(--danger, #ef4444)' }}>{error}</p>}
    {connected && <>
      <p>{data?.agent_detail} {stale && <strong>Agent status stale: submissions are unavailable.</strong>}</p>
      <h3>Position management: {data?.mode?.mode} (last completed mode)</h3>
      <p>LIVE → CALIBRATING first freezes new bot actions on UI holdings, then cancels only
        positively identified bot protective orders. Other holdings and unrelated orders stay untouched.
        No automatic protection remains after completion. LIVE takeover preserves actual acquisition age
        and fill cost; its high-water mark uses recorded observations, not an invented price history.
        Automatic exits can follow immediately after takeover. Review every ticker and order below.</p>
      {['CALIBRATING', 'LIVE'].map(target => <button key={target} disabled={busy || stale || active}
        onClick={() => action(() => api('/mode/preview', { request_id: crypto.randomUUID(), target }))}>
        Preview {target} scope — no broker actions
      </button>)}
      {data?.transitions?.map(change => <article key={change.id}>
        <h4>{change.target}: {change.state.toUpperCase()}</h4>
        <p>{change.detail}</p>
        <ul>{change.scope.map(position => <li key={position.ticker}>
          {position.ticker}: {position.shares} shares
          <ul>{position.orders.map(order => <li key={`${order.client}-${order.id}`}>
            Order {order.id}, client {order.client}: {order.action} {order.shares} {order.type}
            {' · '}{order.filled} already filled
            {' — '}{order.protective ? 'bot protective order (cancel on CALIBRATING)' : 'NOT authorized for cancellation'}
          </li>)}</ul>
        </li>)}</ul>
        {change.state === 'preview' && <>
          <label><input type="checkbox" checked={modeAck === change.id}
            onChange={event => setModeAck(event.target.checked ? change.id : '')} />
            {change.target === 'LIVE' ? 'I authorize automatic exits for these UI holdings.' :
              'I authorize cancellation of these bot protective orders and accept manual-only management.'}</label>
          <button disabled={busy || stale || modeAck !== change.id || Date.now() / 1000 > change.expires}
            onClick={() => {
              if (!window.confirm(change.target === 'LIVE' ? 'Authorize real bot protective orders and automatic sales?' :
                'Cancel the listed bot protection? You will manage these holdings yourself.')) return;
              action(() => api(`/mode/${change.id}/confirm`, {
                acknowledgement: change.target === 'LIVE' ? 'ENABLE AUTOMATIC EXITS' : 'CANCEL BOT PROTECTION',
              }));
            }}>Confirm management transition</button>
        </>}
        {change.state === 'blocked' && <p role="alert">New bot actions on UI holdings remain frozen.
          Some protective orders may still be live or may already have filled. Review IBKR, then request and
          explicitly confirm a fresh scope above. Do not treat this as successful cancellation.</p>}
      </article>)}
      <form onSubmit={event => {
        event.preventDefault();
        action(async () => {
          if (!requestId.current) requestId.current = crypto.randomUUID();
          await api('', { request_id: requestId.current, ticker, allocation: remaining ? null : allocation, remaining });
          requestId.current = null;
          setAcknowledged(false);
        });
      }}>
        <label style={field}>US stock / ETF ticker
          <input required value={ticker} maxLength={15} disabled={busy || active}
            onChange={event => { setTicker(event.target.value.toUpperCase()); requestId.current = null; }} />
        </label>
        <label style={field}>Maximum allocation in USD (includes commission allowance)
          <input inputMode="decimal" required={!remaining} disabled={remaining || busy || active}
            value={allocation} onChange={event => { setAllocation(event.target.value); requestId.current = null; }}
            placeholder="Dollar amount" pattern="[0-9]+(\.[0-9]{1,2})?" />
        </label>
        <label style={{ display: 'block', marginBottom: 16 }}>
          <input type="checkbox" checked={remaining} disabled={busy || active}
            onChange={event => { setRemaining(event.target.checked); requestId.current = null; }} />
          Use remaining conservative settled cash for this ticker (enter SPY or your chosen ticker)
        </label>
        <p>One order at a time; no basket is preapproved. Request an estimate, review it, then confirm.
          Whole shares only. Live quotes and broker fees must be available. IOC (immediate-or-cancel) limit
          orders fill immediately where available and cancel the remainder; partial or zero fills are possible.
          Remaining cash deducts prior reservations and a fee buffer;
          recent purchases may be counted twice conservatively until settlement is verified by time.</p>
        <button className="btn-primary" disabled={busy || active || stale}>Request preview — does not buy</button>
      </form>

      <h3>Order status</h3>
      {!data?.orders.length && <p>No manual requests.</p>}
      {data?.orders.map(order => <article key={order.id} style={{ borderTop: '1px solid var(--border-color)', padding: '16px 0' }}>
        <h4>{order.ticker} — {order.state.toUpperCase()}</h4>
        <p>Request {order.id} · {order.detail}</p>
        {order.plan && <p>
          Account ending {order.plan.account_hint}: {order.plan.shares} whole shares,
          limit {dollars(order.plan.limit_cents)} per share.
          Maximum principal {dollars(order.plan.shares * order.plan.limit_cents)};
          fee/cash allowance {dollars(order.plan.fee_buffer_cents)};
          total reserved {dollars(order.plan.reserved_cents)}.
          Allocation cap {dollars(order.plan.budget_cents)}.
          Preview expires {new Date(order.plan.expires * 1000).toLocaleTimeString()}.
        </p>}
        <p>Confirmed executions: {order.filled} shares{order.avg_price ? ` at average $${order.avg_price.toFixed(4)}` : ''}.
          A reservation is not a fill.</p>
        {order.state === 'preview' && <>
          <label><input type="checkbox" checked={acknowledged} onChange={event => setAcknowledged(event.target.checked)} />
            I reviewed this account, ticker, shares and dollar limit.
            {live ? ' I authorize automatic exits after broker-confirmed protection is installed.' :
              ' I accept NO automatic exit protection.'}</label>
          <button className="btn-primary" disabled={busy || stale || !acknowledged || Date.now() / 1000 > order.plan.expires}
            onClick={() => {
              if (!window.confirm(`Submit a REAL BUY for ${order.plan.shares} ${order.ticker} shares at a limit of ${dollars(order.plan.limit_cents)}? Management: ${order.plan.mode}.`)) return;
              action(() => api(`/${order.id}/confirm`, {
                acknowledgement: live ? 'BUY WITH AUTOMATIC EXITS' : 'BUY WITHOUT AUTOMATIC EXITS',
              }));
            }}>Confirm this real purchase</button>
        </>}
        {['quote_requested', 'preview', 'confirmed'].includes(order.state) &&
          <button disabled={busy} onClick={() => action(() => api(`/${order.id}/discard`, {}))}>Discard if not yet submitted</button>}
        {['unknown', 'working', 'partial', 'submitting'].includes(order.state) && <p>
          Manage cancellation in IBKR if necessary. This page never cancels unrelated orders.
          UNKNOWN means execution cannot be established; do not enter a replacement order.
        </p>}
      </article>)}
      <h3>UI-purchased holdings</h3>
      <p>Ownership persists even when shares are zero. Marks below are broker snapshots, not executable quotes.</p>
      <table><thead><tr><th>Ticker</th><th>Shares</th><th>Management</th><th>Market value</th><th>Unrealized P&amp;L</th><th>Source / as of</th></tr></thead>
        <tbody>{data?.holdings.map(position => <tr key={position.ticker}>
          <td>{position.ticker}</td><td>{position.shares}</td><td>{position.management}</td>
          <td>{position.market_value == null ? 'Unavailable' : dollars(position.market_value * 100)}</td>
          <td>{position.unrealized_pnl == null ? 'Unavailable' : dollars(position.unrealized_pnl * 100)}</td>
          <td>{position.price_source} / {new Date(position.ibkr_synced_at).toLocaleString()}</td>
        </tr>)}</tbody>
      </table>
    </>}
  </section>;
}
