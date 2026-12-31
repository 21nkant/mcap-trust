/**
 * One requestAnimationFrame loop, one playhead and one animation clock for the whole app.
 *
 * The playhead is mutable state outside React: canvases and live readouts read it every frame,
 * and React only hears about play, pause and the motion preference.
 *
 * Decorative motion runs on `animation time`, which stands still while playback is paused or the
 * reader prefers reduced motion. Canvases skip frames in which nothing they draw has changed.
 */

/** `t` is animation time in seconds, `dt` real seconds since the last frame. */
export type Tick = (t: number, dt: number) => void;

const subs = new Set<Tick>();
let raf = 0;
let last = 0;
let anim = 0;
let version = 0;

/** Changes whenever canvases have something new to show. */
export const frameVersion = () => version;
/** Ask every canvas to draw once more, after a change they cannot see for themselves. */
export const invalidate = () => void version++;

/** Advance playhead and animation time by one frame. Exported for tests. */
export function step(dt: number) {
  transport.advance(dt);
  if ((transport.playing || transport.driven) && !reducedMotion()) {
    anim += dt;
    version++;
  }
}

function loop(now: number) {
  raf = requestAnimationFrame(loop);
  const dt = Math.min(0.1, (now - last) / 1000); // a background tab must not jump on return
  last = now;
  step(dt);
  for (const fn of [...subs]) fn(anim, dt);
}

export function onFrame(fn: Tick): () => void {
  subs.add(fn);
  if (subs.size === 1) {
    last = performance.now();
    raf = requestAnimationFrame(loop);
  }
  return () => {
    subs.delete(fn);
    if (!subs.size) cancelAnimationFrame(raf);
  };
}

const query = typeof matchMedia === 'function' ? matchMedia('(prefers-reduced-motion: reduce)') : null;
export const reducedMotion = () => query?.matches ?? false;
export function subscribeMotion(f: () => void): () => void {
  query?.addEventListener('change', f);
  return () => query?.removeEventListener('change', f);
}
// Turning the preference on stops playback at once. Pressing Play afterwards is the reader's choice.
query?.addEventListener('change', () => {
  if (query.matches) transport.setPlaying(false);
  invalidate();
});

/** Seconds of screen time for one pass over any recording, however long it is. */
export const RUN_SECONDS = 18;
const HOLD_SECONDS = 1.6;

class Transport {
  /** Playhead, 0 to 1 across the recording. */
  p = 0;
  /** The instant a finding was selected at. `p` alone cannot name one nanosecond in a very long recording. */
  exact: bigint | null = null;
  playing = false;
  /** Set while demo mode moves the playhead itself. */
  driven = false;
  private hold = 0;
  private listeners = new Set<() => void>();

  advance(dt: number) {
    if (!this.playing || this.driven) return;
    if (this.p >= 1) {
      this.hold += dt;
      if (this.hold > HOLD_SECONDS) this.seek(0);
      return;
    }
    this.p = Math.min(1, this.p + dt / RUN_SECONDS);
    this.exact = null;
    version++;
  }
  seek(p: number, exact: bigint | null = null) {
    const to = Math.min(1, Math.max(0, p));
    this.hold = 0;
    if (to === this.p && exact === this.exact) return;
    this.p = to;
    this.exact = exact;
    version++;
  }
  setPlaying(on: boolean) {
    if (on && this.p >= 1) this.seek(0);
    if (on === this.playing) return;
    this.playing = on;
    this.listeners.forEach((f) => f());
  }
  toggle = () => this.setPlaying(!this.playing);
  subscribe = (f: () => void) => {
    this.listeners.add(f);
    return () => void this.listeners.delete(f);
  };
  isPlaying = () => this.playing;
}

export const transport = new Transport();
