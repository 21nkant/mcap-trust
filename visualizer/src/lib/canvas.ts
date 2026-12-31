import { useEffect, useLayoutEffect, useRef } from 'react';
import { frameVersion, invalidate, onFrame, transport } from './clock.ts';
import { fit } from './fit.ts';
import type { Status } from './schema.ts';

export const C = {
  bg: '#05080f',
  panel: '#0b111d',
  line: '#1c2940',
  faint: '#3d4e6c',
  muted: '#8fa0bd',
  text: '#eaf1fc',
  cyan: '#22d3ee',
  green: '#10b981',
  amber: '#f59e0b',
  red: '#f43f5e',
} as const;

export const toneOf: Record<Status, string> = { pass: C.green, warn: C.amber, fail: C.red, not_evaluable: C.muted };

const MONO = '"JetBrains Mono Variable", ui-monospace, monospace';

export interface Frame {
  ctx: CanvasRenderingContext2D;
  w: number;
  h: number;
  /** Animation time in seconds. Stands still while paused or under reduced motion. */
  t: number;
  /** Wall-clock seconds, for one-off transitions the reader asked for. */
  now: number;
  /** Playhead, 0 to 1. */
  p: number;
  /** Type and stroke scale, so a 1080p capture stays readable. */
  u: number;
}

if (typeof document !== 'undefined') document.fonts?.addEventListener('loadingdone', () => {
  fitted.clear();
  invalidate();
});

/**
 * A canvas drawn by the latest `draw`, sized to its box at device resolution. It repaints when the
 * playhead or animation time moves, React renders, or the box or display changes. `draw` returns
 * true while it is in the middle of a transition and needs the next frame too.
 */
export function useCanvas(draw: (f: Frame) => boolean | void) {
  const ref = useRef<HTMLCanvasElement>(null);
  const latest = useRef(draw);
  const dirty = useRef(true);
  useLayoutEffect(() => {
    latest.current = draw;
    dirty.current = true;
  });
  useEffect(() => {
    const canvas = ref.current!;
    const ctx = canvas.getContext('2d')!;
    let w = 0;
    let h = 0;
    let dpr = 0;
    let seen = -1;
    const size = () => {
      const box = canvas.getBoundingClientRect();
      dpr = pixelRatio();
      w = canvas.clientWidth || box.width;
      h = canvas.clientHeight || box.height;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      dirty.current = true;
    };
    const ro = new ResizeObserver(size);
    ro.observe(canvas);
    size();
    const stop = onFrame((t) => {
      if (dpr !== pixelRatio()) size(); // moved to another display
      if (!w || !h || (!dirty.current && seen === frameVersion())) return;
      seen = frameVersion();
      ctx.setTransform(canvas.width / w, 0, 0, canvas.height / h, 0, 0);
      ctx.clearRect(0, 0, w, h);
      dirty.current = latest.current({ ctx, w, h, t, now: performance.now() / 1000, p: transport.p, u: Math.min(1.5, Math.max(0.85, w / 1050)) }) === true;
    });
    return () => {
      stop();
      ro.disconnect();
    };
  }, []);
  return ref;
}

export const pixelRatio = () => Math.min(2, devicePixelRatio || 1);

export const clamp = (v: number, a = 0, b = 1) => Math.min(b, Math.max(a, v));

export function alpha(hex: string, a: number): string {
  return hex + Math.round(clamp(a) * 255).toString(16).padStart(2, '0');
}

export { rand } from './noise.ts';

interface TextOptions {
  size?: number;
  weight?: number;
  align?: CanvasTextAlign;
  max?: number;
}

/** Shortened labels, so text is measured once and not every frame. */
const fitted = new Map<string, string>();

export function text(ctx: CanvasRenderingContext2D, s: string, x: number, y: number, color: string, o: TextOptions = {}) {
  ctx.font = `${o.weight ?? 500} ${o.size ?? 13}px ${MONO}`;
  ctx.textAlign = o.align ?? 'left';
  ctx.textBaseline = 'middle';
  ctx.fillStyle = color;
  if (o.max !== undefined) {
    const max = Math.floor(o.max / 4) * 4; // sliding labels reuse a layout for a few pixels
    const key = `${ctx.font}|${max}|${s}`;
    let short = fitted.get(key);
    if (short === undefined) {
      if (fitted.size > 800) fitted.clear();
      fitted.set(key, (short = fit(s, max, (x) => ctx.measureText(x).width)));
    }
    s = short;
  }
  ctx.fillText(s, x, y);
}

export function line(ctx: CanvasRenderingContext2D, x0: number, y0: number, x1: number, y1: number, color: string, width = 1, dash: number[] = []) {
  ctx.setLineDash(dash);
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.beginPath();
  ctx.moveTo(x0, y0);
  ctx.lineTo(x1, y1);
  ctx.stroke();
  ctx.setLineDash([]);
}

/** Vertical beam with a soft falloff; cheaper than shadowBlur. */
export function beam(ctx: CanvasRenderingContext2D, x: number, y0: number, y1: number, color: string, spread = 26) {
  const g = ctx.createLinearGradient(x - spread, 0, x + spread, 0);
  g.addColorStop(0, alpha(color, 0));
  g.addColorStop(0.5, alpha(color, 0.3));
  g.addColorStop(1, alpha(color, 0));
  ctx.fillStyle = g;
  ctx.fillRect(x - spread, y0, spread * 2, y1 - y0);
  ctx.fillStyle = color;
  ctx.fillRect(x - 1, y0, 2, y1 - y0);
}

export function diamond(ctx: CanvasRenderingContext2D, x: number, y: number, r: number, color: string) {
  ctx.beginPath();
  ctx.moveTo(x, y - r);
  ctx.lineTo(x + r, y);
  ctx.lineTo(x, y + r);
  ctx.lineTo(x - r, y);
  ctx.closePath();
  ctx.fillStyle = color;
  ctx.fill();
  ctx.lineWidth = 2;
  ctx.strokeStyle = C.bg;
  ctx.stroke();
}
