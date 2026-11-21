// Regia · Orologio e autonomia (V22 spec §5.5): simulated time, the Planner's ON/OFF switch, the holds.
import { useEffect, useState } from 'react';
import { JUMP_PRESETS, jumpMessage, speedMessage } from '../../domain/commands';
import {
  AUTONOMY_CONTROL_TOPIC, HOLD_CONTROL_TOPIC, PLANNER_SPEED_LIMIT, SPEED_PRESETS, SPEED_WARNING, autonomyMessage, holdMessage,
  releaseAllMessage,
} from '../../domain/control';
import { useAutonomyStore } from '../../store/autonomy';
import { sendClock } from '../../store/commands';
import { useLiveStore } from '../../store/live';
import { useModelStore } from '../../store/model';
import { ControlError, focusUnit } from './shared';

export function ClockTab() {
  const clock = useLiveStore((s) => s.clock);
  const model = useModelStore((s) => s.model);
  const maxSpeed = model?.complex.clock.max_speed ?? 60;
  const enabled = useAutonomyStore((s) => s.enabled);
  const holds = useAutonomyStore((s) => s.holds);
  const [speed, setSpeed] = useState(clock?.speed ?? 1);
  const [when, setWhen] = useState('');
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { if (clock) setSpeed(clock.speed); }, [clock?.speed]);   // eslint-disable-line react-hooks/exhaustive-deps

  const run = (build: () => { speed: number } | { jump_to: string }) => {
    try { setError(sendClock(build())); } catch (e) { setError((e as Error).message); }
  };
  const commitSpeed = (v: number) => run(() => speedMessage(v, maxSpeed));
  const control = (topic: string, msg: Record<string, unknown>, label: string) => setError(useAutonomyStore.getState().send(topic, msg, label));

  return (
    <div className="debug__tab">
      <h4>Sistema autonomo (MAPE-K)</h4>
      <div className="regia__autonomy">
        <button className={`regia__switch ${enabled === false ? 'is-off' : 'is-on'}`} disabled={enabled === null}
          onClick={() => control(AUTONOMY_CONTROL_TOPIC, autonomyMessage(!enabled), enabled ? 'pausa del Planner' : 'ripresa del Planner')}>
          {enabled === null ? 'Planner non collegato' : enabled ? '● ACCESO — clic per mettere in pausa' : '⏸ IN PAUSA — clic per riaccendere'}
        </button>
        <p className="debug__hint">In pausa il Planner continua a osservare ma non comanda nulla, nemmeno nelle emergenze.</p>
      </div>
      <h4>Attuatori bloccati in manuale ({holds.size})</h4>
      <ul className="regia__list">
        {holds.size === 0 && <li className="debug__hint">nessuno: il Planner gestisce tutto</li>}
        {[...holds].map(([d, h]) => (
          <li key={d}>
            <button className="regia__link" onClick={() => focusUnit(model?.units.find((u) => u.id === d.split('.')[0]))}>{d}</button>
            {h.overridden && <span className="regia__tag">scavalcato da emergenza</span>}
            <button onClick={() => control(HOLD_CONTROL_TOPIC, holdMessage(d, false), `rilascio ${d}`)}>Rilascia</button>
          </li>
        ))}
      </ul>
      {holds.size > 1 && <button onClick={() => control(HOLD_CONTROL_TOPIC, releaseAllMessage(), 'rilascia tutti')}>Rilascia tutti</button>}

      <h4>Velocità del tempo ×{speed}</h4>
      <input type="range" min={1} max={maxSpeed} step={1} value={speed} aria-label="Velocità"
        onChange={(e) => setSpeed(Number(e.target.value))} onPointerUp={() => commitSpeed(speed)} onKeyUp={() => commitSpeed(speed)} />
      <div className="debug__actions">
        {SPEED_PRESETS.filter((v) => v <= maxSpeed).map((v) => (
          <button key={v} className={clock?.speed === v ? 'is-on' : ''} onClick={() => { setSpeed(v); commitSpeed(v); }}>×{v}</button>
        ))}
      </div>
      {speed > PLANNER_SPEED_LIMIT && <p className="regia__warn">⚠ {SPEED_WARNING}</p>}
      <h4>Salta a</h4>
      <div className="debug__actions">
        {JUMP_PRESETS.map(([name, hhmm]) => (
          <button key={name} type="button" onClick={() => run(() => jumpMessage(hhmm))}>{name} {hhmm}</button>
        ))}
      </div>
      <form className="debug__row" onSubmit={(e) => { e.preventDefault(); run(() => jumpMessage(when.length === 16 ? `${when}:00` : when)); }}>
        <input type="datetime-local" step={1} value={when} onChange={(e) => setWhen(e.target.value)} aria-label="Data e ora" />
        <button type="submit" className="primary">Vai</button>
      </form>
      <ControlError local={error} />
    </div>
  );
}
