// Timeline of the MAPE-K loop for the regia (V22 spec §5.5): risk → plan → command → outcome → recovery.
// A pure reducer: only changes become entries, retained messages older than STALE_S are ignored.
import type { AutonomyMsg, ExecutionMsg, FaultsMsg, PlanMsg, RiskMsg } from './messages';

export type TimelineKind = 'risk' | 'risk_cleared' | 'plan' | 'command' | 'fault' | 'fault_cleared' | 'autonomy' | 'hold' | 'no_action';
export interface TimelineEntry { id: string; at: number; unitId: string; kind: TimelineKind; text: string; ok?: boolean }
export type TimelineEvent =
  | { type: 'risk'; msg: RiskMsg }
  | { type: 'plan'; msg: PlanMsg }
  | { type: 'execution'; msg: ExecutionMsg }
  | { type: 'faults'; unitId: string; msg: FaultsMsg }
  | { type: 'autonomy'; msg: AutonomyMsg };

export interface TimelineState {
  entries: TimelineEntry[];
  seq: number;
  risks: Record<string, number>;                     // "unit|risk" -> last severity
  faults: Record<string, Record<string, string>>;    // unit -> device -> mode
  autonomy: { enabled: boolean; holds: Record<string, boolean> } | null;   // holds: device -> overridden
}

export const TIMELINE_MAX = 200;
export const STALE_S = 120;

export const emptyTimeline = (): TimelineState => ({ entries: [], seq: 0, risks: {}, faults: {}, autonomy: null });

const RESULT_TEXT: Record<string, string> = { ok: '✓', no_ack: '✗ nessun ack', rejected: '✗ rifiutato', skipped: '· saltato (manuale)' };
const unitOfDevice = (deviceId: string) => deviceId.slice(0, deviceId.indexOf('.'));
const cmdText = (c: Record<string, unknown>) => Object.entries(c).map(([k, v]) => `${k} ${String(v)}`).join(', ');

export function reduceTimeline(s: TimelineState, e: TimelineEvent, nowMs: number, max = TIMELINE_MAX): TimelineState {
  const fresh: Omit<TimelineEntry, 'id'>[] = [];
  const add = (unitId: string, kind: TimelineKind, text: string, ok?: boolean) =>
    fresh.push(ok === undefined ? { at: nowMs, unitId, kind, text } : { at: nowMs, unitId, kind, text, ok });
  let next: TimelineState = s;
  const ts = 'msg' in e ? e.msg.timestamp : 0;
  if (e.type !== 'faults' && e.type !== 'autonomy' && nowMs / 1000 - ts > STALE_S) return s;

  switch (e.type) {
    case 'risk': {
      const key = `${e.msg.unit_id}|${e.msg.risk}`;
      const prev = s.risks[key];
      if (prev === e.msg.severity || (prev === undefined && e.msg.severity === 0)) break;
      next = { ...s, risks: { ...s.risks, [key]: e.msg.severity } };
      if (e.msg.severity > 0) {
        add(e.msg.unit_id, 'risk', `⚠ rischio ${e.msg.risk} (${e.msg.severity}) in ${e.msg.unit_id}`);
        if (s.autonomy && !s.autonomy.enabled) add(e.msg.unit_id, 'no_action', 'rischio rilevato · nessuna azione (Planner in pausa)');
      } else {
        add(e.msg.unit_id, 'risk_cleared', `✓ rischio ${e.msg.risk} rientrato in ${e.msg.unit_id}`, true);
      }
      break;
    }
    case 'plan': {
      const p = e.msg;
      if (p.tier === 2 && p.commands === 0) break;
      const what = p.mode === 'safety_restored' ? `↺ ripristino dopo ${p.cleared_hazard ?? 'emergenza'}`
        : p.tier === 1 ? `▶ piano Tier 1 · ${p.hazard ?? p.mode}` : `▶ piano Tier 2 · ${p.selected_plan ?? p.mode}`;
      add(p.unit_id, 'plan', `${what} · ${p.commands} comandi`);
      break;
    }
    case 'execution':
      for (const c of e.msg.commands_sent) {
        add(c.unit_id, 'command', `${c.device}: ${cmdText(c.command)} ${RESULT_TEXT[c.result] ?? c.result}`,
          c.result === 'ok' || c.result === 'skipped');
      }
      break;
    case 'faults': {
      const prev = s.faults[e.unitId] ?? {};
      const cur = Object.fromEntries(Object.entries(e.msg.faults).map(([d, f]) => [d, f.mode]));
      for (const [d, mode] of Object.entries(cur)) if (prev[d] !== mode) add(e.unitId, 'fault', `✗ guasto ${mode} su ${d}`, false);
      for (const d of Object.keys(prev)) if (!(d in cur)) add(e.unitId, 'fault_cleared', `✓ guasto su ${d} rientrato`, true);
      next = { ...s, faults: { ...s.faults, [e.unitId]: cur } };
      break;
    }
    case 'autonomy': {
      const holds = Object.fromEntries(e.msg.holds.map((h) => [h.device_id, h.overridden]));
      const prev = s.autonomy;
      next = { ...s, autonomy: { enabled: e.msg.enabled, holds } };
      if (!prev) break;                                   // first message: baseline only
      if (prev.enabled !== e.msg.enabled) add('—', 'autonomy', e.msg.enabled ? '● Sistema autonomo acceso' : '⏸ Sistema autonomo in pausa');
      for (const [d, over] of Object.entries(holds)) {
        if (!(d in prev.holds)) add(unitOfDevice(d), 'hold', `🔒 ${d} bloccato a mano`);
        else if (over && !prev.holds[d]) add(unitOfDevice(d), 'hold', `⚡ blocco di ${d} scavalcato da emergenza`);
      }
      for (const d of Object.keys(prev.holds)) if (!(d in holds)) add(unitOfDevice(d), 'hold', `🔓 blocco di ${d} rimosso`);
      break;
    }
  }
  if (fresh.length === 0) return next;
  let seq = next.seq;
  const made = fresh.map((f) => ({ ...f, id: `t${++seq}` })).reverse();
  return { ...next, seq, entries: [...made, ...next.entries].slice(0, max) };
}
