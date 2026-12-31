import type { Bracket } from '../lib/model.ts';
import type { Report } from '../lib/schema.ts';
import type { ViewId } from '../lib/views.ts';
import { clocksSet } from './clocks.ts';
import { diffSet } from './diff.ts';
import { frozenSet } from './frozen.ts';
import type { Stagehand, StageSet } from './kit.ts';
import { scanSet } from './scan.ts';
import { timelineSet } from './timeline.ts';
import { verdictSet } from './verdict.ts';

export interface Scene {
  view: ViewId;
  report: Report;
  side: string;
  selected: number | null;
  pairs: Bracket[];
  anchor: string | null;
}

export function buildSet(s: Scene, hand: Stagehand, pixels: () => number): StageSet {
  switch (s.view) {
    case 'scan': return scanSet(s.report, s.side, hand);
    case 'timeline': return timelineSet(s.report, s.side, hand);
    case 'frozen': return frozenSet(s.report, s.side, s.selected, hand, pixels);
    case 'clocks': return clocksSet(s.report, s.side, hand);
    case 'diff': return diffSet(s.report, s.pairs, s.anchor, hand);
    case 'verdict': return verdictSet(s.report, s.side, hand);
  }
}

/** How strongly the point cloud shows behind each view. */
export const CLOUD: Record<ViewId, number> = { scan: 0, timeline: 1, frozen: 0.55, clocks: 0.4, diff: 0, verdict: 0.8 };
/** Distance the floor and scenery have rolled at a playhead position. */
export const TRAVEL: Record<ViewId, number> = { scan: 0, timeline: 60, frozen: 90, clocks: 60, diff: 0, verdict: 60 };
