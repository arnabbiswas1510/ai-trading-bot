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
assert.match(initial, /Real money/);
assert.match(initial, /CALIBRATING/);
assert.match(initial, /LIVE/);
assert.match(initial, /Loading current mode/);
assert.doesNotMatch(initial, /type="password"|Confirm real purchase/);
assert.doesNotMatch(source, /localStorage|sessionStorage/);
assert.match(source, /window\.confirm/);
assert.match(source, /CANCEL BOT PROTECTION/);
assert.match(source, /ENABLE AUTOMATIC EXITS/);
assert.match(source, /BUY WITH AUTOMATIC EXITS/);
assert.match(source, /BUY WITHOUT AUTOMATIC EXITS/);

const appSource = readFileSync(new URL('../src/App.jsx', import.meta.url), 'utf8');
const importedNames = [...appSource.matchAll(/^import\s+(\w+)\s+from/gm)].map(match => match[1]);
const iconImport = appSource.match(/import\s*\{([^}]+)\}\s*from 'lucide-react'/);
const iconNames = iconImport[1].split(',').map(name => name.trim().split(/\s+as\s+/).at(-1));
const appCode = (await transformWithEsbuild(appSource.replace(/^import\s+[\s\S]*?from\s+['"][^'"]+['"];?\s*$/gm, '')
  .replace('export default function', 'function'), 'App.jsx', { loader: 'jsx', jsx: 'transform' })).code;
for (const view of ['manual', 'dashboard', 'calibration']) {
  let stateIndex = 0;
  const mocks = Object.fromEntries([...importedNames, ...iconNames].map(name =>
    [name, () => React.createElement('span', null, `component:${name}`)]));
  const App = new Function('React', 'useState', 'useEffect', ...Object.keys(mocks), `${appCode};return App;`)(
    React, initial => [stateIndex++ === 0 ? view : initial, () => {}], () => {}, ...Object.values(mocks));
  const markup = renderToStaticMarkup(React.createElement(App));
  if (view === 'manual') {
    assert.match(markup, /component:ManualOrders/);
    assert.match(markup, /<h1[^>]*>Manual purchases<\/h1>/);
    assert.doesNotMatch(markup, /component:TradingControl/);
  } else {
    assert.match(markup, /component:TradingControl/, 'Automated entry controls remain on other pages');
  }
}

function fixture() {
  const calls = [];
  const emissions = [];
  const access = { mode: 'CALIBRATING', revision: 0, password_required: false, password_configured: true, transition_pending: false };
  const data = { orders: [], transitions: [], holdings: [{ ticker: 'PRIVATE' }], mode: { mode: 'CALIBRATING', revision: 0 },
    ready: true, agent_seen: Date.now() / 1000, automated_entries_enabled: false, automation_locked: false };
  let failure = 0;
  const fetcher = async (url, options) => {
    calls.push({ url, options });
    const supplied = Buffer.from((options.headers.Authorization || '').slice(6), 'base64').toString('utf8');
    let status = url.endsWith('/access') ? 200 : failure ||
      ((access.password_required || url.endsWith('/unlock')) && supplied !== ':test' ? 401 : 200);
    const value = status !== 200 ? { detail: status === 401 ? 'Incorrect LIVE password.' : 'Broker operation busy.' } :
      url.endsWith('/access') ? access : data;
    return { ok: status === 200, status, json: async () => structuredClone(value) };
  };
  const client = helpers.createManualOrdersSession(value => emissions.push(value), fetcher);
  return { client, calls, emissions, access, data, fetcher, fail: value => { failure = value; }, state: () => emissions.at(-1) };
}

for (const amount of ['', '0', '-1', 'Infinity', 'NaN', '1e3', '1.001', '1000000000', ' 5']) {
  assert.ok(helpers.validatePurchase('SPY', amount, false).allocation, amount);
}
assert.deepEqual(helpers.validatePurchase(' brk.b ', '123.45', false), {});
assert.deepEqual(helpers.validatePurchase('SPY', '', true), {});
assert.ok(helpers.validatePurchase('<BAD>', '10', false).ticker);

