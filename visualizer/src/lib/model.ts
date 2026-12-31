/** Everything the views draw, derived from a report. No topic, frame or event name appears here. */

import type { CheckRow, ComparisonRow, CrcTally, EventRow, Finding, Recording, Report, Status, TopicRow } from './schema.ts';
import { evidenceMs, evidenceNum, evidenceStr, fraction, ms, type Span } from './time.ts';

export const spanOf = (r: Recording): Span => ({ start: BigInt(r.start_ns ?? '0'), dur: BigInt(r.duration_ns) });

/** The run findings point into: the candidate of a diff, otherwise the only recording. */
export function focusSide(r: Report): string {
  const sides = Object.keys(r.recordings);
  return sides.includes('candidate') ? 'candidate' : sides[0]!;
}

const RANK: Record<Status, number> = { fail: 3, warn: 2, not_evaluable: 1, pass: 0 };
export const worst = (s: Status[]): Status => s.reduce<Status>((a, b) => (RANK[b] > RANK[a] ? b : a), 'pass');

/** Required checks that could not run. These, not findings, are why a result is inconclusive. */
export const isBlocked = (c: CheckRow) => c.required && c.reason !== '' && c.status !== 'fail';
export const blocked = (r: Report) => r.checks.filter(isBlocked);

/** Combined status of the checks behind one view, over every recording. A blocked check is never hidden by a pass. */
export function statusOf(checks: CheckRow[], ids: string[]): Status {
  const mine = checks.filter((c) => ids.includes(c.id));
  const ran = mine.filter((c) => c.status !== 'not_evaluable').map((c) => c.status);
  if (mine.some(isBlocked)) ran.push('warn');
  return ran.length ? worst(ran) : 'not_evaluable';
}

export interface VerdictRow {
  id: string;
  title: string;
  status: Status;
  blocked: boolean;
  sides: CheckRow[];
}

/** One row per check, led by its worst side. */
export function verdictRows(r: Report): VerdictRow[] {
  const rows = new Map<string, CheckRow[]>();
  for (const c of r.checks) rows.set(c.id, [...(rows.get(c.id) ?? []), c]);
  return [...rows].map(([id, sides]) => ({
    id, sides, title: sides[0]!.title, status: statusOf(sides, [id]), blocked: sides.some(isBlocked) && !sides.some((c) => c.status === 'fail'),
  }));
}

export const check = (r: Report, side: string, id: string) => r.checks.find((c) => c.id === id && c.recording === side);

// -- byte stream -----------------------------------------------------------------

/** `mixed` means the CRC counts do not say which chunks were verified. */
export type CellState = 'valid' | 'corrupt' | 'unverified' | 'mixed';

export interface Tape {
  cells: CellState[];
  /** Chunks drawn per cell; above 1 for files with very many chunks. */
  perCell: number;
  /** True when the report counts no chunks, so cells are equal slices of the file. */
  unchunked: boolean;
  /** Byte where reading stopped, or null if the whole file was readable. */
  cut: number | null;
  /** Bytes covered by the cells. */
  length: number;
  /** Exact offsets of damage. Which cell they fall in is only an estimate, as chunk sizes are not reported. */
  damage: number[];
  crc: CrcTally;
}

const MAX_CELLS = 64; // keeps the ribbon readable at playback speed
const NO_CRC: CrcTally = { state: 'absent', valid: 0, corrupt: 0, unverified: 0 };

export function tape(rec: Recording, findings: Finding[]): Tape {
  const i = rec.integrity;
  const cut = i.structure !== 'valid' && !i.data_section_complete ? i.last_valid_offset : null;
  const length = cut ?? rec.size_bytes;
  const unchunked = i.chunks === 0;
  const perCell = Math.max(1, Math.ceil(i.chunks / MAX_CELLS));
  const n = !length ? 0 : unchunked ? 48 : Math.ceil(i.chunks / perCell);
  const crc = (unchunked ? i.crc.data_section : i.crc.chunk) ?? NO_CRC;
  // Certify every cell only when the counts cover every chunk; one gap and any cell could be the gap.
  const every = crc.valid > 0 && !crc.corrupt && !crc.unverified && (unchunked || crc.valid >= i.chunks);
  const base: CellState = every ? 'valid' : crc.valid || crc.corrupt ? 'mixed' : 'unverified';
  const cells = Array<CellState>(n).fill(base);
  const damage: number[] = [];
  for (const f of findings) {
    if (f.offset === null || !n || (cut !== null && f.offset >= cut) || !/^MCAP00[12]$/.test(f.id)) continue;
    damage.push(f.offset);
    // Damage to the summary or an attachment has an offset but belongs to no chunk.
    const inChunk = f.id === 'MCAP002' ? f.evidence.section === (unchunked ? 'data_section' : 'chunk') : /^corrupt: damaged chunk/.test(f.message);
    if (inChunk) cells[Math.min(n - 1, Math.floor((f.offset / length) * n))] = 'corrupt';
  }
  return { cells, perCell, unchunked, cut, length, damage, crc };
}

