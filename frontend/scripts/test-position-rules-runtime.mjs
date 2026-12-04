import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { transformWithEsbuild } from 'vite';
import { buildLifecycle, evaluatePositionRules, positionExitConfig, proveItStopLevel, rulesTooltip, RULES_CONFIG, STATE, STATE_META } from '../src/lib/positionRules.js';

const base = {
  ticker: 'TEST', buy_price: 100, current_price: 104, hwm_price: 104.25, highest_unrealized_pct: 4.25,
  buy_date: '2026-09-25', shares: 10, closed_above_entry: true, stop_loss_pct: 0.07,
};
const config = {
  armed_exit_deadline_hours: 6, scale_out_enabled: true, scale_out_trigger_pct: 0.045, scale_out_fraction: 0.275,
};
const evaluate = (pos) => evaluatePositionRules(pos, 5, 1, 7, 1);
const rule = (pos, id) => evaluate(pos).rules.find((entry) => entry.id === id);
const pos = { ...base, strategy_exit_config: config };
assert.equal(rule(pos, 'scale_out').state, STATE.WATCH);
assert.match(rule(pos, 'scale_out').headline, /triggers at \+4\.5%/);
assert.match(rule(pos, 'scale_out').detail, /Books 27\.5%/);
assert.equal(rule(pos, 'scale_out').window, 'Peak ≥ +4.5%, once');
assert.match(rule(pos, 'armed_exit').detail, /deadline is 6h/);
assert.equal(RULES_CONFIG.SCALE_OUT_TRIGGER_PCT, 0.04);
assert.equal(RULES_CONFIG.ARMED_EXIT_DEADLINE_HOURS, 3.25);
assert.equal(rule({ ...pos, highest_unrealized_pct: 4.5 }, 'scale_out').state, STATE.TRIGGERED);

const off = { ...pos, strategy_exit_config: { ...config, scale_out_enabled: false }, highest_unrealized_pct: 50 };
assert.equal(rule(off, 'scale_out').state, STATE.OFF);
assert.equal(rule(off, 'scale_out').window, 'Disabled');
assert.doesNotMatch(rule(off, 'scale_out').headline, /next cycle|triggers at/);
assert.equal(rule({ ...off, scaled_out: true }, 'scale_out').state, STATE.OFF);
assert.match(rule({ ...pos, scaled_out: true }, 'scale_out').detail, /historical fraction is not inferred/);
assert.doesNotMatch(rule({ ...pos, scaled_out: true }, 'scale_out').headline, /27\.5%/);

const legacy = rule(base, 'scale_out');
assert.equal(legacy.state, STATE.TRIGGERED);
assert.match(legacy.detail, /Legacy dashboard defaults/);
assert.match(legacy.detail, /Books 33%/);
assert.match(rule(base, 'armed_exit').detail, /deadline is 3\.25h/);
for (const value of [null, undefined, [], {}, 'invalid', { ...config, scale_out_enabled: 'false' },
  { ...config, scale_out_trigger_pct: '' }, { ...config, scale_out_trigger_pct: NaN },
  { ...config, scale_out_trigger_pct: 0.6 }, { ...config, scale_out_fraction: 1 },
  { ...config, scale_out_fraction: '0.33' }, { ...config, scale_out_fraction: Infinity }]) {
  const invalid = rule({ ...base, strategy_exit_config: value }, 'scale_out');
  assert.equal(invalid.state, STATE.DEGRADED);
  assert.equal(invalid.window, 'Unavailable');
  assert.doesNotMatch(invalid.detail, /Books 33%|Legacy dashboard defaults/);
}
for (const value of [null, '', '6', NaN, Infinity, 0, 25]) {
  const invalid = { ...pos, strategy_exit_config: { ...config, armed_exit_deadline_hours: value } };
  assert.equal(rule(invalid, 'armed_exit').state, STATE.DEGRADED);
  assert.match(rule(invalid, 'armed_exit').detail, /missing or invalid/);
  assert.doesNotMatch(rule(invalid, 'armed_exit').detail, /3\.25h/);
  assert.equal(rule(invalid, 'scale_out').state, STATE.WATCH);
}

const armed = { ...pos, exit_armed: true, exit_armed_at: new Date(Date.now() - 3600000).toISOString() };
assert.match(rule(armed, 'armed_exit').headline, /5\.0h until/);
const journey = buildLifecycle(armed, evaluate(armed), 5, 1);
assert.match(journey.next.find((entry) => entry.key === 'armed_resolution').detail, /5\.0h away/);
assert.match(journey.next.find((entry) => entry.key === 'armed_resolution').detail, /effective exit settings/);
for (const invalid of [
  { ...armed, strategy_exit_config: { ...config, armed_exit_deadline_hours: null } },
  { ...armed, exit_armed_at: 'invalid' },
  { ...armed, exit_armed_at: null },
]) {
  assert.match(rule(invalid, 'armed_exit').headline, /deadline unavailable/);
  assert.doesNotMatch(rule(invalid, 'armed_exit').headline, /deadline reached/);
  const next = buildLifecycle(invalid, evaluate(invalid), 5, 1).next.find((entry) => entry.key === 'armed_resolution');
  assert.match(next.detail, /deadline is unavailable/);
  assert.doesNotMatch(next.detail, /deadline has passed|NaN/);
}
assert.equal(positionExitConfig(pos).scaleTrigger, 0.045);
assert.equal(positionExitConfig(base).scaleTrigger, 0.04);
assert.deepEqual(config, {
  armed_exit_deadline_hours: 6, scale_out_enabled: true, scale_out_trigger_pct: 0.045, scale_out_fraction: 0.275,
});
assert.equal(RULES_CONFIG.PROVE_IT_P2_ARM_GAIN_PCT, 0.02, 'Do not change the live default');
assert.equal(positionExitConfig(base).proveItArmGain, 0.02);
assert.equal(positionExitConfig(pos).proveItArmGain, 0.02, 'Old API settings without the new field retain the default');
assert.match(rule(pos, 'prove_it').detail, /Legacy Phase 2 arming default/);
const arm3 = { ...pos, highest_unrealized_pct: 2.5, hwm_price: 102.5, current_price: 102,
  strategy_exit_config: { ...config, prove_it_p2_arm_gain_pct: 0.03 } };
