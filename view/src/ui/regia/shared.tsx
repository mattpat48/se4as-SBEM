// Small pieces shared by the tabs of the regia (V22).
import { useAutonomyStore } from '../../store/autonomy';
import type { Unit } from '../../domain/messages';
import { useUiStore } from '../../store/ui';

/** Selects a unit and frames it the way the top bar filters do (building, and floor for an apartment). */
export function focusUnit(u: Unit | undefined): void {
  if (!u) return;
  const ui = useUiStore.getState();
  const building = u.kind === 'building' ? u.id : u.attrs.building ?? null;
  if (building) ui.setBuilding(building);
  if (u.kind === 'apartment') ui.setFloor(u.attrs.floor);
  ui.selectUnit(u.id);
}

export function ControlError({ local }: { local?: string | null }) {
  const remote = useAutonomyStore((s) => s.lastError);
  const text = local ?? remote;
  if (!text) return null;
  return <p className="debug__error" role="alert">{text}</p>;
}
