// Message types of the Complex/… contract (Monitor v2 spec §7.3) and their validators.
// Validators never throw: they return a typed object or null.

export interface RawMsg { device_id: string; value: number; unit: string; timestamp: number; sim_time: string }
export interface StateMsg { device_id: string; state: Record<string, unknown>; power_w: number; timestamp: number; sim_time?: string }
export interface AckMsg { cmd_id: string | null; status: 'ok' | 'rejected'; state?: Record<string, unknown>; reason?: string; timestamp: number }
export interface ClockMsg { sim_time: string; speed: number; timestamp: number }
export interface ActiveScenario {
  scenario_id: string; scenario: string; target: string; params: Record<string, unknown>;
  started_at: number; sim_started_at: string;
}
export type ScenarioTargetKind = 'apartment' | 'complex' | 'complex_or_building' | 'sensor' | 'actuator';
export interface ScenarioCatalogEntry {
  scenario: string; target_kind: ScenarioTargetKind; params: Record<string, number | string | null>; required: string[];
  enums?: Record<string, string[]>;
}
export interface ScenariosMsg { active: ActiveScenario[]; catalog: ScenarioCatalogEntry[] }

export type CommandRule = { enum: string[] } | { min: number; max: number; integer?: boolean } | { string: true } | { bool: true };
export interface SensorType { kind: 'sensor'; unit: string; valid_range: [number, number]; rest_value: number | null }
export interface ActuatorType { kind: 'actuator'; commands: Record<string, CommandRule>; default: Record<string, unknown>; essential: boolean }

export type UnitKind = 'building' | 'apartment' | 'stairwell' | 'park' | 'charger';
export interface Unit {
  id: string; kind: UnitKind; area: string; sensors: string[]; actuators: string[];
  attrs: Record<string, any>; adjacent: string[];
}
export interface Rect { x_m: number; y_m: number; width_m: number; depth_m: number }
export interface ComplexModelMsg {
  complex: { name: string; lat: number | null; lon: number | null; sampling_period_s: number; clock: { max_speed: number } };
  device_types: Record<string, SensorType | ActuatorType>;
  units: Unit[];
  layouts: { park: Rect; parking: Rect };
}

type Obj = Record<string, unknown>;
const isObj = (x: unknown): x is Obj => typeof x === 'object' && x !== null && !Array.isArray(x);
const isNum = (x: unknown): x is number => typeof x === 'number' && Number.isFinite(x);
const isStr = (x: unknown): x is string => typeof x === 'string';
const isStrArray = (x: unknown): x is string[] => Array.isArray(x) && x.every(isStr);
const isNumOrNull = (x: unknown): x is number | null => x === null || isNum(x);

const decoder = new TextDecoder();
const toText = (payload: Uint8Array | string) => (typeof payload === 'string' ? payload : decoder.decode(payload));

/** Parses a JSON payload; `undefined` when it is not JSON. */
export function decodeJson(payload: Uint8Array | string): unknown {
  try {
    return JSON.parse(toText(payload));
  } catch {
    return undefined;
  }
}

export function parseRaw(x: unknown): RawMsg | null {
  if (!isObj(x) || !isStr(x.device_id) || !isNum(x.value) || !isStr(x.unit) || !isNum(x.timestamp) || !isStr(x.sim_time)) return null;
  return { device_id: x.device_id, value: x.value, unit: x.unit, timestamp: x.timestamp, sim_time: x.sim_time };
}

export function parseState(x: unknown): StateMsg | null {
  if (!isObj(x) || !isStr(x.device_id) || !isObj(x.state) || !isNum(x.power_w) || !isNum(x.timestamp)) return null;
  if (x.sim_time !== undefined && !isStr(x.sim_time)) return null;
  const msg: StateMsg = { device_id: x.device_id, state: x.state, power_w: x.power_w, timestamp: x.timestamp };
  if (isStr(x.sim_time)) msg.sim_time = x.sim_time;
  return msg;
}

export function parseAck(x: unknown): AckMsg | null {
  if (!isObj(x) || !(x.cmd_id === null || isStr(x.cmd_id)) || (x.status !== 'ok' && x.status !== 'rejected') || !isNum(x.timestamp)) return null;
  if ((x.state !== undefined && !isObj(x.state)) || (x.reason !== undefined && !isStr(x.reason))) return null;
  const msg: AckMsg = { cmd_id: x.cmd_id, status: x.status, timestamp: x.timestamp };
  if (isObj(x.state)) msg.state = x.state;
  if (isStr(x.reason)) msg.reason = x.reason;
  return msg;
}

export function parseClock(x: unknown): ClockMsg | null {
  if (!isObj(x) || !isStr(x.sim_time) || !isNum(x.speed) || !isNum(x.timestamp)) return null;
  return { sim_time: x.sim_time, speed: x.speed, timestamp: x.timestamp };
}

