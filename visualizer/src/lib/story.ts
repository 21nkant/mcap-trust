/**
 * What the 3D stage shows at a playhead position, as plain functions of the report.
 * No three.js here, so every claim the scenes make can be tested without a GPU.
 */
import { eventKey, type Bracket, type FrozenView, type Lane, type TfEdge, type Wave } from './model.ts';
import type { EventRow, Report, Status } from './schema.ts';

const clamp = (v: number, a = 0, b = 1) => Math.min(b, Math.max(a, v));

// -- sensors ---------------------------------------------------------------------

/** `idle`: before the first or after the last message. `none`: nothing recorded, or not in the report. */
export type Signal = 'live' | 'quiet' | 'frozen' | 'idle' | 'none';

export function signalAt(lane: Lane | undefined, p: number): Signal {
  if (!lane || lane.presence !== 'recorded') return 'none';
  if (lane.quiet.some((q) => p >= q.from && p < q.to)) return 'quiet';
  if (p < lane.from || p > lane.to) return 'idle';
  return lane.marks.some((m) => m.finding.id === 'STALE001' && p >= m.from && p <= m.to) ? 'frozen' : 'live';
}

/** Topics that feed the two halves of the LiDAR picture. Either one stands in for a missing other. */
export function lidarLanes(all: Lane[]): { scan: Lane | undefined; cloud: Lane | undefined } {
  const of = (type: string) => all.find((l) => l.topic?.type.endsWith(type) && l.topic.messages > 0);
  const scan = of('/LaserScan');
  const cloud = of('/PointCloud2');
  return { scan: scan ?? cloud, cloud: cloud ?? scan };
}

/** Topic rings around the robot. `lanes` are sorted worst first, so the cap never hides a finding before a healthy topic. */
export const MAX_RINGS = 12;
export const ringRadius = (i: number) => 2.7 + i * 0.4;

// -- frozen sensors --------------------------------------------------------------

export type Hold = 'frozen' | 'ended' | 'before' | 'clear';

export function holdAt(v: FrozenView, p: number): Hold {
  if (!v.frozen) return 'clear';
  return p < v.from ? 'before' : p <= v.to ? 'frozen' : 'ended';
}

export const HOLD_TEXT: Record<Exclude<Hold, 'clear'>, string> = { frozen: 'CONTENT FROZEN', ended: 'REPEAT ENDED', before: 'BEFORE THE REPEAT' };

/** A stream without a finding is "not flagged", never "healthy". */
export const unflagged = (check: Status | undefined) => (!check || check === 'not_evaluable' ? 'NOT EVALUATED' : 'NOT FLAGGED');

export const repeatsAt = (v: FrozenView, p: number) => (p < v.from ? 0 : Math.round(v.repeats * clamp((p - v.from) / Math.max(1e-9, v.to - v.from))));

// -- clocks ----------------------------------------------------------------------

/** Limit with the sign of the deviation it bounds, or null when it is no level on this axis. */
export const signedLimit = (w: Wave) => (w.limit === null ? null : w.unit === 'x' ? w.limit : Math.sign(w.peak || 1) * w.limit);

export function outside(w: Wave, v: number): boolean {
  const limit = signedLimit(w);
  if (limit === null) return Math.abs(v - w.baseline) > Math.abs(w.peak - w.baseline) * 0.2;
  return w.unit === 'x' ? v < limit : Math.abs(v) > Math.abs(limit);
}

/** Scales a wave's values to 0..1, with its baseline, peak and limit all in range. */
export function waveScale(w: Wave): (v: number) => number {
  const vals = [w.baseline, w.peak, signedLimit(w) ?? w.baseline];
  let [lo, hi] = [Math.min(...vals), Math.max(...vals)];
  if (hi - lo < 1e-9) [lo, hi] = [lo - 1, hi + 1];
  return (v) => (v - lo) / (hi - lo);
}

/** Frames in columns by distance from a root. Coordinates run from -1 to 1. */
export function tfLayout(edges: Pick<TfEdge, 'parent' | 'child'>[]): Map<string, { x: number; y: number }> {
  const depth = new Map<string, number>();
  for (const e of edges) if (!edges.some((o) => o.child === e.parent)) depth.set(e.parent, 0);
  if (!depth.size && edges[0]) depth.set(edges[0].parent, 0); // a cycle has no root
  for (let i = 0; i < edges.length; i++) {
    for (const e of edges) {
      const d = depth.get(e.parent);
      if (d !== undefined && !depth.has(e.child)) depth.set(e.child, d + 1);
    }
  }
  for (const e of edges) for (const f of [e.parent, e.child]) if (!depth.has(f)) depth.set(f, 0);
  const cols = Math.max(...depth.values(), 1);
  const pos = new Map<string, { x: number; y: number }>();
  for (let d = 0; d <= cols; d++) {
    const names = [...depth].filter(([, v]) => v === d).map(([k]) => k);
    names.forEach((n, i) => pos.set(n, { x: (2 * d) / cols - 1, y: 1 - (2 * (i + 1)) / (names.length + 1) }));
  }
  return pos;
}

// -- diff ------------------------------------------------------------------------

/** Seconds of screen time: runs apart, snapping together, replaying from the shared event, at rest. */
export const HOLD = 0.9;
export const SNAP = 0.7;
export const REPLAY = 2.6;
export const TOTAL = HOLD + SNAP + REPLAY;

