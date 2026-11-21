// The MAPE-K timeline of the regia (V22): a thin store over the pure reducer in domain/timeline.
import { create } from 'zustand';
import { emptyTimeline, reduceTimeline, type TimelineEvent, type TimelineState } from '../domain/timeline';

interface TimelineStore {
  state: TimelineState;
  push(e: TimelineEvent, nowMs: number): void;
  reset(): void;
}

export const useTimelineStore = create<TimelineStore>()((set, get) => ({
  state: emptyTimeline(),
  push(e, nowMs) {
    const next = reduceTimeline(get().state, e, nowMs);
    if (next !== get().state) set({ state: next });
  },
  reset: () => set({ state: emptyTimeline() }),
}));
