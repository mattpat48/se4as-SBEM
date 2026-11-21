// The entrance lock (V22 spec §5.4) on the park portone of each building: `locked` keeps people out
// but always lets them out, `hold_open` keeps the portone open. The street portone stays locked (V21, A5).

export interface PortoneRule { allowed: boolean; forcedOpen: boolean; notice: string | null }

export const isParkPortone = (doorId: string) => doorId.endsWith(':park');

/** May the walker toggle the park portone? `outside`: the walker is outdoors; `isOpen`: its current state. */
export function portoneRule(lock: Record<string, unknown> | undefined, outside: boolean, isOpen: boolean): PortoneRule {
  const mode = lock?.mode;
  if (mode === 'hold_open') {
    return isOpen
      ? { allowed: false, forcedOpen: true, notice: 'Portone tenuto aperto dal sistema' }
      : { allowed: true, forcedOpen: true, notice: null };
  }
  if (mode === 'locked' && outside && !isOpen) {
    return { allowed: false, forcedOpen: false, notice: 'Portone chiuso: serratura attiva (sbloccala dalla Regia o usa "Vai a…")' };
  }
  return { allowed: true, forcedOpen: false, notice: null };
}