function parseActiveScenario(x: unknown): ActiveScenario | null {
  if (!isObj(x) || !isStr(x.scenario_id) || !isStr(x.scenario) || !isStr(x.target) || !isObj(x.params)
    || !isNum(x.started_at) || !isStr(x.sim_started_at)) return null;
  return { scenario_id: x.scenario_id, scenario: x.scenario, target: x.target, params: x.params,
    started_at: x.started_at, sim_started_at: x.sim_started_at };
}

const TARGET_KINDS: readonly string[] = ['apartment', 'complex', 'complex_or_building', 'sensor', 'actuator'];

function parseCatalogEntry(x: unknown): ScenarioCatalogEntry | null {
  if (!isObj(x) || !isStr(x.scenario) || !isStr(x.target_kind) || !TARGET_KINDS.includes(x.target_kind)
    || !isObj(x.params) || !isStrArray(x.required)) return null;
  if (!Object.values(x.params).every((v) => v === null || isNum(v) || isStr(v))) return null;
  const entry: ScenarioCatalogEntry = { scenario: x.scenario, target_kind: x.target_kind as ScenarioTargetKind,
    params: x.params as Record<string, number | string | null>, required: x.required };
  if (x.enums !== undefined) {
    if (!isObj(x.enums) || !Object.values(x.enums).every(isStrArray)) return null;
    entry.enums = x.enums as Record<string, string[]>;
  }
  return entry;
}

export function parseScenarios(x: unknown): ScenariosMsg | null {
  if (!isObj(x) || !Array.isArray(x.active)) return null;
  const active = x.active.map(parseActiveScenario);
  if (!active.every((a): a is ActiveScenario => a !== null)) return null;
  if (x.catalog === undefined) return { active, catalog: [] };
  if (!Array.isArray(x.catalog)) return null;
  const catalog = x.catalog.map(parseCatalogEntry);
  return catalog.every((c): c is ScenarioCatalogEntry => c !== null) ? { active, catalog } : null;
}

function isRect(x: unknown): x is Rect {
  return isObj(x) && isNum(x.x_m) && isNum(x.y_m) && isNum(x.width_m) && isNum(x.depth_m);
}

function isDeviceType(x: unknown): x is SensorType | ActuatorType {
  if (!isObj(x)) return false;
  if (x.kind === 'sensor') {
    return isStr(x.unit) && Array.isArray(x.valid_range) && x.valid_range.length === 2
      && x.valid_range.every(isNum) && isNumOrNull(x.rest_value);
  }
  if (x.kind === 'actuator') return isObj(x.commands) && isObj(x.default) && typeof x.essential === 'boolean';
  return false;
}

const UNIT_KINDS: readonly string[] = ['building', 'apartment', 'stairwell', 'park', 'charger'];

function isUnit(x: unknown): x is Unit {
  return isObj(x) && isStr(x.id) && isStr(x.kind) && UNIT_KINDS.includes(x.kind) && isStr(x.area)
    && isStrArray(x.sensors) && isStrArray(x.actuators) && isObj(x.attrs) && isStrArray(x.adjacent);
}

export function parseModel(x: unknown): ComplexModelMsg | null {
  if (!isObj(x) || !isObj(x.complex) || !isObj(x.device_types) || !Array.isArray(x.units) || !isObj(x.layouts)) return null;
  const c = x.complex;
  if (!isNum(c.sampling_period_s) || c.sampling_period_s <= 0 || !isStr(c.name) || !isNumOrNull(c.lat ?? null)
    || !isNumOrNull(c.lon ?? null) || !isObj(c.clock) || !isNum(c.clock.max_speed)) return null;
  if (!Object.values(x.device_types).every(isDeviceType) || !x.units.every(isUnit)) return null;
  if (!isRect(x.layouts.park) || !isRect(x.layouts.parking)) return null;
  return {
    complex: { name: c.name, lat: (c.lat ?? null) as number | null, lon: (c.lon ?? null) as number | null,
      sampling_period_s: c.sampling_period_s, clock: { max_speed: c.clock.max_speed } },
    device_types: x.device_types as Record<string, SensorType | ActuatorType>,
    units: x.units,
    layouts: { park: x.layouts.park, parking: x.layouts.parking },
  };
}

/** `Complex/status/<service>` carries plain text, not JSON. */
export function parseStatus(payload: Uint8Array | string): 'online' | 'offline' | null {
  const text = toText(payload).trim();
  return text === 'online' || text === 'offline' ? text : null;
}

// ---------------------------------------------------------------- V22: manager and regia contract

