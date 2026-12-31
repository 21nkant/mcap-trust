/** Which chapter is on at `elapsed` seconds, and how far into it, for chapters that loop. */
export function chapterAt(lengths: number[], elapsed: number): { index: number; into: number } {
  let t = elapsed % lengths.reduce((a, b) => a + b, 0);
  for (let i = 0; i < lengths.length; i++) {
    if (t < lengths[i]!) return { index: i, into: t / lengths[i]! };
    t -= lengths[i]!;
  }
  return { index: 0, into: 0 };
}

/** `?demo`, `?demo=1` and `?demo=true` are on; absent, `0`, `false`, `no` and `off` are not. */
export function flag(params: URLSearchParams, name: string): boolean {
  const v = params.get(name);
  return v !== null && !/^(0|false|no|off)$/i.test(v);
}

export type Action =
  | { do: 'hide' | 'demo' | 'fullscreen' | 'leave' | 'toggle' }
  | { do: 'chapter' | 'step'; by: number }
  | { do: 'view'; index: number };

export interface KeyContext {
  demo: boolean;
  /** Focus is on something that handles Space itself. */
  onControl: boolean;
}

export function keyAction(e: Pick<KeyboardEvent, 'key' | 'shiftKey' | 'ctrlKey' | 'metaKey' | 'altKey'>, c: KeyContext): Action | null {
  if (e.ctrlKey || e.metaKey || e.altKey) return null;
  const key = e.key.toLowerCase();
  const way = key === 'arrowleft' ? -1 : key === 'arrowright' ? 1 : 0;
  if (key === 'h') return { do: 'hide' };
  if (key === 'd') return { do: 'demo' };
  if (key === 'f') return { do: 'fullscreen' };
  if (key === 'escape') return { do: 'leave' };
  if (c.demo) return way ? { do: 'chapter', by: way } : null;
  if (key === ' ') return c.onControl ? null : { do: 'toggle' };
  if (way) return { do: 'step', by: way * (e.shiftKey ? 0.05 : 0.01) };
  if (/^[1-6]$/.test(key)) return { do: 'view', index: Number(key) - 1 };
  return null;
}
