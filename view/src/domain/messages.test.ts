import fixtureModel from '../test/fixtures/model.json';
import { decodeJson, parseAck, parseClock, parseModel, parseRaw, parseScenarios, parseState, parseStatus } from './messages';

test('raw', () => {
  expect(parseRaw({ device_id: 'A-2-1.co2', value: 812.4, unit: 'ppm', timestamp: 1790440000.1, sim_time: '2026-09-30T21:15:00' })?.value).toBe(812.4);
  expect(parseRaw({ device_id: 'A-2-1.co2', value: 'x', unit: 'ppm', timestamp: 1 })).toBeNull();
  expect(parseRaw({ device_id: 'A-2-1.co2', value: NaN, unit: 'ppm', timestamp: 1, sim_time: 'x' })).toBeNull();
});

test('state', () => {
  expect(parseState({ device_id: 'A.battery', state: { mode: 'idle', soc_pct: 50 }, power_w: 0, timestamp: 1 })?.state.soc_pct).toBe(50);
  expect(parseState({ device_id: 'A-2-1.hvac', state: { mode: 'cool', setpoint: 24 }, power_w: 1500,
    timestamp: 1790440000.1, sim_time: '2026-09-30T21:15:00' })?.power_w).toBe(1500);
  expect(parseState({ device_id: 'A.battery', state: [], power_w: 0, timestamp: 1 })).toBeNull();
});

test('ack', () => {
  expect(parseAck({ cmd_id: null, status: 'rejected', reason: 'comando non valido: atteso un oggetto JSON', timestamp: 1 })?.status).toBe('rejected');
  expect(parseAck({ cmd_id: '3f2a', status: 'ok', state: { mode: 'cool', setpoint: 24 }, timestamp: 1790440001.2 })?.state?.mode).toBe('cool');
  expect(parseAck({ cmd_id: 'c1', status: 'maybe', timestamp: 1 })).toBeNull();
});

test('clock and scenarios', () => {
  expect(parseClock({ sim_time: '2026-09-30T21:15:00', speed: 60, timestamp: 1 })?.speed).toBe(60);
  expect(parseClock({ sim_time: 5, speed: 60, timestamp: 1 })).toBeNull();
  expect(parseScenarios({ active: [] })).toEqual({ active: [], catalog: [] });
  expect(parseScenarios({ active: [{ scenario_id: 'sc-0007', scenario: 'fire', target: 'A-2-1', params: {},
    started_at: 1790440000.0, sim_started_at: '2026-09-30T21:15:00' }] })?.active[0].scenario).toBe('fire');
  expect(parseScenarios({ active: 'x' })).toBeNull();
});

test('model', () => {
  expect(parseModel({ units: 'x' })).toBeNull();
  expect(parseModel(fixtureModel)?.units.length).toBe(45);   // 4 buildings + 32 apartments + 4 stairwells + 1 park + 4 chargers
});

test('decodeJson', () => {
  expect(decodeJson('not json')).toBeUndefined();
  expect(decodeJson(new TextEncoder().encode('{"a":1}'))).toEqual({ a: 1 });
});

test('parseStatus accepts plain text', () => {
  expect(parseStatus('online')).toBe('online');
  expect(parseStatus(new TextEncoder().encode('offline'))).toBe('offline');
  expect(parseStatus('"online"')).toBeNull();
  expect(parseStatus('boh')).toBeNull();
});

// ---------------------------------------------------------------- V22 regia contract
import {
  parseAutonomy, parseControlResult, parseExecution, parseFaults, parsePlan, parseRisk,
} from './messages';

test('scenarios carry the catalogue (empty when absent)', () => {
  const entry = { scenario: 'sensor_fault', target_kind: 'sensor', params: { mode: null, drift_rate: null }, required: ['mode'],
    enums: { mode: ['drift', 'offline', 'stuck'] } };
  expect(parseScenarios({ active: [], catalog: [entry] })?.catalog).toEqual([entry]);
  expect(parseScenarios({ active: [] })?.catalog).toEqual([]);
  expect(parseScenarios({ active: [], catalog: [{ scenario: 'x', target_kind: 'moon', params: {}, required: [] }] })).toBeNull();
});

test('autonomy state', () => {
  const m = { enabled: false, holds: [{ device_id: 'A-1-2.window', since_ts: 5, overridden: true }], timestamp: 9 };
  expect(parseAutonomy(m)).toEqual(m);
  expect(parseAutonomy({ enabled: 'no', holds: [], timestamp: 1 })).toBeNull();
  expect(parseAutonomy({ enabled: true, holds: [{ device_id: 3 }], timestamp: 1 })).toBeNull();
});

test('risk, plan, execution, faults and control results', () => {
  expect(parseRisk({ area: 'A', unit_id: 'A-2-1', risk: 'fire', severity: 100, details: {}, timestamp: 1 }))
    .toEqual({ area: 'A', unit_id: 'A-2-1', risk: 'fire', severity: 100, timestamp: 1 });
  expect(parseRisk({ area: 'A', unit_id: 'A-2-1', risk: 'fire', timestamp: 1 })).toBeNull();
  expect(parsePlan({ tier: 1, mode: 'safety_shield', unit_id: 'A-2-1', hazard: 'fire', commands_sent: [{}, {}], timestamp: 2 }))
    .toEqual({ tier: 1, mode: 'safety_shield', unit_id: 'A-2-1', hazard: 'fire', commands: 2, timestamp: 2 });
  expect(parsePlan({ tier: 2, mode: 'utility_optimization', unit_id: 'A-1-2', selected_plan: 'active_cooling',
    commands_sent: { hvac: {} }, timestamp: 2 })?.commands).toBe(1);
  expect(parsePlan({ tier: 3, mode: 'x', unit_id: 'u', timestamp: 1 })).toBeNull();
  const exec = { plan_id: 'p', tier: 1, unit_id: 'A-2-1', status: 'partial', timestamp: 3,
    commands_sent: [{ unit_id: 'A-2-1', device: 'sprinkler', command: { state: 'on' }, result: 'no_ack' }] };
  expect(parseExecution(exec)).toEqual(exec);
  expect(parseExecution({ ...exec, commands_sent: [{ device: 'x' }] })).toBeNull();
  expect(parseFaults({ faults: { hvac: { mode: 'no_ack', details: 'x', timestamp: 1 } }, timestamp: 2 }))
    .toEqual({ faults: { hvac: { mode: 'no_ack', details: 'x', timestamp: 1 } }, timestamp: 2 });
  expect(parseFaults({ faults: { hvac: { details: 'x' } }, timestamp: 2 })).toBeNull();
  expect(parseControlResult({ request_id: 'r', topic: 'Complex/control/hold', status: 'rejected', reason: 'no', timestamp: 1 }))
    .toEqual({ request_id: 'r', topic: 'Complex/control/hold', status: 'rejected', reason: 'no', timestamp: 1 });
  expect(parseControlResult({ request_id: 'r', status: 'ok' })).toBeNull();
});
