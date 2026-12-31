/** Longest text worth measuring; anything beyond is cut before the search starts. */
const LONGEST = 512;

/** Shorten `s` with an ellipsis until it fits `max`, measuring O(log n) candidates. */
export function fit(s: string, max: number, measure: (s: string) => number): string {
  const cut = s.length > LONGEST;
  if (cut) s = s.slice(0, LONGEST);
  if (!cut && measure(s) <= max) return s;
  let lo = 1;
  let hi = s.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (measure(`${s.slice(0, mid)}…`) <= max) lo = mid;
    else hi = mid - 1;
  }
  return `${s.slice(0, lo)}…`;
}

/** Moves the centre of a box so that it stays between `from` and `to`. One that cannot fit keeps its far edge inside. */
export const inside = (center: number, half: number, from: number, to: number) => Math.min(to - half, Math.max(from + half, center));