const calibrating = fixture();
await calibrating.client.refresh();
assert.equal(calibrating.state().data.holdings[0].ticker, 'PRIVATE');
assert.equal(calibrating.calls.length, 2, 'Mount loads access then status, no unlock prompt');
assert.ok(calibrating.calls.every(call => !call.options.headers.Authorization));
assert.ok(calibrating.calls.every(call => call.options.headers['X-Manual-Orders'] === '1' && call.options.cache === 'no-store'));
assert.equal(helpers.purchaseBlocked(calibrating.data), '');
assert.match(helpers.purchaseBlocked({ ...calibrating.data, automated_entries_enabled: true }), /OFF/);
assert.match(helpers.purchaseBlocked({ ...calibrating.data, automation_locked: true }), /management change/);
assert.match(helpers.purchaseBlocked({ ...calibrating.data, ready: false }), /stale/);
for (const state of ['unknown', 'partial', 'submitting', 'working']) {
  assert.match(helpers.purchaseBlocked({ ...calibrating.data, orders: [{ state }] }), /unresolved/);
}
assert.match(helpers.purchaseBlocked({ ...calibrating.data, orders: [{ state: 'preview' }] }), /Review or discard/);

const live = fixture();
Object.assign(live.access, { mode: 'LIVE', revision: 1, password_required: true });
Object.assign(live.data.mode, { mode: 'LIVE', revision: 1 });
await live.client.refresh();
assert.equal(live.state().data, null);
assert.equal(live.calls.length, 1, 'Locked LIVE fetches only public mode, never holdings');
await assert.rejects(() => live.client.unlock('wrong'), /Incorrect/);
assert.equal(live.client.unlocked, false);
assert.equal(live.state().data, null);
await live.client.unlock('test');
assert.equal(live.client.unlocked, true);
assert.equal(live.state().data.holdings[0].ticker, 'PRIVATE');
await live.client.command('/mode/preview', { target: 'CALIBRATING' });
await live.client.refresh();
assert.ok(live.calls.every(call => call.url.startsWith('/api/manual-orders')));
assert.ok(live.calls.filter(call => call.url.endsWith('/access')).every(call => !call.options.headers.Authorization));
assert.ok(live.calls.every(call => !call.url.includes('test') && !call.options.body?.includes('test')));

live.fail(409);
await live.client.refresh();
assert.equal(live.state().data, null, 'Transient errors hide stale holdings');
assert.equal(live.client.unlocked, true, 'Busy broker does not repeatedly prompt for password');
live.fail(0);
await live.client.refresh();
assert.ok(live.state().data);
live.fail(401);
await live.client.refresh();
assert.equal(live.client.unlocked, false, 'Revoked/changed password is forgotten');
assert.equal(live.state().data, null);
live.fail(0);
await live.client.unlock('test');
Object.assign(live.access, { mode: 'CALIBRATING', revision: 2, password_required: false });
Object.assign(live.data.mode, { mode: 'CALIBRATING', revision: 2 });
await live.client.refresh();
assert.equal(live.client.unlocked, false, 'Completed mode change clears credentials');
assert.equal(live.state().data.mode.mode, 'CALIBRATING');
assert.equal(live.calls.at(-1).options.headers.Authorization, undefined);
await live.client.unlock('test');
live.client.lock();
assert.equal(live.client.unlocked, false);
assert.equal(live.state().data, null);
await live.client.refresh();
assert.equal(live.calls.at(-1).options.headers.Authorization, undefined);

const missing = fixture();
Object.assign(missing.access, { mode: 'LIVE', password_required: true, password_configured: false });
await missing.client.refresh();
assert.equal(missing.state().data, null);
assert.equal(missing.calls.length, 1);
const pending = fixture();
Object.assign(pending.access, { password_required: true, transition_pending: true });
await pending.client.refresh();
assert.equal(pending.state().data, null, 'Pending LIVE is locked even with last completed mode CALIBRATING');

