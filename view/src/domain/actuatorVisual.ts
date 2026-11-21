// How each actuator's declared state is drawn (view spec §7.4). `s` is the state object.
type S = Record<string, unknown>;

const num = (v: unknown, fallback = 0) => (typeof v === 'number' && Number.isFinite(v) ? v : fallback);
const clamp01 = (x: number) => Math.min(1, Math.max(0, x));

export const windowAngle = (s: S) => (s.position === 'open' ? (70 * Math.PI) / 180 : 0);
export const blindsCover = (s: S) => clamp01((100 - num(s.position, 100)) / 100);
export const lightLevel = (s: S) => clamp01(num(s.level) / 100);
export const hvacFlow = (s: S): 'cool' | 'heat' | null => (s.mode === 'cool' || s.mode === 'heat' ? s.mode : null);
export const ventTurnsPerSecond = (s: S) => Math.max(0, num(s.level));
export const valveOpen = (s: S) => s.position === 'open';
export const sirenOn = (s: S) => s.siren === 'on';
export const smokeVentOpen = (s: S) => s.position === 'open';
export const parkState = (s: S) => s.state === 'on';

const DISPLAY_COLORS: Record<string, string> = { info: '#3b82f6', warning: '#eab308', danger: '#ef4444' };

export function displayVisual(s: S): { visible: boolean; color: string; message: string } {
  const message = typeof s.message === 'string' ? s.message : '';
  return { visible: message !== '', color: DISPLAY_COLORS[String(s.level)] ?? DISPLAY_COLORS.info, message };
}

export function stairLightsVisual(s: S): 'off' | 'normal' | 'evacuation' {
  return s.mode === 'normal' || s.mode === 'evacuation' ? s.mode : 'off';
}

export function elevatorVisual(s: S): { doorsOpen: boolean; lamp: 'green' | 'red' } {
  return s.mode === 'recall' ? { doorsOpen: true, lamp: 'red' } : { doorsOpen: false, lamp: 'green' };
}

export function batteryVisual(s: S): { fill: number; arrow: 'up' | 'down' | null } {
  return { fill: clamp01(num(s.soc_pct) / 100), arrow: s.mode === 'charge' ? 'up' : s.mode === 'discharge' ? 'down' : null };
}

export function chargerVisual(s: S, powerW: number): { car: boolean; led: 'pulse' | 'steady' | 'off' } {
  const car = s.car_connected === true;
  if (powerW > 0) return { car, led: 'pulse' };
  return { car, led: car && s.mode === 'pause' ? 'steady' : 'off' };
}

// ---------------------------------------------------------------- V22: actuators of commit 7011681
// The extras (flow_l_min, burner, powered, shed_w, downstream_l_min) tell "commanded" from "working";
// when an older simulator does not publish them, the declared state is trusted.

export function sprinklerVisual(s: S): { spraying: boolean; faultLed: boolean } {
  const on = s.state === 'on';
  const flowing = typeof s.flow_l_min === 'number' ? s.flow_l_min > 0 : on;
  return { spraying: on && flowing, faultLed: on && !flowing };
}

export function entranceLockVisual(s: S): { led: 'red' | 'green'; holdOpen: boolean } {
  return { led: s.mode === 'unlocked' || s.mode === 'hold_open' ? 'green' : 'red', holdOpen: s.mode === 'hold_open' };
}

export function waterValveVisual(s: S): { open: boolean; flowing: boolean } {
  return { open: s.position !== 'closed', flowing: num(s.downstream_l_min) > 0 };
}

export function boilerVisual(s: S, powerW: number): { led: 'off' | 'eco' | 'on'; flame: boolean } {
  const led = s.mode === 'eco' ? 'eco' : s.mode === 'on' ? 'on' : 'off';
  const flame = s.burner === 'on' || (s.burner === undefined && powerW > 0);
  return { led, flame: led !== 'off' && flame };
}

export function smartPlugVisual(s: S): { shed: boolean; shedW: number } {
  return { shed: s.shed === true, shedW: num(s.shed_w) };
}

export const fountainVisual = (s: S) => s.state === 'on' && s.powered !== false;

export function parkDisplayVisual(s: S): { visible: boolean; color: string; message: string } {
  const d = displayVisual(s);
  return s.powered === false ? { ...d, visible: false } : d;
}

export function hvacVisual(s: S): { flow: 'heat' | 'cool' | 'dry' | 'fan' | null; filterBars: 0 | 1 | 2 | 3; boost: boolean; boostRemainingS: number } {
  const flow = s.mode === 'heat' || s.mode === 'cool' || s.mode === 'dry' || s.mode === 'fan' ? s.mode : null;
  const filterBars = Math.max(0, Math.min(3, Math.round(num(s.filter_level)))) as 0 | 1 | 2 | 3;
  return { flow, filterBars, boost: s.boost === true, boostRemainingS: num(s.boost_remaining_s) };
}
