// Regia · Scenari (V22 spec §5.5): start and stop the simulator's scenarios from the catalogue.
import { useEffect, useMemo, useState } from 'react';
import { SCENARIO_CONTROL_TOPIC, scenarioStartMessage, scenarioStopMessage, scenarioTargets } from '../../domain/control';
import type { ScenarioCatalogEntry } from '../../domain/messages';
import { useAutonomyStore } from '../../store/autonomy';
import { useLiveStore } from '../../store/live';
import { useModelStore } from '../../store/model';
import { useUiStore } from '../../store/ui';
import { ControlError } from './shared';

const LABEL: Record<string, string> = {
  fire: 'incendio', gas_leak: 'perdita di gas', co_poisoning: 'monossido (caldaia)', water_leak: 'perdita d\'acqua',
  earthquake: 'terremoto', heatwave: 'ondata di caldo', cold_wave: 'ondata di freddo', pollution: 'inquinamento',
  power_peak: 'picco di consumi', storm: 'temporale', solar_surplus: 'eccesso solare', blackout: 'blackout',
  sensor_fault: 'guasto sensore', actuator_fault: 'guasto attuatore', cascade: 'terremoto + gas + incendio',
};

function ParamInput({ entry, name, value, onChange }: { entry: ScenarioCatalogEntry; name: string; value: unknown; onChange: (v: unknown) => void }) {
  const options = entry.enums?.[name];
  if (options) {
    return (
      <select value={String(value ?? '')} onChange={(e) => onChange(e.target.value)}>
        <option value="">—</option>
        {options.map((o) => <option key={o} value={o}>{o}</option>)}
      </select>
    );
  }
  const numeric = typeof entry.params[name] === 'number' || entry.params[name] === null;
  return numeric
    ? <input type="number" value={value === undefined || value === null ? '' : String(value)} placeholder="predefinito"
        onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))} />
    : <input type="text" value={String(value ?? '')} onChange={(e) => onChange(e.target.value)} />;
}

export function ScenariosTab() {
  const catalog = useLiveStore((s) => s.catalog);
  const active = useLiveStore((s) => s.scenarios);
  const model = useModelStore((s) => s.model);
  const selectedUnit = useUiStore((s) => s.selectedUnit);
  const [name, setName] = useState('fire');
  const [target, setTarget] = useState('');
  const [params, setParams] = useState<Record<string, unknown>>({});
  const [error, setError] = useState<string | null>(null);
  const entry = catalog.find((c) => c.scenario === name) ?? catalog[0];

  const targets = useMemo(() => {
    if (!entry || !model) return [];
    const all = scenarioTargets(entry.target_kind, model.units);
    const device = entry.target_kind === 'sensor' || entry.target_kind === 'actuator';
    return device && selectedUnit ? all.filter((t) => t.startsWith(`${selectedUnit}.`)) : all;
  }, [entry, model, selectedUnit]);

  useEffect(() => {
    setParams(Object.fromEntries(Object.entries(entry?.params ?? {}).filter(([, v]) => v !== null)));
    setError(null);
  }, [entry?.scenario]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    setTarget((t) => (targets.includes(t) ? t : selectedUnit && targets.includes(selectedUnit) ? selectedUnit : targets[0] ?? ''));
  }, [targets, selectedUnit]);

  if (catalog.length === 0) return <p className="debug__hint">Il simulatore non ha pubblicato il catalogo degli scenari (versione precedente a V22).</p>;
  const send = (msg: Record<string, unknown>, label: string) => setError(useAutonomyStore.getState().send(SCENARIO_CONTROL_TOPIC, msg, label));

  return (
    <div className="debug__tab">
      <div className="debug__row">
        <label>Scenario
          <select value={entry.scenario} onChange={(e) => setName(e.target.value)}>
            {catalog.map((c) => <option key={c.scenario} value={c.scenario}>{LABEL[c.scenario] ?? c.scenario}</option>)}
          </select>
        </label>
        <label>Bersaglio
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            {targets.map((t) => <option key={t} value={t}>{t === 'complex' ? 'tutto il complesso' : t}</option>)}
          </select>
        </label>
      </div>
      {Object.keys(entry.params).length > 0 && (
        <div className="debug__form">
          {Object.keys(entry.params).map((k) => (
            <label key={k} className="debug__field">
              <span>{k}{entry.required.includes(k) ? ' *' : ''}</span>
              <ParamInput entry={entry} name={k} value={params[k]} onChange={(v) => setParams({ ...params, [k]: v })} />
            </label>
          ))}
        </div>
      )}
      <div className="debug__actions">
        <button className="primary" onClick={() => {
          try { send(scenarioStartMessage(entry, target, params), `avvio ${entry.scenario}`); } catch (e) { setError((e as Error).message); }
        }}>Avvia</button>
      </div>
      <ControlError local={error} />
      <h4>Scenari attivi</h4>
      <ul className="regia__list">
        {active.length === 0 && <li className="debug__hint">nessuno</li>}
        {active.map((sc) => (
          <li key={sc.scenario_id}>
            <span><b>{LABEL[sc.scenario] ?? sc.scenario}</b> · {sc.target === 'complex' ? 'complesso' : sc.target} · da {sc.sim_started_at.slice(11, 16)}</span>
            <button onClick={() => send(scenarioStopMessage(sc.scenario_id), `stop ${sc.scenario}`)}>Stop</button>
          </li>
        ))}
      </ul>
    </div>
  );
}
