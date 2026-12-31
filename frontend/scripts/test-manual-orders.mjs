import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { transformWithEsbuild } from 'vite';
import * as helpers from '../src/lib/manualOrders.js';

const source = readFileSync(new URL('../src/components/ManualOrders.jsx', import.meta.url), 'utf8');
const code = (await transformWithEsbuild(source.replace(/^import.*\n/gm, '')
  .replace('export default function', 'function'), 'ManualOrders.jsx',
  { loader: 'jsx', jsx: 'transform' })).code
  .replace(/\b(useState|useRef|useEffect)\(/g, 'React.$1(');
const makeComponent = hooks => new Function('React', ...Object.keys(helpers), `${code};return ManualOrders;`)(
  hooks, ...Object.values(helpers));
const initial = renderToStaticMarkup(React.createElement(makeComponent(React)));
assert.match(initial, /Manual trading/);
assert.match(initial, /Loading account status/);
assert.doesNotMatch(initial, /Both modes place REAL orders|Refresh status/);
assert.match(initial, /Unavailable — awaiting a fresh broker snapshot/);
assert.doesNotMatch(initial, /type="password"|Confirm real purchase/);
assert.doesNotMatch(source, /localStorage|sessionStorage/);

// Execute the actual entry-point branch; mounting App on /manual is a failure.
const mainSource = readFileSync(new URL('../src/main.jsx', import.meta.url), 'utf8');
const mainCode = (await transformWithEsbuild(mainSource.replace(/^import.*\n/gm, ''), 'main.jsx',
  { loader: 'jsx', jsx: 'transform' })).code;
for (const pathname of ['/manual', '/manual/', '/manual///', '/', '/manual-other']) {
  const standalone = /^\/manual\/*$/.test(pathname);
  let dashboardMounts = 0;
  let manualMounts = 0;
  let rendered;
  const App = () => {
    dashboardMounts++;
    assert.equal(standalone, false, 'Manual route must not mount App or run its dashboard effects');
    return React.createElement('span', null, 'dashboard root');
  };
  const ManualOrders = () => { manualMounts++; return React.createElement('span', null, 'manual root'); };
  new Function('React', 'ReactDOM', 'App', 'ManualOrders', 'window', 'document', mainCode)(
    React, { createRoot: () => ({ render: element => { rendered = renderToStaticMarkup(element); } }) },
    App, ManualOrders, { location: { pathname } }, { getElementById: () => ({}) });
  assert.equal(manualMounts, standalone ? 1 : 0);
  assert.equal(dashboardMounts, standalone ? 0 : 1);
  assert.match(rendered, standalone ? /manual root/ : /dashboard root/);
}

function snapshot(mode = 'CALIBRATING') {
  return {
    protocol: 2, orders: [], transitions: [], mode: { mode, revision: 0 },
    ready: true, agent_seen: Date.now() / 1000, agent_detail: 'Offline executor',
    gateway: { desired_connected: true, revision: 0, phase: 'CONNECTED', write_available: true, detail: 'Connected' },
    automated_entries_enabled: false, automation_locked: false,
    cash: { available_cents: 123456, as_of: Date.now() / 1000, source: 'IBKR settled cash', account_hint: '1234', error: '' },
    holdings: [
      { ticker: 'MANUAL', shares: 12, available_to_sell: 10, entry_origin: 'MANUAL', management: 'MANUAL',
        buy_price: 100, current_price: 110, market_value: 1320, unrealized_pnl: 120, price_source: 'IBKR', ibkr_synced_at: new Date().toISOString() },
      { ticker: 'BOT', shares: 8, available_to_sell: 8, entry_origin: 'BOT', management: 'BOT',
        buy_price: 100, current_price: 90, market_value: 720, unrealized_pnl: -80, price_source: 'IBKR', ibkr_synced_at: new Date().toISOString() },
      { ticker: 'EXTERNAL', shares: 5, available_to_sell: 5, entry_origin: 'EXTERNAL', management: 'MANUAL',
        buy_price: 100, current_price: 100, market_value: 500, unrealized_pnl: 0, price_source: 'IBKR', ibkr_synced_at: new Date().toISOString() },
      { ticker: 'BLOCKED', shares: 4, available_to_sell: 0, entry_origin: 'EXTERNAL', management: 'MANUAL',
        buy_price: 100, price_source: 'UNAVAILABLE', sell_blocked_reason: 'Unidentified broker order' },
    ],
  };
}

function fixture(mode) {
  const calls = [];
  const emissions = [];
  const data = snapshot(mode);
  let failure = 0;
  let detail = 'Broker operation busy.';
  let networkError = false;
  let malformedJson = false;
  const fetcher = async (url, options) => {
    calls.push({ url, options });
    if (networkError) throw new Error('Offline connection');
    return { ok: !failure, status: failure || 200, json: async () => {
      if (malformedJson) throw new Error('Invalid JSON response');
      return structuredClone(failure ? { detail } : data);
    } };
  };
  const client = helpers.createManualOrdersSession(value => emissions.push(value), fetcher);
  return {
    client, calls, emissions, data, fetcher, state: () => emissions.at(-1),
    fail: (status, message = detail) => { failure = status; detail = message; },
    disconnect: value => { networkError = value; }, invalidJson: value => { malformedJson = value; },
  };
}

for (const amount of ['', '0', '-1', 'Infinity', 'NaN', '1e3', '1.001', '1000000000', ' 5']) {
  assert.ok(helpers.validatePurchase('SPY', amount, false).allocation, amount);
}
assert.deepEqual(helpers.validatePurchase(' brk.b ', '123.45', false), {});
assert.deepEqual(helpers.validatePurchase('SPY', '', true), {});
assert.ok(helpers.validatePurchase('<BAD>', '10', false).ticker);

const gainHolding = snapshot().holdings[0];
assert.deepEqual(helpers.holdingPerformance(gainHolding), {
  buyPrice: 100, price: 110, value: 1320, pnl: 120, percent: 10, color: 'var(--color-up)',
});
assert.equal(helpers.holdingPerformance({ ...gainHolding, unrealized_pnl: 119 }).pnl, 119,
  'Use broker P&L rather than recomputing and changing the reported amount');
assert.equal(helpers.holdingPerformance(snapshot().holdings[1]).color, 'var(--color-down)');
assert.equal(helpers.holdingPerformance(snapshot().holdings[2]).color, 'var(--text-muted)');
for (const invalid of [null, undefined, NaN, Infinity, '120']) {
  const result = helpers.holdingPerformance({
    ...gainHolding, buy_price: invalid, current_price: invalid, market_value: invalid, unrealized_pnl: invalid,
  });
  assert.deepEqual(result, { buyPrice: null, price: null, value: null, pnl: null, percent: null, color: 'var(--text-muted)' });
}
for (const buy_price of [0, -1]) {
  const result = helpers.holdingPerformance({ ...gainHolding, buy_price });
  assert.equal(result.buyPrice, null);
  assert.equal(result.percent, null, 'Missing/invalid basis must not turn into a zero-percent return');
  assert.equal(result.pnl, 120, 'Broker-reported dollar P&L does not require a calculated percentage');
}
for (const shares of [null, 0, -1, Infinity]) {
  assert.equal(helpers.holdingPerformance({ ...gainHolding, shares }).percent, null);
}
assert.deepEqual(helpers.holdingPerformance({ ...gainHolding, price_source: 'UNAVAILABLE' }), {
  buyPrice: 100, price: null, value: null, pnl: null, percent: null, color: 'var(--text-muted)',
});

for (const mode of ['CALIBRATING', 'LIVE']) {
  const f = fixture(mode);
  await f.client.refresh();
  assert.equal(f.calls.length, 1, 'Mount requests status directly, without access/unlock preflight');
  assert.equal(f.state().data.mode.mode, mode);
  assert.equal(f.state().data.cash.available_cents, 123456);
  assert.equal(f.state().data.holdings.length, 4);
  assert.equal(f.state().checking, false);
  assert.equal(f.state().error, '');
  const command = { request_id: 'offline-uuid', ticker: 'SPY', action: 'BUY', allocation: '100.50', remaining: false };
  await f.client.command('', command);
  assert.equal(f.calls[1].options.method, 'POST');
  assert.deepEqual(JSON.parse(f.calls[1].options.body), command);
  assert.equal(f.calls[0].options.body, undefined);
  for (const { url, options } of f.calls) {
    assert.equal(url, '/api/manual-orders');
    assert.equal(options.headers['X-Manual-Orders'], '2');
    assert.equal(options.headers['Content-Type'], 'application/json');
    assert.equal(options.headers.Authorization, undefined);
    assert.equal(options.credentials, 'same-origin');
    assert.equal(options.cache, 'no-store');
  }
  assert.equal(helpers.purchaseBlocked(f.data), '');
  assert.equal(helpers.purchaseBlocked({ ...f.data, automated_entries_enabled: true }), '',
    'Automated buying permission is independent of manual trade access');
  for (const state of helpers.activeOrderStates) {
    assert.match(helpers.purchaseBlocked({ ...f.data, orders: [{ state }] }), /current request/);
  }
  for (const state of ['filled', 'cancelled']) {
    assert.match(helpers.purchaseBlocked({ ...f.data, orders: [{ protocol: 2, state, order_id: 7, booked: 0 }] }), /recovery/);
    assert.equal(helpers.purchaseBlocked({ ...f.data, orders: [{ protocol: 2, state, order_id: 7, booked: 1 }] }), '');
    assert.equal(helpers.purchaseBlocked({ ...f.data, orders: [{ protocol: 1, state, order_id: 7, booked: 0 }] }), '');
  }
  assert.match(helpers.purchaseBlocked({ ...f.data, automation_locked: true }), /management change/);
  assert.equal(helpers.purchaseBlocked({ ...f.data, ready: false }), 'Offline executor');
  assert.match(helpers.purchaseBlocked({ ...f.data, ready: false, agent_detail: '' }), /not ready/);
  assert.match(helpers.purchaseBlocked({ ...f.data, agent_seen: Date.now() / 1000 - 91 }), /stale/);
  assert.match(helpers.purchaseBlocked({ ...f.data, agent_seen: Date.now() / 1000 + 60 }), /stale/);
}
assert.match(helpers.purchaseBlocked(null), /Waiting/);
assert.match(helpers.purchaseBlocked({ ...snapshot(), gateway: { desired_connected: false } }), /disconnected/);
assert.equal(helpers.gatewayToggle(snapshot()).blocked, false);
assert.equal(helpers.gatewayToggle(snapshot()).label, 'Disconnect IBKR');
assert.equal(helpers.gatewayToggle(null).blocked, true);
for (const phase of ['DISCONNECTING', 'UNAVAILABLE']) {
  assert.equal(helpers.gatewayToggle({ ...snapshot(), gateway: { ...snapshot().gateway, phase } }).blocked, true);
}
assert.equal(helpers.gatewayToggle({ ...snapshot(), gateway: { ...snapshot().gateway, phase: 'CONNECTING' } }).blocked, false,
  'A pending/failed login must remain cancellable by Disconnect');
assert.equal(helpers.gatewayToggle({ ...snapshot(), orders: [{ state: 'unknown' }] }).blocked, true);
assert.equal(helpers.gatewayToggle({ ...snapshot(), automation_locked: true }).blocked, true);
assert.equal(helpers.gatewayToggle({ ...snapshot(), gateway: { ...snapshot().gateway, write_available: false } }).blocked, true);

const session = fixture();
await session.client.refresh();
session.data.mode = { mode: 'LIVE', revision: 1 };
await session.client.refresh();
assert.equal(session.state().data.mode.mode, 'LIVE', 'Polling updates the mode and holdings together, without a password lifecycle');
for (const status of [403, 409, 503]) {
  session.fail(status);
  await session.client.refresh();
  assert.equal(session.state().data, null, 'Failed refresh must not retain an actionable old cash/holdings snapshot');
  assert.match(session.state().error, /Broker operation busy/);
  const count = session.calls.length;
  await assert.rejects(() => session.client.command('/one/confirm', { acknowledgement: 'BUY WITH AUTOMATIC EXITS' }),
    error => error.status === status);
  assert.equal(session.calls.length, count + 1, 'Failed command is not automatically retried');
  session.fail(0);
  await session.client.refresh();
  assert.ok(session.state().data);
}
session.fail(422, [{ loc: ['body', 'quantity'], msg: 'not an integer' }]);
await assert.rejects(() => session.client.command('', {}), /Check your inputs/);
session.fail(0);
session.disconnect(true);
await session.client.refresh();
assert.equal(session.state().data, null);
assert.match(session.state().error, /Offline connection/);
session.disconnect(false);
session.invalidJson(true);
await session.client.refresh();
assert.equal(session.state().data, null);
session.invalidJson(false);
for (const protocol of [1, 3, undefined]) {
  session.data.protocol = protocol;
  await session.client.refresh();
  assert.equal(session.state().data, null);
  assert.match(session.state().error, /upgraded together/);
}
session.data.protocol = 2;
await session.client.refresh();
assert.ok(session.state().data);

for (const dispose of [false, true]) {
  let resolveStatus;
  let calls = 0;
  const emissions = [];
  const client = helpers.createManualOrdersSession(value => emissions.push(value), () => {
    calls++;
    return new Promise(resolve => { resolveStatus = resolve; });
  });
  const first = client.refresh();
  const duplicate = client.refresh();
  assert.equal(calls, 1, 'Overlapping polls share one request');
  if (dispose) client.dispose();
  resolveStatus({ ok: true, status: 200, json: async () => snapshot() });
  await Promise.all([first, duplicate]);
  assert.equal(emissions.length, dispose ? 0 : 1, 'An unmounted page must ignore a late response');
  client.dispose();
  await client.refresh();
  assert.equal(calls, 1, 'Unmounted session must not resume polling');
}

// Render the real component with controlled hook state and invoke its real handlers.
function componentView(data = snapshot(), { error = '', command, refresh } = {}) {
  const states = [{ data, error, checking: false }];
  const refs = [];
  const commands = [];
  let refreshes = 0;
  let index = 0;
  let refIndex = 0;
  const hooks = { ...React,
    useState(initialValue) {
      const key = index++;
      if (!(key in states)) states[key] = initialValue;
      return [states[key], value => { states[key] = typeof value === 'function' ? value(states[key]) : value; }];
    },
    useRef(initialValue) {
      const key = refIndex++;
      if (!refs[key]) refs[key] = { current: key === 0 ? {
        command: async (...args) => { commands.push(args); return command?.(...args); },
        refresh: async () => { refreshes++; return refresh?.(); },
      } : initialValue };
      return refs[key];
    },
    useEffect() {},
  };
  const Component = makeComponent(hooks);
  const render = () => { index = 0; refIndex = 0; return Component(); };
  return { render, commands, refreshes: () => refreshes,
    setData: value => { states[0] = { data: value, error: '', checking: false }; } };
}
function descendants(node) {
  if (!node || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(descendants);
  return [node, ...descendants(node.props?.children)];
}
const markup = node => renderToStaticMarkup(node);
const text = node => {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node !== 'object') return String(node);
  return Array.isArray(node) ? node.map(text).join('') : text(node.props?.children);
};
function button(ui, label) {
  const result = descendants(ui.render()).find(node => node.type === 'button' && text(node) === label);
  assert.ok(result, `Button missing: ${label}`);
  return result;
}
function input(ui, labelText) {
  const label = descendants(ui.render()).find(node => node.type === 'label' && text(node).startsWith(labelText));
  assert.ok(label, `Input label missing: ${labelText}`);
  return descendants(label).find(node => node.type === 'input' || node.type === 'select');
}
function change(ui, label, value, checked) {
  input(ui, label).props.onChange({ target: { value, checked } });
}
const flush = () => new Promise(resolve => setImmediate(resolve));
async function click(ui, label) {
  const element = button(ui, label);
  assert.ok(!element.props.disabled, `${label} must be enabled before invoking its handler`);
  element.props.onClick();
  await flush();
}
async function submit(ui) {
  await descendants(ui.render()).find(node => node.type === 'form').props.onSubmit({ preventDefault() {} });
}
function previewOrder(action, policy = 'MANUAL', changes = {}) {
  return {
    id: 'preview-id', protocol: 2, action, ticker: 'SPY', state: 'preview', filled: 0, booked: 0, order_id: null,
    plan: { mode: policy === 'BOT' ? 'LIVE' : 'CALIBRATING', management_policy: policy, shares: 3,
      limit_cents: 1000, account_hint: '1234', expires: Date.now() / 1000 + 60,
      reserved_cents: 3100, fee_buffer_cents: 100, budget_cents: 5000,
      estimated_proceeds_cents: 3000, protection: [{ order_id: 5 }], entry_origin: 'BOT', position: { ticker: 'SPY' } },
    ...changes,
  };
}

{
  const data = snapshot();
  data.ready = false;
  data.agent_detail = 'Manual worker blocked (TimeoutError); check execution-agent logs.';
  const ui = componentView(data);
  assert.match(markup(ui.render()), /Manual worker blocked \(TimeoutError\)/);
  assert.doesNotMatch(markup(ui.render()), /Execution agent unavailable or stale/);
  assert.ok(button(ui, 'Review purchase').props.disabled);
}
{
  const data = snapshot();
  data.cash.error = 'Broker cash snapshot timed out; purchases remain blocked.';
  const ui = componentView(data);
  assert.match(markup(ui.render()), /Broker cash snapshot timed out/);
  assert.doesNotMatch(markup(ui.render()), /\$1,234\.56/);
  assert.ok(button(ui, 'Review purchase').props.disabled);
  await click(ui, 'Sell');
  assert.equal(button(ui, 'Review sale').props.disabled, false,
    'A cash-only failure must not disable independently validated sales');
}

{
  const ui = componentView();
  const table = descendants(ui.render()).find(node => node.type === 'table' && node.props['aria-label'] === 'Account holdings');
  const headers = descendants(table).filter(node => node.type === 'th').map(text);
  assert.deepEqual(headers, ['Ticker', 'Shares', 'Buy Price', 'Current Price', 'Market Value', 'Profit/Loss ($)', 'Return (%)']);
  const rows = descendants(table).filter(node => node.type === 'tr').slice(1);
  const gain = markup(rows[0]);
  const loss = markup(rows[1]);
  const flat = markup(rows[2]);
  const missing = markup(rows[3]);
  assert.match(gain, /\$110\.00/);
  assert.match(gain, /\$1,320\.00/);
  assert.match(gain, /\+\$120\.00/);
  assert.match(gain, /\+10\.00%/);
  assert.match(gain, /var\(--color-up\)/);
  assert.match(loss, /-\$80\.00/);
  assert.match(loss, /-10\.00%/);
  assert.match(loss, /var\(--color-down\)/);
  assert.match(flat, /\$0\.00/);
  assert.match(flat, /0\.00%/);
  assert.doesNotMatch(flat, /\+\$0\.00|var\(--color-down\)/);
  assert.match(missing, /No broker quote/);
  assert.doesNotMatch(missing, /\$0\.00|0\.00%|NaN|Invalid Date/);
  assert.equal(descendants(rows[3]).filter(node => node.type === 'td' && text(node) === '—').length, 3);
  assert.equal(descendants(rows[0]).find(node => node.type === 'details').props.open, undefined);
  assert.match(gain, /10 available to sell/);
  assert.match(missing, /Unidentified broker order/);
}
for (const ibkr_synced_at of [undefined, 'invalid', new Date(Date.now() - 91000).toISOString(), new Date(Date.now() + 60000).toISOString()]) {
  const ui = componentView({ ...snapshot(), holdings: [{ ...gainHolding, ibkr_synced_at }] });
  assert.match(markup(ui.render()), /IBKR · last known/);
  assert.doesNotMatch(markup(ui.render()), /Invalid Date/);
}
assert.match(markup(componentView({ ...snapshot(), holdings: [] }).render()), /No holdings/);
{
  const data = { ...snapshot(), holdings: [{ ...gainHolding, price_status: 'LAST_KNOWN', valuation_estimated: true }] };
  const rendered = markup(componentView(data).render());
  assert.match(rendered, /IBKR · last known · estimate/);
  assert.match(rendered, /\+\$120\.00/);
  assert.match(rendered, /\+10\.00%/);
  assert.doesNotMatch(rendered, /No broker quote/);
}

for (const mode of ['CALIBRATING', 'LIVE']) {
  const ui = componentView(snapshot(mode));
  const rendered = markup(ui.render());
  assert.doesNotMatch(rendered, /new purchases are automatically managed|new purchases are manually managed/);
  assert.doesNotMatch(rendered, /Existing holdings keep their purchase-time policy|No additional password is required/);
  assert.doesNotMatch(rendered, /Both modes place REAL orders|Access to this protected site|Refresh status|type="password"/);
  assert.doesNotMatch(rendered, /Broker snapshots, not executable quotes|External\/unidentified orders must be resolved/);
  assert.doesNotMatch(rendered, /Review requests a fresh quote|Retained purchase reservations/);
  assert.doesNotMatch(rendered, /Purchase management default|Review LIVE for new purchases|Review CALIBRATING for new purchases|Confirm purchase default/);
  assert.match(rendered, /\$1,234\.56/);
  assert.ok(rendered.indexOf('Available cash') < rendered.indexOf('Stock or ETF symbol'),
    'Cash must be visible before entering a ticker, not hidden behind quote preview');
  const cashPanel = descendants(ui.render()).find(node => node.type === 'aside');
  assert.equal(text(cashPanel), 'Available cash$1,234.56', 'Cash panel has only its label and balance when healthy');
  assert.doesNotMatch(rendered, /settled, nonborrowed USD cash|not buying power|account ending 1234/);
  await submit(ui);
  assert.equal(ui.commands.length, 0);
  assert.match(markup(ui.render()), /positive dollar amount/);
  change(ui, 'Symbol', 'spy');
  change(ui, 'Amount (USD)', '100.50');
  await submit(ui);
  assert.equal(ui.commands.length, 1, 'Review queues only a quote request');
  assert.equal(ui.commands[0][0], '');
  assert.deepEqual({ ...ui.commands[0][1], request_id: '<uuid>' },
    { request_id: '<uuid>', ticker: 'SPY', action: 'BUY', allocation: '100.50', remaining: false });
  assert.match(ui.commands[0][1].request_id, /^[0-9a-f-]{36}$/);
  assert.equal(ui.refreshes(), 1);
  assert.ok(!ui.commands.some(([path]) => path.endsWith('/confirm')), 'Review must never auto-confirm a trade');
}

const remaining = componentView();
change(remaining, 'Symbol', 'SPY');
change(remaining, 'Amount (USD)', '100');
const remainingCheckbox = descendants(remaining.render()).find(node => node.type === 'input' && node.props.type === 'checkbox');
remainingCheckbox.props.onChange({ target: { checked: true } });
assert.equal(input(remaining, 'Amount (USD)').props.disabled, true);
await submit(remaining);
assert.equal(remaining.commands[0][1].remaining, true);
assert.equal(remaining.commands[0][1].allocation, null);

for (const data of [
  null,
  { ...snapshot(), cash: null },
  { ...snapshot(), cash: { ...snapshot().cash, as_of: Date.now() / 1000 - 91 } },
  { ...snapshot(), cash: { ...snapshot().cash, as_of: Date.now() / 1000 + 60 } },
  { ...snapshot(), cash: { ...snapshot().cash, available_cents: null, error: 'Settled cash unavailable' } },
  { ...snapshot(), ready: false },
  { ...snapshot(), agent_seen: Date.now() / 1000 - 91 },
]) {
  const ui = componentView(data, { error: data ? '' : 'Status unavailable' });
  assert.equal(button(ui, 'Review purchase').props.disabled, true);
  assert.match(markup(ui.render()), /Unavailable — awaiting a fresh broker snapshot/);
  assert.doesNotMatch(markup(ui.render()), /\$1,234\.56/);
  change(ui, 'Symbol', 'SPY');
  change(ui, 'Amount (USD)', '100');
  await submit(ui);
  assert.equal(ui.commands.length, 0, 'Unavailable cash must not produce a purchase intent');
  if (data?.cash?.error) assert.match(markup(ui.render()), /Settled cash unavailable/);
}

for (const mode of ['CALIBRATING', 'LIVE']) {
  for (const holding of snapshot().holdings.slice(0, 3)) {
    const data = snapshot(mode);
    data.cash = null; // A sale must not require available purchase cash.
    const ui = componentView(data);
    await click(ui, 'Sell');
    assert.equal(button(ui, 'Sell').props['aria-selected'], true);
    assert.match(markup(ui.render()), /MANUAL — 12 held, 10 available/);
    assert.match(markup(ui.render()), /BOT — 8 held, 8 available/);
    assert.match(markup(ui.render()), /EXTERNAL — 5 held, 5 available/);
    change(ui, 'Account holding', holding.ticker);
    for (const quantity of ['', '0', '-1', '1.5', '1e1', String(holding.available_to_sell + 1)]) {
      change(ui, 'Whole shares to sell', quantity);
      await submit(ui);
      assert.equal(ui.commands.length, 0);
      assert.match(markup(ui.render()), /whole-share quantity/);
    }
    await click(ui, 'Sell all available shares');
    assert.equal(input(ui, 'Whole shares to sell').props.value, String(holding.available_to_sell));
    await submit(ui);
    const [path, body] = ui.commands[0];
    assert.equal(path, '');
    assert.equal(body.action, 'SELL');
    assert.equal(body.ticker, holding.ticker);
    assert.equal(body.quantity, holding.available_to_sell, 'Sell all uses available inventory, not total shares');
    assert.equal(typeof body.quantity, 'number');
    assert.equal(body.allocation, undefined);
    assert.equal(body.remaining, undefined);
    assert.equal(ui.commands.length, 1, 'Review sale must not submit or confirm automatically');
  }
}
const blockedHolding = componentView();
await click(blockedHolding, 'Sell');
change(blockedHolding, 'Account holding', 'BLOCKED');
assert.equal(button(blockedHolding, 'Sell all available shares').props.disabled, true);
assert.match(markup(blockedHolding.render()), /Unidentified broker order/);
change(blockedHolding, 'Whole shares to sell', '1');
await submit(blockedHolding);
assert.equal(blockedHolding.commands.length, 0);

const originalWindow = globalThis.window;
const prompts = [];
let accept = false;
globalThis.window = { confirm: prompt => { prompts.push(prompt); return accept; } };
try {
  {
    const ui = componentView();
    accept = false;
    await click(ui, 'Disconnect IBKR');
    assert.equal(ui.commands.length, 0);
    accept = true;
    await click(ui, 'Disconnect IBKR');
    assert.equal(ui.commands.length, 1);
    assert.equal(ui.commands[0][0], '/gateway');
    assert.deepEqual({ ...ui.commands[0][1], request_id: '<uuid>' }, {
      connected: false, revision: 0, request_id: '<uuid>',
      acknowledgement: 'DISCONNECT IBKR AND PAUSE MONITORING',
    });
    assert.match(prompts.at(-1), /monitoring, automatic exits and manual-page orders will pause/);
    assert.match(prompts.at(-1), /NOT be cancelled/);
    assert.match(prompts.at(-1), /reconnect automatically at the scheduled 6:00 a.m. New York restart/);
  }
  {
    const data = snapshot();
    data.gateway.warning = 'A broker service lacks its automatic-update exclusion.';
    assert.match(markup(componentView(data).render()), /automatic-update exclusion/);
  }
  {
    const data = snapshot();
    data.ready = false;
    data.gateway = { desired_connected: false, revision: 1, phase: 'DISCONNECTED', write_available: true, detail: 'Gateway stopped' };
    const ui = componentView(data);
    assert.ok(button(ui, 'Review purchase').props.disabled);
    assert.match(markup(ui.render()), /Reconnects at 6 a.m. ET/);
    assert.doesNotMatch(markup(ui.render()), /Gateway stopped/);
    await click(ui, 'Connect IBKR');
    assert.equal(ui.commands[0][1].connected, true);
    assert.equal(ui.commands[0][1].acknowledgement, 'CONNECT IBKR');
    assert.match(prompts.at(-1), /Log out of your personal IBKR trading session/);
    assert.match(prompts.at(-1), /already-enabled automated trading/);
  }
  {
    let attempts = 0;
    const ui = componentView(snapshot(), { command: async () => {
      if (attempts++ === 0) throw new Error('Gateway response lost');
    } });
    await click(ui, 'Disconnect IBKR');
    await click(ui, 'Disconnect IBKR');
    assert.equal(ui.commands[0][1].request_id, ui.commands[1][1].request_id,
      'A lost gateway response retries the same durable intent, not a toggle reversal');
  }
  {
    const data = snapshot();
    data.gateway = { desired_connected: false, revision: 2, phase: 'ERROR', write_available: true, detail: 'Stop failed' };
    const ui = componentView(data);
    await click(ui, 'Retry disconnect');
    assert.equal(ui.commands[0][1].connected, false);
    assert.equal(ui.commands[0][1].revision, 2);
  }
  for (const [action, policy, consent] of [
    ['BUY', 'MANUAL', 'BUY WITHOUT AUTOMATIC EXITS'],
    ['BUY', 'BOT', 'BUY WITH AUTOMATIC EXITS'],
    ['SELL', 'MANUAL', 'SELL AND REPLACE LISTED BOT PROTECTION'],
    ['SELL', 'BOT', 'SELL AND REPLACE LISTED BOT PROTECTION'],
  ]) {
    const data = snapshot(policy === 'BOT' ? 'LIVE' : 'CALIBRATING');
    data.orders = [previewOrder(action, policy)];
    const ui = componentView(data);
    const label = `Confirm real ${action === 'SELL' ? 'sale' : 'purchase'}`;
    assert.equal(button(ui, label).props.disabled, true);
    assert.equal(ui.commands.length, 0);
    const consentCheckbox = () => descendants(ui.render()).find(node =>
      node.type === 'input' && node.props.type === 'checkbox' && node.props.disabled === undefined);
    consentCheckbox().props.onChange({ target: { checked: true } });
    assert.equal(button(ui, label).props.disabled, false);
    accept = false;
    await click(ui, label);
    assert.equal(ui.commands.length, 0, 'Cancelling the real-money dialog must leave the preview untouched');
    accept = true;
    await click(ui, label);
    assert.deepEqual(ui.commands, [[`/preview-id/confirm`, { acknowledgement: consent }]]);
    assert.match(prompts.at(-1), new RegExp(`REAL ${action}`));
    assert.equal(ui.refreshes(), 1);
    if (action === 'SELL') {
      const rendered = markup(ui.render());
      assert.match(rendered, /minimum sale limit/);
      assert.match(rendered, /Estimated gross proceeds/);
      assert.match(rendered, /sale proceeds are not immediately available/);
      assert.match(rendered, /replacement protection/);
    } else {
      assert.match(markup(ui.render()), /Maximum reserved/);
      assert.match(markup(ui.render()), /Management stays fixed for this purchase/);
      assert.match(markup(ui.render()), /Account ending 1234/);
      assert.match(markup(ui.render()), policy === 'BOT' ? /I authorize automatic exits/ : /NO automatic exit protection/);
    }
  }

  const expired = componentView({ ...snapshot(), orders: [previewOrder('BUY', 'MANUAL',
    { plan: { ...previewOrder('BUY').plan, expires: Date.now() / 1000 - 1 } })] });
  const expiredCheckbox = descendants(expired.render()).find(node => node.type === 'input' && node.props.type === 'checkbox' && node.props.disabled === undefined);
  expiredCheckbox.props.onChange({ target: { checked: true } });
  assert.equal(button(expired, 'Confirm real purchase').props.disabled, true);
  assert.match(markup(expired.render()), /Expired. Discard/);
  await click(expired, 'Discard if not submitted');
  assert.deepEqual(expired.commands, [['/preview-id/discard', {}]]);

  assert.doesNotMatch(source, /\/mode\/|Confirm purchase default|Review .* for new purchases/);
} finally {
  if (originalWindow === undefined) delete globalThis.window;
  else globalThis.window = originalWindow;
}

const external = componentView({ ...snapshot(), orders: [previewOrder('SELL', 'MANUAL', {
  plan: { ...previewOrder('SELL').plan, position: null, entry_origin: 'EXTERNAL', protection: [] },
})] });
assert.match(markup(external.render()), /Acquisition history is unknown/);
assert.match(markup(external.render()), /no invented entry date or realized profit/);
assert.match(markup(external.render()), /No identified protective orders will be cancelled/);

for (const state of ['partial', 'unknown', 'filled', 'cancelled']) {
  const ui = componentView({ ...snapshot(), orders: [{
    id: 'unresolved', protocol: 2, ticker: 'SPY', action: 'SELL', state, filled: 3, avg_price: 10.25, order_id: 12, booked: 0,
  }] });
  assert.equal(button(ui, 'Review purchase').props.disabled, true);
  assert.match(markup(ui.render()), /Confirmed fills: 3 shares at average \$10\.2500/);
  assert.match(markup(ui.render()), /accounting or protection recovery is not complete/);
  assert.match(markup(ui.render()), /do not submit a replacement order/);
  if (state === 'cancelled') assert.match(markup(ui.render()), /Only the unfilled remainder was cancelled/);
}

let attempts = 0;
const retry = componentView(snapshot(), { command: async () => {
  if (attempts++ === 0) throw new Error('Connection lost after request');
} });
change(retry, 'Symbol', 'SPY');
change(retry, 'Amount (USD)', '100');
await submit(retry);
assert.match(markup(retry.render()), /lost response does not prove an order failed/);
assert.equal(retry.commands.length, 1);
await submit(retry);
assert.equal(retry.commands[1][1].request_id, retry.commands[0][1].request_id,
  'Explicit retry of unchanged instructions must reuse its durable request identifier');
change(retry, 'Amount (USD)', '101');
await submit(retry);
assert.notEqual(retry.commands[2][1].request_id, retry.commands[1][1].request_id);

let finishCommand;
const doubleClick = componentView(snapshot(), { command: () => new Promise(resolve => { finishCommand = resolve; }) });
change(doubleClick, 'Symbol', 'SPY');
change(doubleClick, 'Amount (USD)', '100');
const firstSubmit = submit(doubleClick);
const secondSubmit = submit(doubleClick);
assert.equal(doubleClick.commands.length, 1, 'Double submit cannot enqueue duplicate requests while in flight');
assert.equal(button(doubleClick, 'Review purchase').props.disabled, true);
finishCommand();
await Promise.all([firstSubmit, secondSubmit]);

console.log('Manual-orders protocol 2: standalone routing, cash freshness, anonymous site access, BUY/SELL previews, explicit consent, fixed purchase policy, polling and retry safety passed.');