export interface HoldInfo { device_id: string; since_ts: number; overridden: boolean }
export interface AutonomyMsg { enabled: boolean; holds: HoldInfo[]; timestamp: number }
export interface RiskMsg { area: string; unit_id: string; risk: string; severity: number; timestamp: number }
/** A plan of Complex/plan, reduced to what the timeline shows (`commands` = number of commands sent). */
export interface PlanMsg {
  tier: 1 | 2; mode: string; unit_id: string; timestamp: number; commands: number;
  hazard?: string; cleared_hazard?: string; selected_plan?: string;
}
export interface CommandOutcome { unit_id: string; device: string; command: Record<string, unknown>; result: string }
export interface ExecutionMsg { plan_id: string; tier: number; unit_id: string; status: string; commands_sent: CommandOutcome[]; timestamp: number }
export interface FaultInfo { mode: string; details?: string; timestamp: number }
export interface FaultsMsg { faults: Record<string, FaultInfo>; timestamp: number }
export interface ControlResultMsg { request_id: string; topic: string; status: 'ok' | 'rejected'; reason?: string; timestamp: number }

export function parseAutonomy(x: unknown): AutonomyMsg | null {
  if (!isObj(x) || typeof x.enabled !== 'boolean' || !Array.isArray(x.holds) || !isNum(x.timestamp)) return null;
  const holds: HoldInfo[] = [];
  for (const h of x.holds) {
    if (!isObj(h) || !isStr(h.device_id) || !isNum(h.since_ts) || typeof h.overridden !== 'boolean') return null;
    holds.push({ device_id: h.device_id, since_ts: h.since_ts, overridden: h.overridden });
  }
  return { enabled: x.enabled, holds, timestamp: x.timestamp };
}

export function parseRisk(x: unknown): RiskMsg | null {
  if (!isObj(x) || !isStr(x.area) || !isStr(x.unit_id) || !isStr(x.risk) || !isNum(x.severity) || !isNum(x.timestamp)) return null;
  return { area: x.area, unit_id: x.unit_id, risk: x.risk, severity: x.severity, timestamp: x.timestamp };
}

export function parsePlan(x: unknown): PlanMsg | null {
  if (!isObj(x) || (x.tier !== 1 && x.tier !== 2) || !isStr(x.mode) || !isStr(x.unit_id) || !isNum(x.timestamp)) return null;
  const sent = x.commands_sent;
  const commands = Array.isArray(sent) ? sent.length : isObj(sent) ? Object.keys(sent).length : 0;
  const msg: PlanMsg = { tier: x.tier, mode: x.mode, unit_id: x.unit_id, timestamp: x.timestamp, commands };
  if (isStr(x.hazard)) msg.hazard = x.hazard;
  if (isStr(x.cleared_hazard)) msg.cleared_hazard = x.cleared_hazard;
  if (isStr(x.selected_plan)) msg.selected_plan = x.selected_plan;
  return msg;
}

export function parseExecution(x: unknown): ExecutionMsg | null {
  if (!isObj(x) || !isStr(x.plan_id) || !isNum(x.tier) || !isStr(x.unit_id) || !isStr(x.status)
    || !Array.isArray(x.commands_sent) || !isNum(x.timestamp)) return null;
  const out: CommandOutcome[] = [];
  for (const c of x.commands_sent) {
    if (!isObj(c) || !isStr(c.unit_id) || !isStr(c.device) || !isObj(c.command) || !isStr(c.result)) return null;
    out.push({ unit_id: c.unit_id, device: c.device, command: c.command, result: c.result });
  }
  return { plan_id: x.plan_id, tier: x.tier, unit_id: x.unit_id, status: x.status, commands_sent: out, timestamp: x.timestamp };
}

export function parseFaults(x: unknown): FaultsMsg | null {
  if (!isObj(x) || !isObj(x.faults) || !isNum(x.timestamp)) return null;
  const faults: Record<string, FaultInfo> = {};
  for (const [dev, f] of Object.entries(x.faults)) {
    if (!isObj(f) || !isStr(f.mode) || !isNum(f.timestamp) || (f.details !== undefined && !isStr(f.details))) return null;
    faults[dev] = isStr(f.details) ? { mode: f.mode, details: f.details, timestamp: f.timestamp } : { mode: f.mode, timestamp: f.timestamp };
  }
  return { faults, timestamp: x.timestamp };
}

export function parseControlResult(x: unknown): ControlResultMsg | null {
  if (!isObj(x) || !isStr(x.request_id) || !isStr(x.topic) || (x.status !== 'ok' && x.status !== 'rejected') || !isNum(x.timestamp)) return null;
  const msg: ControlResultMsg = { request_id: x.request_id, topic: x.topic, status: x.status, timestamp: x.timestamp };
  if (isStr(x.reason)) msg.reason = x.reason;
  return msg;
}
