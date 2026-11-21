import { emptyTimeline, reduceTimeline, type TimelineState } from './timeline';

const NOW = 1_000_000_000;
const risk = (sev: number, unit = 'A-2-1', ts = NOW / 1000) =>
  ({ type: 'risk' as const, msg: { area: 'A', unit_id: unit, risk: 'fire', severity: sev, timestamp: ts } });
const run = (events: Parameters<typeof reduceTimeline>[1][], s: TimelineState = emptyTimeline(), max?: number) =>
  events.reduce((acc, e) => reduceTimeline(acc, e, NOW, max), s);

test('risk changes only, newest first, cleared after seen', () => {
  const s = run([risk(0), risk(100), risk(100), risk(100), risk(0)]);
  expect(s.entries.map((e) => e.kind)).toEqual(['risk_cleared', 'risk']);
  expect(s.entries[1]).toMatchObject({ unitId: 'A-2-1', at: NOW });
  expect(s.entries[1].text).toContain('fire');
});

test('stale retained messages are ignored', () => {
  expect(run([risk(100, 'A-2-1', NOW / 1000 - 600)]).entries).toEqual([]);
});

test('plans: tier 1 and tier 2 with commands; empty tier 2 skipped', () => {
  const s = run([
    { type: 'plan', msg: { tier: 1, mode: 'safety_shield', unit_id: 'A-2-1', hazard: 'fire', commands: 9, timestamp: NOW / 1000 } },
    { type: 'plan', msg: { tier: 2, mode: 'utility_optimization', unit_id: 'A-1-2', selected_plan: 'keep_current', commands: 0, timestamp: NOW / 1000 } },
    { type: 'plan', msg: { tier: 1, mode: 'safety_restored', unit_id: 'A-2-1', cleared_hazard: 'fire', commands: 4, timestamp: NOW / 1000 } },
  ]);
  expect(s.entries.map((e) => e.kind)).toEqual(['plan', 'plan']);
  expect(s.entries[1].text).toContain('Tier 1');
});

test('execution: one entry per command with its outcome', () => {
  const s = run([{ type: 'execution', msg: { plan_id: 'p', tier: 1, unit_id: 'A-2-1', status: 'partial', timestamp: NOW / 1000,
    commands_sent: [
      { unit_id: 'A-2-1', device: 'sprinkler', command: { state: 'on' }, result: 'no_ack' },
      { unit_id: 'A', device: 'entrance_lock', command: { mode: 'unlocked' }, result: 'ok' },
    ] } }]);
  expect(s.entries.map((e) => [e.unitId, e.kind, e.ok])).toEqual([['A', 'command', true], ['A-2-1', 'command', false]]);
});

test('faults appear and clear', () => {
  const f = (faults: Record<string, { mode: string; timestamp: number }>) =>
    ({ type: 'faults' as const, unitId: 'A-1-2', msg: { faults, timestamp: NOW / 1000 } });
  const s = run([f({ hvac: { mode: 'no_ack', timestamp: 1 } }), f({ hvac: { mode: 'no_ack', timestamp: 2 } }), f({})]);
  expect(s.entries.map((e) => e.kind)).toEqual(['fault_cleared', 'fault']);
});

test('autonomy and holds: baseline first, then changes; risk while paused has no action', () => {
  const a = (enabled: boolean, holds: { device_id: string; overridden: boolean }[]) =>
    ({ type: 'autonomy' as const, msg: { enabled, holds: holds.map((h) => ({ ...h, since_ts: 1 })), timestamp: NOW / 1000 } });
  const s = run([
    a(true, []),
    a(true, [{ device_id: 'A-1-2.window', overridden: false }]),
    a(false, [{ device_id: 'A-1-2.window', overridden: true }]),
    risk(100, 'B-2-1'),
    a(false, []),
  ]);
  expect(s.entries.map((e) => e.kind)).toEqual(['hold', 'no_action', 'risk', 'hold', 'autonomy', 'hold']);
  expect(s.entries[3].text).toContain('scavalcato');
});

test('bounded to max entries', () => {
  const events = Array.from({ length: 30 }, (_, i) => risk(i % 2 ? 100 : 0, `A-${i}`));
  expect(run(events, emptyTimeline(), 5).entries).toHaveLength(5);
});
