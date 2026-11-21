import fixtureModel from '../test/fixtures/model.json';
import { dispatch } from '../mqtt/dispatch';
import { resetStores } from '../test/reset';
import { useAutonomyStore } from './autonomy';
import { useConnectionStore } from './connection';
import { useLiveStore } from './live';
import { useTimelineStore } from './timeline';

const enc = (o: unknown) => JSON.stringify(o);
const now = Date.now();

beforeEach(() => { resetStores(); dispatch('Complex/model', enc(fixtureModel), now); });

test('autonomy store follows the retained Complex/autonomy', () => {
  expect(useAutonomyStore.getState().enabled).toBeNull();
  dispatch('Complex/autonomy', enc({ enabled: false, holds: [{ device_id: 'A-1-2.window', since_ts: 1, overridden: false }], timestamp: now / 1000 }), now);
  const a = useAutonomyStore.getState();
  expect(a.enabled).toBe(false);
  expect(a.holds.get('A-1-2.window')).toEqual({ overridden: false, sinceTs: 1 });
});

test('control requests wait for their result', () => {
  const sent: [string, unknown][] = [];
  useConnectionStore.setState({ publishJson: (t, o) => { sent.push([t, o]); }, broker: 'online' });
  const err = useAutonomyStore.getState().send('Complex/control/autonomy', { request_id: 'r1', enabled: false }, 'pausa');
  expect(err).toBeNull();
  expect(sent).toEqual([['Complex/control/autonomy', { request_id: 'r1', enabled: false }]]);
  expect(useAutonomyStore.getState().pending.has('r1')).toBe(true);
  dispatch('Complex/control/result', enc({ request_id: 'r1', topic: 'Complex/control/autonomy', status: 'rejected', reason: 'no', timestamp: 1 }), now);
  expect(useAutonomyStore.getState().pending.has('r1')).toBe(false);
  expect(useAutonomyStore.getState().lastError).toBe('pausa: no');
});

test('send without broker reports it', () => {
  useConnectionStore.setState({ publishJson: null });
  expect(useAutonomyStore.getState().send('Complex/control/hold', { request_id: 'x' }, 'blocco')).toBe('broker non collegato');
});

test('MAPE-K messages reach the timeline; scenario catalogue reaches the live store', () => {
  dispatch('Complex/analysis/A/A-2-1/risk/fire', enc({ area: 'A', unit_id: 'A-2-1', risk: 'fire', severity: 100, details: {}, timestamp: now / 1000 }), now);
  dispatch('Complex/plan/A/A-2-1', enc({ tier: 1, mode: 'safety_shield', unit_id: 'A-2-1', hazard: 'fire', commands_sent: [{}], timestamp: now / 1000 }), now);
  expect(useTimelineStore.getState().state.entries.map((e) => e.kind)).toEqual(['plan', 'risk']);
  dispatch('Complex/scenarios', enc({ active: [], catalog: [{ scenario: 'fire', target_kind: 'apartment', params: {}, required: [] }] }), now);
  expect(useLiveStore.getState().catalog.map((c) => c.scenario)).toEqual(['fire']);
  expect(useLiveStore.getState().discarded).toBe(0);
});
