import { isParkPortone, portoneRule } from './entranceLock';

test('only the park portoni follow the entrance lock', () => {
  expect([isParkPortone('A:park'), isParkPortone('A:street'), isParkPortone('A-2-1:entry')]).toEqual([true, false, false]);
});

test('unlocked or unknown: as before', () => {
  expect(portoneRule({ mode: 'unlocked' }, true, false)).toEqual({ allowed: true, forcedOpen: false, notice: null });
  expect(portoneRule(undefined, true, false)).toEqual({ allowed: true, forcedOpen: false, notice: null });
});

test('locked: no entry from outside, free exit from inside, can still be closed', () => {
  expect(portoneRule({ mode: 'locked' }, true, false)).toMatchObject({ allowed: false, forcedOpen: false });
  expect(portoneRule({ mode: 'locked' }, true, false).notice).toMatch(/serratura/);
  expect(portoneRule({ mode: 'locked' }, false, false)).toEqual({ allowed: true, forcedOpen: false, notice: null });
  expect(portoneRule({ mode: 'locked' }, true, true)).toEqual({ allowed: true, forcedOpen: false, notice: null });
});

test('hold_open: forced open, cannot be closed', () => {
  expect(portoneRule({ mode: 'hold_open' }, true, false)).toEqual({ allowed: true, forcedOpen: true, notice: null });
  expect(portoneRule({ mode: 'hold_open' }, false, true)).toMatchObject({ allowed: false, forcedOpen: true });
  expect(portoneRule({ mode: 'hold_open' }, false, true).notice).toMatch(/tenuto aperto/);
});