// -- timeline --------------------------------------------------------------------

export interface Lane {
  topic: TopicRow | null;
  name: string;
  from: number;
  to: number;
  marks: Mark[];
  status: Status;
  /** `unknown`: the report left this topic out of its list, so its silence proves nothing. */
  presence: 'recorded' | 'empty' | 'absent' | 'unknown';
  /** Stretches in which the report says this topic had no messages. */
  quiet: { from: number; to: number }[];
}

export interface Mark {
  index: number; // into report.findings
  finding: Finding;
  from: number;
  to: number;
}

/** Topics with findings first, then by rate. Topics that only a finding names (missing ones) get a lane too. */
export function lanes(report: Report, side: string): { lanes: Lane[]; global: Mark[] } {
  const rec = report.recordings[side]!;
  const span = spanOf(rec);
  const byName = new Map<string, Lane>();
  for (const t of rec.topics) {
    byName.set(t.topic, {
      topic: t,
      name: t.topic,
      from: t.first_ns ? fraction(t.first_ns, span) : 0,
      to: t.last_ns ? fraction(t.last_ns, span) : 0,
      marks: [],
      status: 'pass',
      presence: t.messages ? 'recorded' : 'empty',
      quiet: [],
    });
  }
  const global: Mark[] = [];
  const clamp = (v: number) => Math.min(1, Math.max(0, v));
  report.findings.forEach((finding, index) => {
    if (finding.recording !== side) return;
    if (finding.topic) {
      let lane = byName.get(finding.topic);
      if (!lane) {
        const presence = rec.coverage.topics_omitted ? 'unknown' : 'absent';
        byName.set(finding.topic, (lane = { topic: null, name: finding.topic, from: 0, to: 0, marks: [], status: 'pass', presence, quiet: [] }));
      }
      if (lane.presence === 'unknown' && finding.id === 'TOP001' && /^required topic is missing/.test(finding.message)) lane.presence = 'absent';
      lane.status = worst([lane.status, finding.severity]);
      if (finding.start_ns === null) return;
      const from = clamp(fraction(finding.start_ns, span));
      lane.marks.push({ index, finding, from, to: finding.end_ns ? clamp(fraction(finding.end_ns, span)) : from });
    } else if (finding.start_ns !== null) {
      const from = clamp(fraction(finding.start_ns, span));
      global.push({ index, finding, from, to: finding.end_ns ? clamp(fraction(finding.end_ns, span)) : from });
    }
  });
  const stalls = global.filter((m) => m.finding.id === 'REC003');
  for (const l of byName.values()) l.quiet = [...l.marks.filter((m) => m.finding.id === 'GAP001'), ...stalls].map(({ from, to }) => ({ from, to }));
  const order = [...byName.values()].sort(
    (a, b) => RANK[b.status] - RANK[a.status] || (b.topic?.rate_hz ?? 0) - (a.topic?.rate_hz ?? 0) || a.name.localeCompare(b.name),
  );
  return { lanes: order, global };
}

/** Lanes to paint for a scroll position: those in view plus a margin, however many there are. */
export function laneWindow(scroll: number, viewHeight: number, laneHeight: number, count: number, margin = 0): { first: number; last: number } {
  const first = Math.floor(scroll / laneHeight) - margin;
  const last = Math.ceil((scroll + viewHeight) / laneHeight) + margin;
  return { first: Math.max(0, Math.min(count, first)), last: Math.max(0, Math.min(count, last)) };
}

// -- frozen sensors --------------------------------------------------------------

export interface FrozenView {
  frozen: Finding | null;
  /** Position of `frozen` in report.findings, or -1. */
  index: number;
  topic: TopicRow | null;
  /** Another sensor stream that the check did not flag. That is not proof its content changed. */
  reference: TopicRow | null;
  from: number;
  to: number;
  repeats: number;
}

