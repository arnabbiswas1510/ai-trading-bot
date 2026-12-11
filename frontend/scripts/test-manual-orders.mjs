import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { transformWithEsbuild } from 'vite';

const source = readFileSync(new URL('../src/components/ManualOrders.jsx', import.meta.url), 'utf8');
const code = (await transformWithEsbuild(source.replace(/^import.*\n/gm, '')
  .replace('export default function', 'function'), 'ManualOrders.jsx',
  { loader: 'jsx', jsx: 'transform' })).code
  .replace(/\b(useState|useRef|useEffect)\(/g, 'React.$1(');
const Component = new Function('React', `${code};return ManualOrders;`)(React);
const html = renderToStaticMarkup(React.createElement(Component));
assert.match(html, /Real money/);
assert.match(html, /CALIBRATING/);
assert.match(html, /LIVE/);
assert.match(html, /separate from the research calibration engine/);
assert.match(html, /type="password"/);
assert.doesNotMatch(html, /Confirm this real purchase/);
assert.doesNotMatch(source, /localStorage|sessionStorage/);
assert.match(source, /window\.confirm/);
assert.match(source, /CANCEL BOT PROTECTION/);
assert.match(source, /ENABLE AUTOMATIC EXITS/);
assert.match(source, /BUY WITH AUTOMATIC EXITS/);
assert.match(source, /BUY WITHOUT AUTOMATIC EXITS/);
assert.match(source, /crypto\.randomUUID/);
assert.match(source, /remaining \? null : allocation/);
assert.match(source, /IOC \(immediate-or-cancel\)/);
assert.match(source, /mode\/\$\{change\.id\}\/confirm/);
assert.match(source, /quote_requested.*preview.*confirmed.*submitting.*working.*partial.*unknown/);
const app = readFileSync(new URL('../src/App.jsx', import.meta.url), 'utf8');
assert.ok(app.indexOf("if (currentView === 'manual')") < app.indexOf('if (dataLoading)'));
console.log('Manual-orders UI: initial lock, mode warnings, explicit confirmations and navigation passed.');