for (const finish of ['lock', 'dispose']) {
  let resolveStatus;
  const original = fixture();
  const seen = [];
  const client = helpers.createManualOrdersSession(value => seen.push(value), async (url, options) => {
    const response = await original.fetcher(url, options);
    if (!url.endsWith('/access')) return new Promise(resolve => { resolveStatus = () => resolve(response); });
    return response;
  });
  const refresh = client.refresh();
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(resolveStatus);
  client[finish]();
  resolveStatus();
  await refresh;
  assert.ok(seen.every(state => state.data === null), `Late status must not reopen after ${finish}`);
}

const racing = fixture();
await racing.client.refresh();
await racing.client.unlock('test');
Object.assign(racing.data.mode, { mode: 'LIVE', revision: 1 }); // changes after public access read
await racing.client.refresh();
assert.equal(racing.client.unlocked, false);
assert.equal(racing.state().data, null);
assert.equal(racing.state().access.mode, 'LIVE', 'Never display LIVE data below a stale CALIBRATING label');

// Render the real component with controlled hook state; trigger real form handlers.
function componentView(view) {
  const states = [view];
  const refs = [];
  const commands = [];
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
        unlocked: false, command: async (...args) => { commands.push(args); }, refresh: async () => {},
      } : initialValue };
      return refs[key];
    },
    useEffect() {},
  };
  const Component = makeComponent(hooks);
  const render = () => { index = 0; refIndex = 0; return Component(); };
  return { render, states, commands };
}
function descendants(node) {
  if (!node || typeof node !== 'object') return [];
  if (Array.isArray(node)) return node.flatMap(descendants);
  return [node, ...descendants(node.props?.children)];
}
const ui = componentView({ access: calibrating.access, data: { ...calibrating.data, holdings: [] }, error: '', checking: false });
let tree = ui.render();
let markup = renderToStaticMarkup(tree);
assert.match(markup, /Review order/);
assert.match(markup, /Manage position mode/);
assert.doesNotMatch(markup, /type="password"/);
let form = descendants(tree).find(node => node.type === 'form');
form.props.onSubmit({ preventDefault() {} });
markup = renderToStaticMarkup(ui.render());
assert.match(markup, /positive dollar amount/);
assert.match(markup, /Enter a US stock/);
assert.equal(ui.commands.length, 0, 'Invalid fields must never enqueue an intent');
ui.states[3] = 'SPY';
ui.states[4] = '100.50';
tree = ui.render();
form = descendants(tree).find(node => node.type === 'form');
form.props.onSubmit({ preventDefault() {} });
await new Promise(resolve => setImmediate(resolve));
assert.equal(ui.commands.length, 1);
assert.equal(ui.commands[0][1].ticker, 'SPY');
assert.equal(ui.commands[0][1].allocation, '100.50');
assert.equal(ui.commands[0][1].remaining, false);
assert.ok(ui.commands[0][1].request_id);
const lockedView = componentView({ ...live.state(), access: { ...live.access, mode: 'LIVE', password_required: true }, data: null });
markup = renderToStaticMarkup(lockedView.render());
assert.match(markup, /type="password"/);
assert.doesNotMatch(markup, /UI-purchased holdings|Review order|PRIVATE/);
const unresolved = componentView({ access: calibrating.access, data: { ...calibrating.data, holdings: [],
  orders: [{ id: 'one', ticker: 'TEST', state: 'partial', filled: 3 }] }, error: '', checking: false });
markup = renderToStaticMarkup(unresolved.render());
assert.match(markup, /Partial fill/);
assert.match(markup, /do not place a replacement order/);
assert.match(markup, /Confirmed fills: 3 shares/);
const rejected = componentView({ access: calibrating.access, data: { ...calibrating.data, holdings: [],
  transitions: [{ id: 'mode-rejected', target: 'LIVE', state: 'rejected', scope: [],
    detail: 'Fractional positions require operator reconciliation.' }] }, error: '', checking: false });
markup = renderToStaticMarkup(rejected.render());
assert.match(markup, /LIVE — Request rejected/);
assert.match(markup, /Fractional positions require operator reconciliation/);

const app = readFileSync(new URL('../src/App.jsx', import.meta.url), 'utf8');
assert.ok(app.indexOf("if (currentView === 'manual')") < app.indexOf('if (dataLoading)'));
console.log('Manual-orders UI: real validation handlers, mode-aware access, password lifecycle, polling races and unresolved warnings passed.');