export function frozenViews(report: Report, side: string): FrozenView[] {
  const rec = report.recordings[side]!;
  const span = spanOf(rec);
  const hits = report.findings.flatMap((f, index) => (f.id === 'STALE001' && f.recording === side && f.topic ? [{ f, index }] : []));
  const flagged = new Set(hits.map((h) => h.f.topic));
  const ok = rec.topics
    .filter((t) => t.type.startsWith('sensor_msgs/') && t.messages > 1 && !flagged.has(t.topic))
    .sort((a, b) => b.bytes / b.messages - a.bytes / a.messages);
  if (!hits.length) return [{ frozen: null, index: -1, topic: ok[0] ?? null, reference: ok[1] ?? null, from: 2, to: 2, repeats: 0 }];
  return hits.map(({ f, index }) => {
    const topic = rec.topics.find((t) => t.topic === f.topic) ?? null;
    return {
      frozen: f,
      index,
      topic,
      reference: ok.find((t) => t.type === topic?.type) ?? ok[0] ?? null,
      from: f.start_ns ? fraction(f.start_ns, span) : 0,
      to: f.end_ns ? fraction(f.end_ns, span) : 1,
      repeats: evidenceNum(f.evidence.repeated_messages) ?? 0,
    };
  });
}

// -- clocks ----------------------------------------------------------------------

export interface Wave {
  label: string;
  what: string;
  unit: 'ms' | 'x';
  value: (p: number) => number;
  peak: number;
  limit: number | null;
  baseline: number;
  readout: string;
  /** Threshold in the finding's own terms, when it is not a level on this axis. */
  limitText: string;
  severity: Finding['severity'];
}

/** Curves implied by the evidence of timing findings. The report has no per-message offsets. */
export function waves(report: Report, side: string): Wave[] {
  const rec = report.recordings[side]!;
  const span = spanOf(rec);
  const out: Wave[] = [];
  for (const f of report.findings) {
    if (f.recording !== side) continue;
    const e = f.evidence;
    const from = f.start_ns ? fraction(f.start_ns, span) : 0;
    const to = f.end_ns ? fraction(f.end_ns, span) : 1;
    const label = f.topic ?? f.id;
    const limit = evidenceMs(e.threshold_ns);
    const common = { label, severity: f.severity, unit: 'ms' as const, baseline: 0, limit, limitText: '' };
    const step = evidenceMs(e.step_ns);
    const drift = evidenceMs(e.total_ns);
    const skew = evidenceMs(e.skew_ns);
    const future = evidenceMs(e.max_future_ns);
    const jump = evidenceMs(e.max_jump_ns);
    const rtf = evidenceNum(e.min_rtf);
    const pause = evidenceMs(e.pause_ns);
    if (step !== null) {
      out.push({ ...common, what: 'offset step', peak: step, value: (p) => (p < from ? 0 : step), readout: `${step > 0 ? '+' : ''}${step.toFixed(1)} ms` });
    } else if (drift !== null) {
      const ppm = evidenceNum(e.drift_ppm);
      const max = evidenceNum(e.threshold_ppm);
      out.push({
        ...common, what: 'clock drift', limit: null, limitText: max === null ? '' : `limit ${max} ppm`, peak: drift,
        value: (p) => drift * Math.min(1, Math.max(0, (p - from) / Math.max(1e-6, to - from))),
        readout: `${ppm === null ? '' : `${ppm > 0 ? '+' : ''}${Math.round(ppm)} ppm, `}${drift.toFixed(1)} ms`,
      });
    } else if (skew !== null) {
      const other = evidenceStr(e.other_topic);
      out.push({ ...common, label: other ? `${label} vs ${other}` : label, what: 'worst skew', peak: skew, value: (p) => skew * bump(p, from, 0.03), readout: `${Math.abs(skew).toFixed(1)} ms` });
    } else if (future !== null) {
      const share = (evidenceNum(e.messages) ?? 1) / Math.max(1, rec.topics.find((t) => t.topic === f.topic)?.messages ?? 1);
      out.push({ ...common, what: 'stamped in the future', peak: -future, value: (p) => (share > 0.5 ? -future : -future * bump(p, from, 0.02 + share)), readout: `−${future.toFixed(1)} ms` });
    } else if (jump !== null) {
      out.push({ ...common, what: 'backward jump', peak: jump, value: (p) => jump * bump(p, from, 0.02), readout: ms1(jump) });
    } else if (rtf !== null) {
      const floor = evidenceNum(e.threshold);
      out.push({ ...common, what: 'simulation speed', unit: 'x', baseline: 1, limit: floor, peak: rtf, value: (p) => (f.start_ns === null || (p >= from && p <= to) ? rtf : 1), readout: `${rtf.toFixed(2)}×` });
    } else if (pause !== null) {
      out.push({ ...common, what: 'clock pause', unit: 'x', baseline: 1, limit: null, limitText: limit === null ? '' : `limit ${ms1(limit)}`, peak: 0, value: (p) => (p >= from && p <= to ? 0 : 1), readout: ms1(pause) });
    }
  }
  return out;
}

