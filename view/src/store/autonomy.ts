// Autonomy and manual holds as published by the Planner (Complex/autonomy, retained), plus the
// regia's control requests waiting for their answer on Complex/control/result (V22).
import { create } from 'zustand';
import { ACK_TIMEOUT_MS } from '../domain/commands';
import type { AutonomyMsg, ControlResultMsg } from '../domain/messages';
import { useConnectionStore } from './connection';

export interface HoldView { overridden: boolean; sinceTs: number }

interface AutonomyState {
  /** null until the Planner has published its state. */
  enabled: boolean | null;
  holds: Map<string, HoldView>;
  pending: Map<string, string>;          // request_id -> label
  lastError: string | null;
  onAutonomy(m: AutonomyMsg): void;
  onResult(m: ControlResultMsg): void;
  /** Publishes a control message (it must carry request_id); returns an error text or null. */
  send(topic: string, msg: Record<string, unknown>, label: string): string | null;
  clearError(): void;
}

export const useAutonomyStore = create<AutonomyState>()((set, get) => ({
  enabled: null,
  holds: new Map(),
  pending: new Map(),
  lastError: null,
  onAutonomy: (m) => set({
    enabled: m.enabled,
    holds: new Map(m.holds.map((h) => [h.device_id, { overridden: h.overridden, sinceTs: h.since_ts }])),
  }),
  onResult(m) {
    const label = get().pending.get(m.request_id);
    if (label === undefined) return;
    const pending = new Map(get().pending);
    pending.delete(m.request_id);
    set({ pending, ...(m.status === 'rejected' ? { lastError: `${label}: ${m.reason ?? 'rifiutato'}` } : {}) });
  },
  send(topic, msg, label) {
    const publish = useConnectionStore.getState().publishJson;
    if (!publish) return 'broker non collegato';
    const id = String(msg.request_id);
    publish(topic, msg, 1);
    set({ pending: new Map(get().pending).set(id, label), lastError: null });
    setTimeout(() => {
      if (!get().pending.has(id)) return;
      const pending = new Map(get().pending);
      pending.delete(id);
      set({ pending, lastError: `${label}: nessuna risposta` });
    }, ACK_TIMEOUT_MS);
    return null;
  },
  clearError: () => set({ lastError: null }),
}));
