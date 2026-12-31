/**
 * Types and parser for `mcap-trust audit|diff|profile --json` (schema_version 1.x).
 *
 * Mirrors src/mcap_trust/report.py. The tool writes every `*_ns` value as a decimal string,
 * so nanoseconds stay strings here and only ever become BigInt, never Number.
 */

export type Status = 'pass' | 'warn' | 'fail' | 'not_evaluable';
export type Severity = 'warn' | 'fail';
/** A decimal integer number of nanoseconds, kept as text. */
export type Ns = string;
export type Json = string | number | boolean | null | Json[] | { [k: string]: Json };
export type Obj = { [k: string]: Json };

export interface CrcTally {
  state: 'valid' | 'corrupt' | 'unverified' | 'absent';
  valid: number;
  corrupt: number;
  unverified: number;
}

export interface TopicRow {
  topic: string;
  type: string;
  messages: number;
  bytes: number;
  rate_hz: number | null;
  max_gap_ns: Ns;
  first_ns: Ns | null;
  last_ns: Ns | null;
  out_of_order: number;
  latched: boolean;
}

export interface Recording {
  path: string;
  size_bytes: number;
  start_ns: Ns | null;
  end_ns: Ns | null;
  duration_ns: Ns;
  messages: number;
  integrity: {
    structure: 'valid' | 'truncated' | 'corrupt';
    index: 'indexed' | 'partial' | 'unindexed';
    /** False when the index contradicts the chunks, null when there was no full index to compare. */
    index_matches_chunks?: boolean | null;
    crc: Record<string, CrcTally>;
    data_section_complete: boolean;
    last_valid_offset: number;
    last_valid_log_time_ns: Ns | null;
    chunks: number;
  };
  coverage: {
    complete: boolean;
    structure_complete?: boolean;
    content_complete?: boolean;
    orphan_messages?: number;
    skipped_by_limits: number;
    damaged_records: number;
    undecodable_messages: number;
    topics_total: number;
    topics_omitted: number;
  };
  topics: TopicRow[];
}

export interface CheckRow {
  id: string;
  recording: string;
  title: string;
  status: Status;
  reason: string;
  required: boolean;
  findings: number;
  suppressed: number;
}

export interface Finding {
  id: string;
  severity: Severity;
  message: string;
  topic: string | null;
  start_ns: Ns | null;
  end_ns: Ns | null;
  offset: number | null;
  evidence: Obj;
  recording: string;
  time: string | null;
  relative_s: number | null;
  foxglove_url: string | null;
}

export interface ComparisonRow {
  metric: string;
  occurrence: number;
  unit: string;
  baseline: number | null;
  candidate: number | null;
  allowed: number | null;
  status: 'pass' | 'fail' | 'not_evaluable';
  note: string;
  log_ns: Ns | null;
}

export interface EventRow {
  event: string;
  occurrence: number;
  baseline_s: number | null;
  candidate_s: number | null;
}

export interface Report {
  schema_version: string;
  tool: { name: string; version: string };
  command: 'audit' | 'diff' | 'profile';
  /** pass, untrusted, regression or inconclusive today. */
  verdict: string;
  exit_code: number;
  strict: boolean;
  config_fingerprint: string | null;
  recordings: Record<string, Recording>;
  checks: CheckRow[];
  findings: Finding[];
  viewer: {
    artifact_url: string | null;
    local_commands: { foxglove: string; rerun: string };
    rerun_timeline: string;
  };
  /** Present when the baseline of a diff was a saved profile. */
  baseline_profile?: Obj;
  /** Present only when both runs were trusted. */
  comparison?: ComparisonRow[];
  events?: EventRow[];
}

export class ReportError extends Error {}

// -- parsing -------------------------------------------------------------------

const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);

function bad(path: string, want: string, got: unknown): never {
  const shown = got === undefined ? 'nothing' : JSON.stringify(got)?.slice(0, 40);
  throw new ReportError(`${path}: expected ${want}, got ${shown}`);
}

/** Typed reads from one JSON object, with the path in every error. */
class Reader {
  readonly v: Obj;
  readonly path: string;

