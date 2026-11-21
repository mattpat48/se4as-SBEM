// Regia (V22 spec §5.5; was the debug panel of V10): scenarios, actuators with manual holds, clock and
// autonomy, and the timeline of the MAPE-K loop. Opens with D.
import { useUiStore, type RegiaTab } from '../store/ui';
import { useWalkStore } from '../store/walk';
import { ActuatorsTab } from './regia/ActuatorsTab';
import { ClockTab } from './regia/ClockTab';
import { ScenariosTab } from './regia/ScenariosTab';
import { TimelineTab } from './regia/TimelineTab';

const TABS: [RegiaTab, string][] = [['scenarios', 'Scenari'], ['actuators', 'Attuatori'], ['clock', 'Orologio e autonomia'], ['timeline', 'Ciclo MAPE-K']];

export function DebugPanel() {
  const inside = useWalkStore((s) => s.active);
  const open = useUiStore((s) => s.debugOpen);
  const tab = useUiStore((s) => s.debugTab);
  const ui = useUiStore.getState();
  if (!open) {
    return <button className="debug-toggle" onClick={() => ui.toggleDebug()} title="Apri la regia">{inside ? '🎬 Regia' : '🎬 Regia (D)'}</button>;
  }
  return (
    <aside className="debug regia" aria-label="Regia">
      <header className="debug__header">
        <div className="segmented" role="tablist">
          {TABS.map(([id, label]) => (
            <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? 'is-on' : ''} onClick={() => ui.setDebugTab(id)}>{label}</button>
          ))}
        </div>
        <button className="debug__close" onClick={() => ui.toggleDebug()} aria-label="Chiudi">×</button>
      </header>
      {tab === 'scenarios' ? <ScenariosTab /> : tab === 'actuators' ? <ActuatorsTab /> : tab === 'clock' ? <ClockTab /> : <TimelineTab />}
    </aside>
  );
}
