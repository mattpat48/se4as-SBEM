import {
  batteryVisual, blindsCover, chargerVisual, displayVisual, elevatorVisual, hvacFlow, lightLevel, parkState,
  sirenOn, smokeVentOpen, stairLightsVisual, valveOpen, ventTurnsPerSecond, windowAngle,
} from './actuatorVisual';

test('apartment actuators', () => {
  expect(windowAngle({ position: 'open' })).toBeCloseTo(70 * Math.PI / 180);
  expect(windowAngle({ position: 'closed' })).toBe(0);
  expect([blindsCover({ position: 100 }), blindsCover({ position: 0 }), blindsCover({ position: 30 })]).toEqual([0, 1, 0.7]);
  expect([lightLevel({ level: 100 }), lightLevel({ level: 0 }), lightLevel({})]).toEqual([1, 0, 0]);
  expect(hvacFlow({ mode: 'off', setpoint: 21 })).toBeNull();
  expect([hvacFlow({ mode: 'cool' }), hvacFlow({ mode: 'heat' })]).toEqual(['cool', 'heat']);
  expect([ventTurnsPerSecond({ level: 3 }), ventTurnsPerSecond({ level: 0 })]).toEqual([3, 0]);
  expect([valveOpen({ position: 'open' }), valveOpen({ position: 'closed' })]).toEqual([true, false]);
  expect([sirenOn({ siren: 'on' }), sirenOn({ siren: 'off' })]).toEqual([true, false]);
});

test('display', () => {
  expect(displayVisual({ message: '', level: 'info' }).visible).toBe(false);
  expect(displayVisual({ message: 'Evacuare', level: 'danger' })).toEqual({ visible: true, color: '#ef4444', message: 'Evacuare' });
  expect(displayVisual({ message: 'Prova', level: 'warning' }).color).toBe('#eab308');
  expect(displayVisual({ message: 'Ciao', level: 'info' }).color).toBe('#3b82f6');
});

test('stairwell, building, park, parking', () => {
  expect([stairLightsVisual({ mode: 'off' }), stairLightsVisual({ mode: 'normal' }), stairLightsVisual({ mode: 'evacuation' })])
    .toEqual(['off', 'normal', 'evacuation']);
  expect([smokeVentOpen({ position: 'open' }), smokeVentOpen({ position: 'closed' })]).toEqual([true, false]);
  expect(elevatorVisual({ mode: 'recall' })).toEqual({ doorsOpen: true, lamp: 'red' });
  expect(elevatorVisual({ mode: 'normal' })).toEqual({ doorsOpen: false, lamp: 'green' });
  expect(batteryVisual({ mode: 'charge', soc_pct: 55 })).toEqual({ fill: 0.55, arrow: 'up' });
  expect(batteryVisual({ mode: 'discharge', soc_pct: 120 })).toEqual({ fill: 1, arrow: 'down' });
  expect(batteryVisual({ mode: 'idle', soc_pct: 10 })).toEqual({ fill: 0.1, arrow: null });
  expect([parkState({ state: 'on' }), parkState({ state: 'off' })]).toEqual([true, false]);
  expect(chargerVisual({ mode: 'charge', car_connected: true }, 7400)).toEqual({ car: true, led: 'pulse' });
  expect(chargerVisual({ mode: 'pause', car_connected: true }, 0)).toEqual({ car: true, led: 'steady' });
  expect(chargerVisual({ mode: 'charge', car_connected: false }, 0)).toEqual({ car: false, led: 'off' });
});

// ---------------------------------------------------------------- V22: new actuators
import {
  boilerVisual, entranceLockVisual, fountainVisual, hvacVisual, parkDisplayVisual, smartPlugVisual, sprinklerVisual,
  waterValveVisual,
} from './actuatorVisual';

test('sprinkler sprays only with real flow; commanded without flow shows the fault LED', () => {
  expect(sprinklerVisual({ state: 'on', flow_l_min: 25 })).toEqual({ spraying: true, faultLed: false });
  expect(sprinklerVisual({ state: 'on', flow_l_min: 0 })).toEqual({ spraying: false, faultLed: true });
  expect(sprinklerVisual({ state: 'off', flow_l_min: 0 })).toEqual({ spraying: false, faultLed: false });
  expect(sprinklerVisual({ state: 'on' })).toEqual({ spraying: true, faultLed: false });   // older simulator: no extra
});

test('entrance lock', () => {
  expect(entranceLockVisual({ mode: 'locked' })).toEqual({ led: 'red', holdOpen: false });
  expect(entranceLockVisual({ mode: 'unlocked' })).toEqual({ led: 'green', holdOpen: false });
  expect(entranceLockVisual({ mode: 'hold_open' })).toEqual({ led: 'green', holdOpen: true });
  expect(entranceLockVisual({})).toEqual({ led: 'red', holdOpen: false });
});

test('water valve', () => {
  expect(waterValveVisual({ position: 'open', downstream_l_min: 4 })).toEqual({ open: true, flowing: true });
  expect(waterValveVisual({ position: 'closed', downstream_l_min: 0 })).toEqual({ open: false, flowing: false });
  expect(waterValveVisual({ position: 'open' })).toEqual({ open: true, flowing: false });
});

test('boiler: LED from mode, flame from the burner (or power when the extra is missing)', () => {
  expect(boilerVisual({ mode: 'eco', burner: 'off' }, 0)).toEqual({ led: 'eco', flame: false });
  expect(boilerVisual({ mode: 'on', burner: 'on' }, 0)).toEqual({ led: 'on', flame: true });
  expect(boilerVisual({ mode: 'off', burner: 'off' }, 0)).toEqual({ led: 'off', flame: false });
  expect(boilerVisual({ mode: 'on' }, 80)).toEqual({ led: 'on', flame: true });
});

test('smart plug, fountain, park display', () => {
  expect(smartPlugVisual({ shed: true, shed_w: 2000 })).toEqual({ shed: true, shedW: 2000 });
  expect(smartPlugVisual({ shed: false })).toEqual({ shed: false, shedW: 0 });
  expect([fountainVisual({ state: 'on', powered: true }), fountainVisual({ state: 'on', powered: false }),
    fountainVisual({ state: 'off', powered: true }), fountainVisual({ state: 'on' })]).toEqual([true, false, false, true]);
  expect(parkDisplayVisual({ message: 'Allerta', level: 'warning', powered: true }))
    .toEqual({ visible: true, color: '#eab308', message: 'Allerta' });
  expect(parkDisplayVisual({ message: 'Allerta', level: 'warning', powered: false }).visible).toBe(false);
});

test('hvac extended', () => {
  expect(hvacVisual({ mode: 'dry', filter_level: 2, boost: true, boost_remaining_s: 120.5 }))
    .toEqual({ flow: 'dry', filterBars: 2, boost: true, boostRemainingS: 120.5 });
  expect(hvacVisual({ mode: 'fan' }).flow).toBe('fan');
  expect(hvacVisual({ mode: 'off', filter_level: 9 })).toEqual({ flow: null, filterBars: 3, boost: false, boostRemainingS: 0 });
  expect(hvacVisual({ mode: 'heat' }).flow).toBe('heat');
});