const ms1 = (v: number) => (v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v.toFixed(1)} ms`);
const bump = (p: number, at: number, w: number) => Math.exp(-(((p - at) / w) ** 2));

// -- transforms ------------------------------------------------------------------

export interface TfEdge {
  parent: string;
  child: string;
  status: Status;
  kind: 'lagging' | 'missing' | 'source';
  lagMs: number | null;
  maxMs: number | null;
  /** Limit on timestamp lag. The report does not carry the arrival-delay limit. */
  limitMs: number | null;
  /** The limit the headline broke, or null when the report does not state it. */
  headlineLimitMs: number | null;
  consumer: string | null;
  /** What broke, as a figure and the words that explain it. Set on lagging edges. */
  headline: string;
  caption: string;
  note: string;
}

const ARROW = /(\S+) -> (\S+)/;

/**
 * Frame edges named by findings. mcap-trust reports edges only when something is wrong with them,
 * so a clean recording falls back to the TF topics feeding the transform buffer.
 */
export function tfEdges(report: Report, side: string): TfEdge[] {
  const out: TfEdge[] = [];
  for (const f of report.findings) {
    if (f.recording !== side) continue;
    const named = evidenceStr(f.evidence.edge)?.match(ARROW);
    const missing = f.id === 'TOP002' ? f.message.match(ARROW) : null;
    if (named) {
      const lag = evidenceMs(f.evidence.timestamp_lag_p95_ns);
      const max = evidenceMs(f.evidence.timestamp_lag_max_ns);
      const limit = evidenceMs(f.evidence.threshold_ns);
      const late = evidenceMs(f.evidence.arrival_delay_p95_ns);
      const share = f.message.match(/^(\d+ of \d+) scans/);
      // TIME002 fails in three ways; the lag figure only explains the first.
      const lagged = lag !== null && limit !== null && lag > limit;
      const [headline, caption] =
        lagged ? [ms(lag), 'older than the scan (p95)']
        : share ? [share[1]!, 'scans have no usable transform']
        : late !== null ? [ms(late), 'arrives after the scan (p95)']
        : ['late', ''];
      out.push({
        headline, caption, lagMs: lag, maxMs: max, limitMs: limit, headlineLimitMs: lagged ? limit : null,
        parent: named[1]!, child: named[2]!, status: f.severity, kind: 'lagging', consumer: f.topic, note: f.message,
      });
    } else if (missing) {
      out.push({ parent: missing[1]!, child: missing[2]!, status: f.severity, kind: 'missing', headline: '', caption: '', consumer: f.topic, note: f.message, lagMs: null, maxMs: null, limitMs: null, headlineLimitMs: null });
    }
  }
  if (out.length) return out;
  const kept = check(report, side, 'TIME002')?.status === 'pass' ? ('pass' as const) : ('not_evaluable' as const);
  return report.recordings[side]!.topics
    .filter((t) => t.type === 'tf2_msgs/TFMessage')
    .map((t) => ({
      parent: t.topic, child: 'TF buffer', status: t.messages ? kept : ('warn' as const), kind: 'source' as const, headline: '', caption: '', consumer: null, lagMs: null, maxMs: null, limitMs: null, headlineLimitMs: null,
      note: t.latched || !t.rate_hz ? `${t.messages} msg, latched` : `${t.rate_hz.toFixed(0)} Hz`,
    }));
}

// -- diff ------------------------------------------------------------------------

export const eventKey = (e: EventRow) => `${e.event}#${e.occurrence}`;

export interface Bracket {
  row: ComparisonRow;
  start: EventRow;
  end: EventRow;
}

/** Event times in the report are rounded to this. */
const TICK = 1e-4;
const MOST_STARTS = 256;

/**
 * Which two events a duration metric spans. The report does not name them, but the event table and
 * the metric come from the same timestamps, so the only pair that reproduces both values identifies it.
 *
 * Events are indexed by their (baseline, candidate) time, so each row costs a few lookups instead of
 * a search over all pairs. A row takes the occurrence number of its start event.
 */
