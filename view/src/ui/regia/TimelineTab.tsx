// Regia · Ciclo MAPE-K (V22 spec §5.5): what the manager saw, decided and did, newest first.
import { formatSimTime, simNowMs } from '../../domain/clock';
import { useLiveStore } from '../../store/live';
import { useModelStore } from '../../store/model';
import { useTimelineStore } from '../../store/timeline';
import { useUiStore } from '../../store/ui';
import { focusUnit } from './shared';

export function TimelineTab() {
  const entries = useTimelineStore((s) => s.state.entries);
  const onlySelected = useUiStore((s) => s.timelineOnlySelected);
  const selectedUnit = useUiStore((s) => s.selectedUnit);
  const clock = useLiveStore((s) => s.clock);
  const model = useModelStore((s) => s.model);
  const shown = onlySelected && selectedUnit ? entries.filter((e) => e.unitId === selectedUnit) : entries;
  const time = (at: number) => (clock ? formatSimTime(simNowMs(clock, at)).slice(11, 19) : new Date(at).toLocaleTimeString('it-IT'));

  return (
    <div className="debug__tab">
      <label className="regia__check">
        <input type="checkbox" checked={onlySelected} onChange={(e) => useUiStore.getState().setTimelineOnlySelected(e.target.checked)} />
        solo l'unità selezionata{selectedUnit ? ` (${selectedUnit})` : ''}
      </label>
      <ol className="regia__timeline">
        {shown.length === 0 && <li className="debug__hint">Ancora niente: avvia uno scenario o comanda un attuatore.</li>}
        {shown.map((e) => (
          <li key={e.id} className={`is-${e.kind}${e.ok === false ? ' is-bad' : ''}`}>
            <time>{time(e.at)}</time>
            <button className="regia__link" disabled={e.unitId === '—'}
              onClick={() => focusUnit(model?.units.find((u) => u.id === e.unitId))}>{e.unitId}</button>
            <span>{e.text}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}