assert.deepEqual(proveItStopLevel(arm3, 5), { level: null, phase: 'phase2-unarmed' });
assert.equal(rule(arm3, 'prove_it').state, STATE.PENDING);
assert.match(rule(arm3, 'prove_it').headline, /Floor arms at \+3%/);
assert.match(rule(arm3, 'prove_it').detail, /effective Phase 2 arming gain/);
assert.doesNotMatch(rule(arm3, 'prove_it').detail, /Legacy|\+2(?:\.0)?%/);
assert.equal(evaluate(arm3).phase.key, 'PROVE_IT_P2_UNARMED');
assert.match(evaluate(arm3).phase.note, /\+3%/);
const arm3Journey = buildLifecycle(arm3, evaluate(arm3), 5, 1);
assert.match(arm3Journey.next.find((entry) => entry.key === 'next_phase').when, /\$103\.00 \(\+3% peak\)/);
assert.match(rulesTooltip('TEST', evaluate(arm3).phase, evaluate(arm3).rules, arm3Journey), /Floor arms at \+3%/);
assert.deepEqual(proveItStopLevel({ ...arm3, highest_unrealized_pct: 3 }, 5), { level: 99, phase: 'phase2' });
assert.equal(evaluate({ ...arm3, highest_unrealized_pct: 3 }).phase.key, 'PROVE_IT_P2');
assert.deepEqual(proveItStopLevel({ ...arm3, closed_above_entry: false }, 5), { level: 97, phase: 'phase1' });
assert.deepEqual(proveItStopLevel({ ...pos, highest_unrealized_pct: 2.5 }, 5), { level: 99, phase: 'phase2' });
for (const threshold of [0.005, 0.1]) {
  const boundary = { ...arm3, strategy_exit_config: { ...config, prove_it_p2_arm_gain_pct: threshold },
    highest_unrealized_pct: threshold * 100 };
  assert.equal(positionExitConfig(boundary).proveItArmGain, threshold);
  assert.equal(proveItStopLevel(boundary, 5).phase, 'phase2');
}
for (const value of [null, undefined, '', '0.03', false, true, NaN, Infinity, 0, 0.0049, 0.1001, 3]) {
  const invalid = { ...arm3, strategy_exit_config: { ...config, prove_it_p2_arm_gain_pct: value } };
  assert.equal(positionExitConfig(invalid).proveItArmGain, null);
  assert.deepEqual(proveItStopLevel(invalid, 5), { level: null, phase: 'phase2-unknown' });
  assert.equal(rule(invalid, 'prove_it').state, STATE.DEGRADED);
  assert.equal(evaluate(invalid).phase.key, 'PROVE_IT_P2_UNKNOWN');
  assert.doesNotMatch(rule(invalid, 'prove_it').detail, /Legacy|\+2(?:\.0)?%/);
  const invalidJourney = buildLifecycle(invalid, evaluate(invalid), 5, 1);
  assert.match(invalidJourney.next.find((entry) => entry.key === 'next_phase').detail, /no arming price is inferred/);
  assert.equal(proveItStopLevel({ ...invalid, closed_above_entry: false }, 5).level, 97, 'Phase 1 remains independent');
}
for (const strategy_exit_config of [null, undefined, [], 'bad']) {
  assert.equal(positionExitConfig({ ...base, strategy_exit_config }).proveItArmGain, null);
}
const source = readFileSync(new URL('../src/components/DashboardView.jsx', import.meta.url), 'utf8');
const panelSource = source.slice(source.indexOf('function LifecycleCell('), source.indexOf('function RiskLadder('));
const { code } = await transformWithEsbuild(panelSource, 'DashboardView.jsx', { loader: 'jsx', jsx: 'transform' });
const panels = new Function('React', 'rulesFor', 'buildLifecycle', 'tradingDaysBetween', 'rulesTooltip', 'STATE', 'STATE_META',
  `${code}; return { LifecycleCell, PositionJourney };`)(React, evaluate, buildLifecycle, () => 5, rulesTooltip, STATE, STATE_META);
for (const Component of Object.values(panels)) {
  const html = renderToStaticMarkup(React.createElement(Component, { pos: arm3, openPositions: 1 }));
  assert.match(html, /\+3%/);
  assert.match(html, /\$103\.00/);
  assert.doesNotMatch(html, /Floor arms at \+2(?:\.0)?%/);
  const invalidHtml = renderToStaticMarkup(React.createElement(Component, {
    pos: { ...arm3, strategy_exit_config: { ...config, prove_it_p2_arm_gain_pct: null } }, openPositions: 1,
  }));
  assert.match(invalidHtml, /Arming unavailable/);
}
console.log('Runtime exit-rule overrides, disabled scale-out, legacy labels and invalid-value assertions passed.');
