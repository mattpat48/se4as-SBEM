// Regia · Attuatori (V22 spec §5.5): every actuator of a unit with one-click controls, its state,
// power, last outcome and the manual-hold padlock.
import { useEffect, useMemo, useState } from 'react';
import { commandFields, type Field } from '../../domain/commands';
import { HOLD_CONTROL_TOPIC, holdMessage, releaseAllMessage } from '../../domain/control';
import type { ActuatorType } from '../../domain/messages';
import { useAutonomyStore } from '../../store/autonomy';
import { useCommandStore, type CommandEntry } from '../../store/commands';
import { useLiveStore } from '../../store/live';
import { useModelStore } from '../../store/model';
import { useUiStore } from '../../store/ui';
import { ControlError, focusUnit } from './shared';

const STATUS_TEXT: Record<CommandEntry['status'], string> = { pending: '…', ok: '✓', rejected: '✗', no_ack: '✗ nessun ack' };
const HIDDEN_STATE = new Set(['boost_duration_s']);

function summary(state: Record<string, unknown> | undefined): string {
  if (!state) return 'in attesa';
  return Object.entries(state).filter(([k]) => !HIDDEN_STATE.has(k))
    .map(([k, v]) => `${k} ${typeof v === 'number' ? Math.round(v * 10) / 10 : String(v)}`).join(' · ');
}

function NumberControl({ field, value, onCommit }: { field: Extract<Field, { type: 'number' }>; value: unknown; onCommit: (v: number) => void }) {
  const cur = typeof value === 'number' ? value : field.min;
  const [v, setV] = useState(cur);
  useEffect(() => setV(cur), [cur]);
  const step = field.integer ? 1 : field.max - field.min > 100 ? 1 : 0.5;
  return (
    <span className="debug__range">
      <input type="range" min={field.min} max={field.max} step={step} value={v} aria-label={field.key}
        onChange={(e) => setV(Number(e.target.value))} onPointerUp={() => onCommit(v)} onKeyUp={() => onCommit(v)} />
      <span className="regia__value">{v}</span>
    </span>
  );
}

function TextControl({ field, onSend }: { field: Field; onSend: (v: string) => void }) {
  const [text, setText] = useState('');
  return (
    <form className="debug__range" onSubmit={(e) => { e.preventDefault(); onSend(text); }}>
      <input type="text" value={text} placeholder={field.key} onChange={(e) => setText(e.target.value)} />
      <button type="submit">Invia</button>
    </form>
  );
}

export function ActuatorsTab() {
  useLiveStore((s) => s.revision);
  const model = useModelStore((s) => s.model);
  const selectedUnit = useUiStore((s) => s.selectedUnit);
  const autoHold = useUiStore((s) => s.autoHold);
  const holds = useAutonomyStore((s) => s.holds);
  const log = useCommandStore((s) => s.log);
  const [error, setError] = useState<string | null>(null);
  const units = useMemo(() => (model?.units ?? []).filter((u) => u.actuators.length > 0), [model]);
  const unit = units.find((u) => u.id === selectedUnit) ?? null;
  const ui = useUiStore.getState();
  const states = useLiveStore.getState().states;

  const send = (deviceId: string, cmd: Record<string, unknown>) => setError(useCommandStore.getState().send(deviceId, cmd));
  const toggleHold = (deviceId: string) =>
    setError(useAutonomyStore.getState().send(HOLD_CONTROL_TOPIC, holdMessage(deviceId, !holds.has(deviceId)), `blocco ${deviceId}`));

  return (
    <div className="debug__tab">
      <div className="debug__row">
        <label>Unità
          <select value={unit?.id ?? ''} onChange={(e) => focusUnit(units.find((u) => u.id === e.target.value))}>
            <option value="">—</option>
            {units.map((u) => <option key={u.id} value={u.id}>{u.id}</option>)}
          </select>
        </label>
        <button disabled={holds.size === 0}
          onClick={() => setError(useAutonomyStore.getState().send(HOLD_CONTROL_TOPIC, releaseAllMessage(), 'rilascia tutti'))}>
          Rilascia tutti ({holds.size})
        </button>
      </div>
      <label className="regia__check">
        <input type="checkbox" checked={autoHold} onChange={(e) => ui.setAutoHold(e.target.checked)} />
        blocca in manuale quando invio un comando
      </label>
      {!unit && <p className="debug__hint">Scegli un'unità qui sopra oppure fai clic su un appartamento, un palazzo o il parco nella scena.</p>}
      {unit && unit.actuators.map((t) => {
        const deviceId = `${unit.id}.${t}`;
        const atype = model!.device_types[t] as ActuatorType;
        const live = states.get(deviceId);
        const hold = holds.get(deviceId);
        const last = log.find((e) => e.deviceId === deviceId);
        const fields = commandFields(atype);
        return (
          <section key={t} className={`regia__device${hold ? ' is-held' : ''}`}>
            <header>
              <button className="regia__name" onClick={() => ui.selectDevice(deviceId)} title="Evidenzia nella scena">{t}</button>
              <span className="regia__state">{summary(live?.state)}{live && live.powerW > 0 ? ` · ${Math.round(live.powerW)} W` : ''}</span>
              {last && <span className={`regia__ack is-${last.status}`} title={last.reason ?? ''}>{STATUS_TEXT[last.status]}</span>}
              <button className={`regia__lock${hold ? ' is-on' : ''}`} onClick={() => toggleHold(deviceId)}
                title={hold ? (hold.overridden ? 'Blocco scavalcato da un\'emergenza: clic per toglierlo' : 'In manuale: clic per ridarlo al Planner') : 'Gestito dal Planner: clic per bloccarlo in manuale'}>
                {hold ? (hold.overridden ? '⚡' : '🔒') : '🔓'}
              </button>
            </header>
            <div className="regia__controls">
              {fields.map((f) => {
                const cur = live?.state[f.key];
                if (f.type === 'enum') {
                  return (
                    <span key={f.key} className="segmented" role="group" aria-label={f.key}>
                      {f.options.map((o) => (
                        <button key={o} className={cur === o ? 'is-on' : ''} onClick={() => send(deviceId, { [f.key]: o })}>{o}</button>
                      ))}
                    </span>
                  );
                }
                if (f.type === 'number') {
                  return <label key={f.key} className="regia__num"><span>{f.key}</span>
                    <NumberControl field={f} value={cur} onCommit={(v) => send(deviceId, { [f.key]: v })} /></label>;
                }
                if (f.type === 'bool') {
                  const on = cur === true;
                  const value = f.key === 'clear' ? true : !on;
                  return <button key={f.key} className={on ? 'is-on' : ''} onClick={() => send(deviceId, { [f.key]: value })}>
                    {f.key === 'clear' ? 'cancella' : `${f.key} ${on ? 'off' : 'on'}`}</button>;
                }
                return <TextControl key={f.key} field={f} onSend={(v) => send(deviceId, { [f.key]: v })} />;
              })}
            </div>
          </section>
        );
      })}
      <ControlError local={error} />
    </div>
  );
}
