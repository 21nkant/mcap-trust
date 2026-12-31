import type { Json, Ns } from './schema.ts';

const SEC = 1_000_000_000n;
/** Playhead resolution. Fine enough that an instant survives the trip to a fraction and back. */
const SCALE = 2 ** 52;
const HALF = BigInt(SCALE / 2);

/** Start and length of a recording, in exact nanoseconds. */
export interface Span {
  start: bigint;
  dur: bigint;
}

/** Position of an instant in the span, 0 at the start and 1 at the end. */
export function fraction(ns: Ns | bigint, s: Span): number {
  if (s.dur <= 0n) return 0;
  return Number(((BigInt(ns) - s.start) * BigInt(SCALE)) / s.dur) / SCALE;
}

/** Exact instant at a position from 0 to 1. */
export function instant(p: number, s: Span): bigint {
  return s.start + (s.dur * BigInt(Math.round(p * SCALE)) + HALF) / BigInt(SCALE);
}

/** Difference of nearby instants, or a short duration, as floating seconds. For labels and drawing only. */
export const seconds = (ns: bigint): number => Number(ns / 1000n) / 1e6;

/** Same text as mcap-trust's own `time` field: UTC with nine fractional digits. */
export function rfc3339(ns: bigint): string {
  if (ns < 0n) return `${ns} ns`;
  const d = new Date(Number(ns / SEC) * 1000);
  if (Number.isNaN(d.getTime())) return `${ns} ns`;
  return `${d.toISOString().slice(0, 19)}.${String(ns % SEC).padStart(9, '0')}Z`;
}

/** Evidence value under a `*_ns` key, as milliseconds. */
export function evidenceMs(v: Json | undefined): number | null {
  return typeof v === 'string' && /^-?\d+$/.test(v) ? Number(BigInt(v) / 1000n) / 1000 : null;
}

export const evidenceNum = (v: Json | undefined): number | null => (typeof v === 'number' ? v : null);
export const evidenceStr = (v: Json | undefined): string | null => (typeof v === 'string' ? v : null);

/** Length of a wall-clock difference, such as "1d 01:00:00". */
export function spanLabel(ns: bigint): string {
  const s = Number((ns < 0n ? -ns : ns) / SEC);
  if (s < 100) return `${seconds(ns < 0n ? -ns : ns).toFixed(2)} s`;
  const pad = (n: number) => String(Math.floor(n)).padStart(2, '0');
  const days = Math.floor(s / 86400);
  return `${days ? `${days}d ` : ''}${pad((s % 86400) / 3600)}:${pad((s % 3600) / 60)}:${pad(s % 60)}`;
}

export const int = (n: number): string => Math.round(n).toLocaleString('en-US');

export function bytes(n: number): string {
  if (n >= 1e9) return `${(n / 1e9).toFixed(2)} GB`;
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)} MB`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)} kB`;
  return `${n} B`;
}

export const ms = (v: number): string => (Math.abs(v) >= 10_000 ? `${(v / 1000).toFixed(1)} s` : `${v.toFixed(1)} ms`);

export function num(v: number | null): string {
  if (v === null) return 'n/a';
  return String(Number(v.toPrecision(4)));
}
