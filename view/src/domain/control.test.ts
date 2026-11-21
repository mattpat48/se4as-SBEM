import type { ScenarioCatalogEntry } from './messages';
import {
  AUTONOMY_CONTROL_TOPIC, HOLD_CONTROL_TOPIC, SCENARIO_CONTROL_TOPIC, SPEED_PRESETS, autonomyMessage, holdMessage,
  releaseAllMessage, scenarioStartMessage, scenarioStopMessage, scenarioTargets,
} from './control';

const fire: ScenarioCatalogEntry = { scenario: 'fire', target_kind: 'apartment', params: {}, required: [] };
const fault: ScenarioCatalogEntry = { scenario: 'sensor_fault', target_kind: 'sensor', params: { mode: null, drift_rate: null },
  required: ['mode'], enums: { mode: ['drift', 'offline', 'stuck'] } };
const gas: ScenarioCatalogEntry = { scenario: 'gas_leak', target_kind: 'apartment', params: { rate: 2 }, required: [] };

test('control topics and presets', () => {
  expect(SCENARIO_CONTROL_TOPIC).toBe('Complex/control/scenario');
  expect(AUTONOMY_CONTROL_TOPIC).toBe('Complex/control/autonomy');
  expect(HOLD_CONTROL_TOPIC).toBe('Complex/control/hold');
  expect(SPEED_PRESETS).toEqual([1, 10, 60, 300, 600]);
});

test('scenario start message', () => {
  const m = scenarioStartMessage(fire, 'A-2-1', {});
  expect(m).toEqual({ request_id: m.request_id, action: 'start', scenario: 'fire', target: 'A-2-1', params: {} });
  expect(m.request_id).toMatch(/.{8,}/);
  expect(scenarioStartMessage(gas, 'A-2-1', { rate: 5 }).params).toEqual({ rate: 5 });
  expect(scenarioStartMessage(fault, 'A-2-1.co2', { mode: 'drift', drift_rate: '' }).params).toEqual({ mode: 'drift' });
  expect(() => scenarioStartMessage(fault, 'A-2-1.co2', {})).toThrow('parametro obbligatorio: mode');
  expect(() => scenarioStartMessage(fire, '', {})).toThrow('scegli un bersaglio');
});

test('stop, autonomy and hold messages', () => {
  expect(scenarioStopMessage('sc-3')).toMatchObject({ action: 'stop', scenario_id: 'sc-3' });
  expect(autonomyMessage(false)).toMatchObject({ enabled: false });
  expect(holdMessage('A-1-2.window', true)).toMatchObject({ device_id: 'A-1-2.window', hold: true });
  expect(releaseAllMessage()).toMatchObject({ release_all: true });
  expect(autonomyMessage(true).request_id).not.toBe(autonomyMessage(true).request_id);
});

test('targets by kind', () => {
  const units = [
    { id: 'A', kind: 'building', sensors: ['pv_power'], actuators: ['battery'] },
    { id: 'A-2-1', kind: 'apartment', sensors: ['co2'], actuators: ['window'] },
    { id: 'park', kind: 'park', sensors: ['seismic'], actuators: ['irrigation'] },
  ] as never;
  expect(scenarioTargets('apartment', units)).toEqual(['A-2-1']);
  expect(scenarioTargets('complex', units)).toEqual(['complex']);
  expect(scenarioTargets('complex_or_building', units)).toEqual(['complex', 'A']);
  expect(scenarioTargets('sensor', units)).toEqual(['A.pv_power', 'A-2-1.co2', 'park.seismic']);
  expect(scenarioTargets('actuator', units)).toEqual(['A.battery', 'A-2-1.window', 'park.irrigation']);
});