  constructor(v: unknown, path: string) {
    if (!isObj(v)) bad(path || 'report', 'an object', v);
    this.v = v;
    this.path = path;
  }
  private at(k: string) {
    return this.path ? `${this.path}.${k}` : k;
  }
  str(k: string): string {
    const v = this.v[k];
    return typeof v === 'string' ? v : bad(this.at(k), 'a string', v);
  }
  strOrNull(k: string): string | null {
    return this.v[k] == null ? null : this.str(k);
  }
  num(k: string): number {
    const v = this.v[k];
    return typeof v === 'number' && Number.isFinite(v) ? v : bad(this.at(k), 'a number', v);
  }
  numOrNull(k: string): number | null {
    return this.v[k] == null ? null : this.num(k);
  }
  count(k: string): number {
    const v = this.num(k);
    return v >= 0 ? v : bad(this.at(k), 'a non-negative number', v);
  }
  bool(k: string): boolean {
    const v = this.v[k];
    return typeof v === 'boolean' ? v : bad(this.at(k), 'true or false', v);
  }
  ns(k: string): Ns {
    const v = this.v[k];
    return typeof v === 'string' && /^-?\d+$/.test(v) ? v : bad(this.at(k), 'nanoseconds as a decimal string', v);
  }
  nsOrNull(k: string): Ns | null {
    return this.v[k] == null ? null : this.ns(k);
  }
  oneOf<T extends string>(k: string, all: readonly T[]): T {
    const v = this.v[k];
    return all.includes(v as T) ? (v as T) : bad(this.at(k), `one of ${all.join(', ')}`, v);
  }
  /** Fields added within schema 1.x: absent from older reports, so absent here too. */
  opt<K extends string, T>(k: K, read: () => T): { [P in K]?: T } {
    return this.v[k] === undefined ? {} : ({ [k]: read() } as { [P in K]?: T });
  }
  obj(k: string): Reader {
    return new Reader(this.v[k], this.at(k));
  }
  list<T>(k: string, read: (r: Reader) => T): T[] {
    const v = this.v[k];
    if (!Array.isArray(v)) bad(this.at(k), 'a list', v);
    return v.map((x, i) => read(new Reader(x, `${this.at(k)}[${i}]`)));
  }
  map<T>(k: string, read: (r: Reader) => T): Record<string, T> {
    const o = this.obj(k);
    return Object.fromEntries(Object.keys(o.v).map((key) => [key, read(o.obj(key))]));
  }
}

const recording = (r: Reader): Recording => {
  const i = r.obj('integrity');
  const c = r.obj('coverage');
  return {
    path: r.str('path'),
    size_bytes: r.count('size_bytes'),
    start_ns: r.nsOrNull('start_ns'),
    end_ns: r.nsOrNull('end_ns'),
    duration_ns: r.ns('duration_ns'),
    messages: r.count('messages'),
    integrity: {
      structure: i.oneOf('structure', ['valid', 'truncated', 'corrupt']),
      index: i.oneOf('index', ['indexed', 'partial', 'unindexed']),
      ...i.opt('index_matches_chunks', () => (i.v.index_matches_chunks === null ? null : i.bool('index_matches_chunks'))),
      crc: i.map('crc', (t) => ({
        state: t.oneOf('state', ['valid', 'corrupt', 'unverified', 'absent']),
        valid: t.count('valid'),
        corrupt: t.count('corrupt'),
        unverified: t.count('unverified'),
      })),
      data_section_complete: i.bool('data_section_complete'),
      last_valid_offset: i.count('last_valid_offset'),
      last_valid_log_time_ns: i.nsOrNull('last_valid_log_time_ns'),
      chunks: i.count('chunks'),
    },
    coverage: {
      complete: c.bool('complete'),
      ...c.opt('structure_complete', () => c.bool('structure_complete')),
      ...c.opt('content_complete', () => c.bool('content_complete')),
      ...c.opt('orphan_messages', () => c.count('orphan_messages')),
      skipped_by_limits: c.count('skipped_by_limits'),
      damaged_records: c.count('damaged_records'),
      undecodable_messages: c.count('undecodable_messages'),
      topics_total: c.count('topics_total'),
      topics_omitted: c.count('topics_omitted'),
    },
    topics: r.list('topics', (t) => ({
      topic: t.str('topic'),
      type: t.str('type'),
      messages: t.count('messages'),
      bytes: t.count('bytes'),
      rate_hz: t.numOrNull('rate_hz'),
      max_gap_ns: t.ns('max_gap_ns'),
      first_ns: t.nsOrNull('first_ns'),
      last_ns: t.nsOrNull('last_ns'),
      out_of_order: t.count('out_of_order'),
      latched: t.bool('latched'),
    })),
  };
};

