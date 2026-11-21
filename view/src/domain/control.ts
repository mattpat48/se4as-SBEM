// Control messages of the regia (V22 spec §5.1): scenarios, autonomy, manual holds. Every message
// carries a request_id; the answer arrives on Complex/control/result.
import type { ScenarioCatalogEntry, ScenarioTargetKind, Unit } from './messages';

export const SCENARIO_CONTROL_TOPIC = 'Complex/control/scenario';
export const AUTONOMY_CONTROL_TOPIC = 'Complex/control/autonomy';
export const HOLD_CONTROL_TOPIC = 'Complex/control/hold';
export const SPEED_PRESETS = [1, 10, 60, 300, 600] as const;
/** Above this speed the Planner (real-time cycles) lags behind the simulated world. */
export const PLANNER_SPEED_LIMIT = 60;
export const SPEED_WARNING = 'Il Planner reagisce in tempo reale: per le emergenze usa ×1–×10';

export function newRequestId(): string {
  return globalThis.crypto?.randomUUID ? globalThis.crypto.randomUUID()
    : `${Date.now().toString(16)}-${Math.random().toString(16).slice(2)}`;
}

/** Start message; throws with an Italian reason when the target or a required parameter is missing. */
export function scenarioStartMessage(entry: ScenarioCatalogEntry, target: string, params: Record<string, unknown>) {
  if (!target) throw new Error('scegli un bersaglio');
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(params)) if (v !== null && v !== undefined && v !== '') out[k] = v;
  for (const k of entry.required) if (!(k in out)) throw new Error(`parametro obbligatorio: ${k}`);
  return { request_id: newRequestId(), action: 'start' as const, scenario: entry.scenario, target, params: out };
}

export const scenarioStopMessage = (scenarioId: string) =>
  ({ request_id: newRequestId(), action: 'stop' as const, scenario_id: scenarioId });
export const autonomyMessage = (enabled: boolean) => ({ request_id: newRequestId(), enabled });
export const holdMessage = (deviceId: string, hold: boolean) => ({ request_id: newRequestId(), device_id: deviceId, hold });
export const releaseAllMessage = () => ({ request_id: newRequestId(), release_all: true as const });

type UnitLike = Pick<Unit, 'id' | 'kind' | 'sensors' | 'actuators'>;

/** Valid targets of a scenario kind, in model order. */
export function scenarioTargets(kind: ScenarioTargetKind, units: UnitLike[]): string[] {
  switch (kind) {
    case 'apartment': return units.filter((u) => u.kind === 'apartment').map((u) => u.id);
    case 'complex': return ['complex'];
    case 'complex_or_building': return ['complex', ...units.filter((u) => u.kind === 'building').map((u) => u.id)];
    case 'sensor': return units.flatMap((u) => u.sensors.map((t) => `${u.id}.${t}`));
    case 'actuator': return units.flatMap((u) => u.actuators.map((t) => `${u.id}.${t}`));
  }
}
