import { CLOCK_CONTROL_TOPIC, SUBSCRIPTIONS, deviceTopic, parseTopic } from './topics';

test('parses device topics', () => {
  expect(parseTopic('Complex/raw/A/A-2-1/co2'))
    .toEqual({ layer: 'raw', area: 'A', unitId: 'A-2-1', deviceType: 'co2', deviceId: 'A-2-1.co2' });
  expect(parseTopic('Complex/state/parking/EV-A/ev_charger')?.layer).toBe('state');
});

test('parses the single-level topics', () => {
  expect(parseTopic('Complex/model')).toEqual({ layer: 'model' });
  expect(parseTopic('Complex/clock')).toEqual({ layer: 'clock' });
  expect(parseTopic('Complex/scenarios')).toEqual({ layer: 'scenarios' });
  expect(parseTopic('Complex/status/simulator')).toEqual({ layer: 'status', service: 'simulator' });
});

test('rejects malformed topics', () => {
  for (const bad of ['City/data/x/co2', 'Complex/raw/A/A-2-1', 'Complex/raw//A-2-1/co2', 'Complex/foo/A/A-2-1/co2', ''])
    expect(parseTopic(bad)).toBeNull();
});

test('builds device topics', () => {
  expect(deviceTopic('cmd', 'A', 'A-2-1', 'window')).toBe('Complex/cmd/A/A-2-1/window');
  expect(CLOCK_CONTROL_TOPIC).toBe('Complex/control/clock');
});

test('subscriptions match the view ACL', () => {
  expect(Object.keys(SUBSCRIPTIONS).sort()).toEqual(['Complex/ack/#', 'Complex/analysis/+/+/risk/+', 'Complex/autonomy',
    'Complex/clock', 'Complex/control/result', 'Complex/execution/+/+', 'Complex/execution/+/+/faults', 'Complex/model',
    'Complex/plan/+/+', 'Complex/raw/#', 'Complex/scenarios', 'Complex/state/#', 'Complex/status/#']);
  expect(SUBSCRIPTIONS['Complex/raw/#'].qos).toBe(0);
  expect(SUBSCRIPTIONS['Complex/state/#'].qos).toBe(1);
});

test('parses the MAPE-K topics of the regia (V22)', () => {
  expect(parseTopic('Complex/analysis/A/A-2-1/risk/fire')).toEqual({ layer: 'risk', area: 'A', unitId: 'A-2-1', risk: 'fire' });
  expect(parseTopic('Complex/plan/A/A-2-1')).toEqual({ layer: 'plan', area: 'A', unitId: 'A-2-1' });
  expect(parseTopic('Complex/execution/park/park')).toEqual({ layer: 'execution', area: 'park', unitId: 'park' });
  expect(parseTopic('Complex/execution/A/A-2-1/faults')).toEqual({ layer: 'faults', area: 'A', unitId: 'A-2-1' });
  expect(parseTopic('Complex/autonomy')).toEqual({ layer: 'autonomy' });
  expect(parseTopic('Complex/control/result')).toEqual({ layer: 'controlResult' });
  expect(parseTopic('Complex/analysis/A/A-2-1/comfort')).toBeNull();
  expect(parseTopic('Complex/execution/status')).toBeNull();
});
