import { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import { Live } from './Hud.tsx';
import { alpha, beam, C, clamp, diamond, toneOf, useCanvas } from './lib/canvas.ts';
import { onFrame, transport } from './lib/clock.ts';
import { lanes, spanOf } from './lib/model.ts';
import type { Report } from './lib/schema.ts';
import { instant, rfc3339, seconds } from './lib/time.ts';

export default function Playbar({ report, side, selected, onSelect }: { report: Report; side: string; selected: number | null; onSelect: (i: number) => void }) {
  const playing = useSyncExternalStore(transport.subscribe, transport.isPlaying);
  const rec = report.recordings[side]!;
  const span = useMemo(() => spanOf(rec), [rec]);
  const marks = useMemo(() => {
    const d = lanes(report, side);
    return [...d.lanes.flatMap((l) => l.marks), ...d.global];
  }, [report, side]);
  const drag = useRef(false);
  const slider = useRef<HTMLCanvasElement>(null);

  const ref = useCanvas(({ ctx, w, h, p }) => {
    const mid = h / 2;
    ctx.fillStyle = C.line;
    ctx.fillRect(0, mid - 3, w, 6);
    ctx.fillStyle = alpha(C.cyan, 0.65);
    ctx.fillRect(0, mid - 3, p * w, 6);
    for (const m of marks) {
      const c = toneOf[m.finding.severity];
      ctx.fillStyle = alpha(c, 0.4);
      if (m.to > m.from) ctx.fillRect(m.from * w, mid - 7, (m.to - m.from) * w, 14);
    }
    for (const m of marks) diamond(ctx, clamp(m.from * w, 7, w - 7), mid, m.index === selected ? 9 : 6, toneOf[m.finding.severity]);
    beam(ctx, clamp(p * w, 1, w - 1), 2, h - 2, C.cyan, 12);
  });
  useEffect(() => {
    slider.current = ref.current;
    let shown = -1;
    return onFrame(() => {
      const now = Math.round(transport.p * 100);
      if (now !== shown) slider.current?.setAttribute('aria-valuenow', String((shown = now)));
    });
  }, [ref]);

  const at = (e: React.PointerEvent) => {
    const box = e.currentTarget.getBoundingClientRect();
    return (e.clientX - box.left) / box.width;
  };
  const total = seconds(span.dur);
  return (
    <div className="hud flex items-center gap-4 px-4 py-1.5">
      <button className="btn w-20 justify-center" onClick={transport.toggle}>{playing ? 'Pause' : 'Play'}</button>
      <Live className="w-32 font-mono text-sm whitespace-nowrap" read={(p) => `${(p * total).toFixed(2)} / ${total.toFixed(1)} s`} />
      <canvas
        ref={ref}
        className="h-8 min-w-0 flex-1 cursor-ew-resize touch-none"
        role="slider"
        tabIndex={0}
        aria-label="Playhead"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={0}
        onPointerDown={(e) => {
          const p = at(e);
          const w = e.currentTarget.clientWidth;
          const hit = marks.find((m) => Math.abs(m.from - p) * w < 9);
          if (hit) return onSelect(hit.index);
          drag.current = true;
          e.currentTarget.setPointerCapture(e.pointerId);
          transport.setPlaying(false);
          transport.seek(p);
        }}
        onPointerMove={(e) => drag.current && transport.seek(at(e))}
        onPointerUp={() => (drag.current = false)}
        onPointerCancel={() => (drag.current = false)}
      />
      <Live className="hidden w-[17.5rem] text-right font-mono text-sm whitespace-nowrap text-mute xl:block" read={(p) => (rec.start_ns ? rfc3339(transport.exact ?? instant(p, span)) : 'no timestamps')} />
    </div>
  );
}