export function brackets(report: Report): Bracket[] {
  const rows = (report.comparison ?? []).filter((r) => r.unit === 's' && r.status !== 'not_evaluable' && r.baseline !== null && r.candidate !== null);
  if (!rows.length) return [];
  const units = (v: number) => Math.round(v / TICK);
  const byTime = new Map<string, EventRow[]>();
  const byOccurrence = new Map<number, EventRow[]>();
  const push = <K>(m: Map<K, EventRow[]>, k: K, e: EventRow) => {
    const list = m.get(k);
    if (list) list.push(e);
    else m.set(k, [e]);
  };
  for (const e of report.events ?? []) {
    if (e.baseline_s === null || e.candidate_s === null) continue;
    push(byTime, `${units(e.baseline_s)},${units(e.candidate_s)}`, e);
    push(byOccurrence, e.occurrence, e);
  }
  const out: Bracket[] = [];
  for (const row of rows) {
    const starts = byOccurrence.get(row.occurrence) ?? [];
    if (starts.length > MOST_STARTS) continue; // too many candidates for the match to mean anything
    let found: Bracket | null = null;
    let matches = 0;
    search: for (const start of starts) {
      const b = units(start.baseline_s! + row.baseline!);
      const c = units(start.candidate_s! + row.candidate!);
      for (let i = -1; i <= 1; i++) {
        for (let j = -1; j <= 1; j++) {
          for (const end of byTime.get(`${b + i},${c + j}`) ?? []) {
            if (end.event === start.event) continue;
            found = { row, start, end };
            if (++matches > 1) break search;
          }
        }
      }
    }
    if (found && matches === 1) out.push(found);
  }
  return out;
}

const isShared = (e: EventRow) => e.baseline_s !== null && e.candidate_s !== null;
/** Events both runs have, which are the only ones the runs can be lined up on. */
export const sharedEvents = (report: Report): EventRow[] => (report.events ?? []).filter(isShared);

/** Best event to align on: the start of a failed duration, else the first event both runs share. */
export function defaultAnchor(report: Report, pairs: Bracket[]): string | null {
  const e = (pairs.find((x) => x.row.status === 'fail') ?? pairs[0])?.start ?? (report.events ?? []).find(isShared);
  return e ? eventKey(e) : null;
}

export interface Tolerance {
  /** `allowed`: past the limit yet passing, so the contract permits change in this direction. */
  kind: 'unknown' | 'within' | 'over' | 'allowed';
  change: number | null;
  /** Share of the allowance used, or null when it is zero or does not apply. */
  ratio: number | null;
}

/**
 * How a change relates to its allowance. Tolerances can be one-sided and the report does not say
 * which way, so the tool's own status decides what counts as over the limit.
 */
export function tolerance(r: ComparisonRow): Tolerance {
  if (r.baseline === null || r.candidate === null) return { kind: 'unknown', change: null, ratio: null };
  const change = r.candidate - r.baseline;
  if (r.allowed === null || r.status === 'not_evaluable') return { kind: 'unknown', change, ratio: null };
  const ratio = r.allowed > 0 ? Math.abs(change) / r.allowed : null;
  if (r.status === 'fail') return { kind: 'over', change, ratio };
  // Python forgives a rounding error of 1e-12 here.
  const slack = 1e-12 * Math.max(Math.abs(r.baseline), Math.abs(r.candidate), 1);
  return Math.abs(change) > r.allowed + slack ? { kind: 'allowed', change, ratio: null } : { kind: 'within', change, ratio };
}

const VERDICTS: Record<string, { label: string; tone: Status; action: string }> = {
  pass: { label: 'PASS', tone: 'pass', action: 'Pipeline continues' },
  untrusted: { label: 'TRUST FAIL', tone: 'fail', action: 'Record it again' },
  regression: { label: 'REGRESSION', tone: 'fail', action: 'Merge blocked' },
  inconclusive: { label: 'INCONCLUSIVE', tone: 'warn', action: 'A required check could not run' },
};

/** A verdict from a newer tool is shown as written, without guessing whether it is good. */
export const verdictOf = (r: Report) =>
  Object.hasOwn(VERDICTS, r.verdict) ? VERDICTS[r.verdict]! : { label: r.verdict.toUpperCase().slice(0, 24) || 'UNKNOWN', tone: 'not_evaluable' as const, action: 'Not known to this visualizer' };