/**
 * `JSON.parse` that keeps integers under `*_ns` keys exact even if another writer emitted them as
 * bare numbers. Uses the reviver's source text; without that support a rounded value is refused.
 */
function parseJson(text: string): unknown {
  type Ctx = { source?: string };
  const revive = (key: string, value: unknown, ctx?: Ctx) => {
    if (!key.endsWith('_ns') || typeof value !== 'number') return value;
    const source = ctx?.source;
    if (source && /^-?\d+$/.test(source)) return source;
    if (Number.isSafeInteger(value)) return String(value);
    throw new ReportError(`${key}: this number cannot be read without losing nanoseconds; write it as a string`);
  };
  try {
    return JSON.parse(text.replace(/^\uFEFF/, ''), revive as (k: string, v: unknown) => unknown);
  } catch (e) {
    if (e instanceof ReportError) throw e;
    throw new ReportError(`Not valid JSON: ${(e as Error).message}`);
  }
}

export function parseReport(text: string): Report {
  const raw = parseJson(text);
  if (isObj(raw) && 'mcap_trust_profile' in raw) {
    throw new ReportError('This is a baseline profile, not a report. Run `mcap-trust diff <profile> <candidate> --json diff.json` and load that file.');
  }
  const r = new Reader(raw, '');
  if (typeof r.v.schema_version !== 'string' || !isObj(r.v.recordings)) {
    throw new ReportError('This is not an mcap-trust report. Create one with `mcap-trust audit <bag> --json report.json`.');
  }
  const version = r.str('schema_version');
  if (version.split('.')[0] !== '1') {
    throw new ReportError(`Report schema ${version} is not supported; this visualizer reads 1.x.`);
  }
  const tool = r.obj('tool');
  const viewer = r.obj('viewer');
  const cmds = viewer.obj('local_commands');
  const out: Report = {
    schema_version: version,
    tool: { name: tool.str('name'), version: tool.str('version') },
    command: r.oneOf('command', ['audit', 'diff', 'profile']),
    verdict: r.str('verdict'),
    exit_code: r.num('exit_code'),
    strict: r.bool('strict'),
    config_fingerprint: r.strOrNull('config_fingerprint'),
    recordings: r.map('recordings', recording),
    checks: r.list('checks', (c) => ({
      id: c.str('id'),
      recording: c.str('recording'),
      title: c.str('title'),
      status: c.oneOf('status', ['pass', 'warn', 'fail', 'not_evaluable']),
      reason: c.str('reason'),
      required: c.bool('required'),
      findings: c.count('findings'),
      suppressed: c.count('suppressed'),
    })),
    findings: r.list('findings', (f) => ({
      id: f.str('id'),
      severity: f.oneOf('severity', ['warn', 'fail']),
      message: f.str('message'),
      topic: f.strOrNull('topic'),
      start_ns: f.nsOrNull('start_ns'),
      end_ns: f.nsOrNull('end_ns'),
      offset: f.numOrNull('offset'),
      evidence: f.v.evidence == null ? {} : f.obj('evidence').v,
      recording: f.str('recording'),
      time: f.strOrNull('time'),
      relative_s: f.numOrNull('relative_s'),
      foxglove_url: f.strOrNull('foxglove_url'),
    })),
    viewer: {
      artifact_url: viewer.strOrNull('artifact_url'),
      local_commands: { foxglove: cmds.str('foxglove'), rerun: cmds.str('rerun') },
      rerun_timeline: viewer.str('rerun_timeline'),
    },
    ...r.opt('baseline_profile', () => r.obj('baseline_profile').v),
  };
  if (!Object.keys(out.recordings).length) throw new ReportError('recordings: the report describes no recording');
  if (r.v.comparison !== undefined) {
    out.comparison = r.list('comparison', (c) => ({
      metric: c.str('metric'),
      occurrence: c.num('occurrence'),
      unit: c.str('unit'),
      baseline: c.numOrNull('baseline'),
      candidate: c.numOrNull('candidate'),
      allowed: c.numOrNull('allowed'),
      status: c.oneOf('status', ['pass', 'fail', 'not_evaluable']),
      note: c.str('note'),
      log_ns: c.nsOrNull('log_ns'),
    }));
  }
  if (r.v.events !== undefined) {
    out.events = r.list('events', (e) => ({
      event: e.str('event'),
      occurrence: e.num('occurrence'),
      baseline_s: e.numOrNull('baseline_s'),
      candidate_s: e.numOrNull('candidate_s'),
    }));
  }
  return out;
}