export interface EventMark {
  /** Seconds after the anchor event. */
  at: number;
  label: string;
  anchor: boolean;
  missing: boolean;
}

export interface Race {
  /** Measured seconds from the anchor to the end event, or null when no duration starts at the anchor. */
  span: { baseline: number; candidate: number; end: string; failed: boolean } | null;
  marks: { baseline: EventMark[]; candidate: EventMark[] };
  /** Seconds after the anchor that the replay covers. */
  from: number;
  to: number;
}

/** Marks drawn per run. More would overlap; the metrics table has them all. */
export const MAX_MARKS = 24;

export function race(report: Report, pairs: Bracket[], anchor: string | null): Race | null {
  const events = report.events ?? [];
  const a = events.find((e) => eventKey(e) === anchor);
  if (!a || a.baseline_s === null || a.candidate_s === null) return null;
  const zero = { baseline: a.baseline_s, candidate: a.candidate_s };
  const mine = pairs.filter((b) => eventKey(b.start) === anchor && b.row.baseline! >= 0 && b.row.candidate! >= 0);
  const b = mine.find((x) => x.row.status === 'fail') ?? mine[0];
  const span = b ? { baseline: b.row.baseline!, candidate: b.row.candidate!, end: b.end.event, failed: b.row.status === 'fail' } : null;

  const count = new Map<string, number>();
  for (const e of events) count.set(e.event, (count.get(e.event) ?? 0) + 1);
  const label = (e: EventRow) => (count.get(e.event)! > 1 ? `${e.event} #${e.occurrence}` : e.event);
  const marks = (side: 'baseline' | 'candidate'): EventMark[] =>
    events
      .flatMap((e) => {
        const own = e[`${side}_s`];
        const other = side === 'baseline' ? 'candidate' : 'baseline';
        const v = own !== null ? own - zero[side] : e[`${other}_s`] !== null ? e[`${other}_s`]! - zero[other] : null;
        return v === null ? [] : [{ at: v, label: label(e), anchor: e === a, missing: own === null }];
      })
      .sort((x, y) => Math.abs(x.at) - Math.abs(y.at)) // nearest the anchor first
      .slice(0, MAX_MARKS)
      .sort((x, y) => x.at - y.at);
  const all = { baseline: marks('baseline'), candidate: marks('candidate') };
  const reach = span ? Math.max(span.baseline, span.candidate) : 0;
  if (reach > 0) return { span, marks: all, from: -0.25 * reach, to: 1.12 * reach };
  let [lo, hi] = [0, 0];
  for (const m of [...all.baseline, ...all.candidate]) [lo, hi] = [Math.min(lo, m.at), Math.max(hi, m.at)];
  const len = hi - lo || 1;
  return { span: null, marks: all, from: lo - len * 0.05, to: hi + len * 0.05 };
}

/** Track length between the anchor and the slower run's end event. */
export const TRACK = 6;

/**
 * Where a robot is `s` seconds after the anchor event. With a measured duration it slows evenly and
 * comes to rest exactly when its own end event was logged; otherwise it rolls at a steady speed.
 */
export function trackX(r: Race, side: 'baseline' | 'candidate', s: number): number {
  const reach = r.span ? Math.max(r.span.baseline, r.span.candidate) : 0;
  if (!r.span || reach <= 0) return (s / Math.max(1e-9, r.to - r.from)) * TRACK * 1.6;
  const v = (2 * TRACK) / reach; // the same speed for both at the anchor
  const d = r.span[side];
  if (s <= 0) return v * s;
  if (d <= 0) return 0;
  const u = Math.min(s, d);
  return v * u - (v * u * u) / (2 * d);
}

type Point = { x: number; y: number; z: number };

/**
 * One step of a camera move from `at` towards `to`. It turns around the vertical axis and keeps its
 * distance, so a move to the far side swings around the scene and never cuts through it.
 */
export function swing(at: Point, to: Point, k: number): Point {
  const a = Math.atan2(at.z, at.x);
  const turn = Math.atan2(to.z, to.x) - a;
  const angle = a + Math.atan2(Math.sin(turn), Math.cos(turn)) * k;
  const r = Math.hypot(at.x, at.z);
  const radius = r + (Math.hypot(to.x, to.z) - r) * k;
  return { x: Math.cos(angle) * radius, y: at.y + (to.y - at.y) * k, z: Math.sin(angle) * radius };
}

const spring = (t: number) => (t <= 0 ? 0 : 1 - Math.exp(-6.5 * t) * (Math.cos(9 * t) + 0.72 * Math.sin(9 * t)));

/** Stage of the comparison `clock` seconds after it started. */
export function raceAt(r: Race, clock: number) {
  const k = clamp((clock - HOLD - SNAP) / REPLAY);
  return {
    /** 0 with the runs apart, 1 when they share an origin. Overshoots a little on the way. */
    snap: clock >= HOLD + SNAP + REPLAY ? 1 : spring((clock - HOLD) / SNAP),
    /** Age of the shockwave in seconds, or null when there is none. */
    shock: clock > HOLD + 0.18 && clock < HOLD + 1.9 ? clock - HOLD - 0.18 : null,
    /** Seconds after the anchor event. */
    s: r.from + (r.to - r.from) * k,
    done: k >= 1,
  };
}
