import { useMemo, useRef, type KeyboardEvent, type PointerEvent } from 'react';
import { Strip } from '../Hud.tsx';
import { alpha, beam, C, clamp, diamond, line, pixelRatio, rand, text, toneOf, useCanvas } from '../lib/canvas.ts';
import { invalidate, transport } from '../lib/clock.ts';
import { lanes, laneWindow, spanOf, type Lane } from '../lib/model.ts';
import type { ViewProps } from '../lib/views.ts';
import { bytes, instant, int, rfc3339, seconds } from '../lib/time.ts';

const AXIS = 24;
/** Lanes painted beyond each edge of the view, so short scrolls reuse the cached ticks. */
const MARGIN = 4;

interface Layer {
  key: string;
  data: unknown;
  first: number;
  last: number;
  lit: HTMLCanvasElement;
  dim: HTMLCanvasElement;
}

/** Ticks of lanes `first` to `last`. The bitmap is as tall as the view plus its margin, never the whole list. */
function paintTicks(all: Lane[], first: number, last: number, w: number, laneH: number, dpr: number, lit: boolean): HTMLCanvasElement {
  const c = document.createElement('canvas');
  c.width = Math.max(1, Math.round(w * dpr));
  c.height = Math.max(1, Math.round((last - first) * laneH * dpr));
  const ctx = c.getContext('2d')!;
  ctx.scale(dpr, dpr);
  ctx.fillStyle = lit ? C.cyan : alpha(C.faint, 0.75);
  for (let i = first; i < last; i++) {
    const l = all[i]!;
    if (!l.topic?.messages) continue;
    const mid = (i - first + 0.5) * laneH;
    const x0 = l.from * w;
    const width = (l.to - l.from) * w;
    const n = Math.min(l.topic.messages, Math.max(1, Math.floor(width / 3)));
    const dense = l.topic.messages / Math.max(1, width / 3);
    const amp = laneH * (0.2 + 0.12 * Math.min(1, Math.log10(1 + dense)));
    for (let k = 0; k < n; k++) {
      const f = n === 1 ? 0 : k / (n - 1);
      const at = l.from + f * (l.to - l.from);
      if (l.quiet.some((q) => at > q.from && at < q.to)) continue;
      const a = amp * (0.55 + 0.45 * rand(i, k));
      ctx.fillRect(x0 + f * width, mid - a, 1.5, a * 2);
    }
  }
  return c;
}

export default function Timeline({ report, side, selected, onSelect, head }: ViewProps) {
  const rec = report.recordings[side]!;
  const span = useMemo(() => spanOf(rec), [rec]);
  const data = useMemo(() => lanes(report, side), [report, side]);
  const layer = useRef<Layer | null>(null);
  const geo = useRef({ left: 0, right: 0, laneH: 1, page: 0, scroll: 0, maxScroll: 0 });
  const tip = useRef<HTMLDivElement>(null);
  const press = useRef<{ x: number; y: number; scroll: number; mode: 'scrub' | 'scroll' | null } | null>(null);
  const omitted = rec.coverage.topics_omitted;
  const none = rec.coverage.skipped_by_limits || rec.integrity.structure !== 'valid' ? 'NONE IN THE PART THAT COULD BE READ' : 'NO MESSAGES RECORDED';

  const ref = useCanvas(({ ctx, w, h, t, p, u: scale }) => {
    const left = Math.min(w * 0.34, 210 * scale);
    const right = w - 84 * scale;
    const pw = right - left;
    const all = data.lanes;
    const laneH = clamp((h - AXIS) / Math.max(1, all.length), 25, 60);
    const u = Math.min(scale, laneH / 24);
    const g = geo.current;
    Object.assign(g, { left, right, laneH, page: h - AXIS, maxScroll: Math.max(0, all.length * laneH - (h - AXIS)) });
    g.scroll = clamp(g.scroll, 0, g.maxScroll);
    const dpr = pixelRatio();
    const view = laneWindow(g.scroll, h - AXIS, laneH, all.length);
    const key = `${Math.round(pw)}/${laneH.toFixed(1)}/${dpr}`;
    let cached = layer.current;
    if (!cached || cached.key !== key || cached.data !== data || view.first < cached.first || view.last > cached.last) {
      const { first, last } = laneWindow(g.scroll, h - AXIS, laneH, all.length, MARGIN);
      const paint = (lit: boolean) => paintTicks(all, first, last, pw, laneH, dpr, lit);
      layer.current = cached = { key, data, first, last, lit: paint(true), dim: paint(false) };
    }
    const head = left + p * pw;

    // -- axis
    const total = seconds(span.dur);
    for (let k = 0; k <= 6; k++) {
      const x = left + (pw * k) / 6;
      line(ctx, x, AXIS - 6, x, h, C.line);
      text(ctx, `${((total * k) / 6).toFixed(total < 30 ? 1 : 0)} s`, x, 12, C.muted, { size: 12 * u, align: 'center' });
    }

    ctx.save();
    ctx.beginPath();
    ctx.rect(0, AXIS, w, h - AXIS);
    ctx.clip();
    ctx.translate(0, AXIS - g.scroll);
    if (cached.last > cached.first) {
      const { lit, dim } = cached;
      const y0 = cached.first * laneH;
      const height = (cached.last - cached.first) * laneH;
      ctx.drawImage(dim, left, y0, pw, height);
      const cut = Math.round(lit.width * p);
      if (cut > 0) ctx.drawImage(lit, 0, 0, cut, lit.height, left, y0, (cut / lit.width) * pw, height);
    }

    for (let i = view.first; i < view.last; i++) {
      const l = all[i]!;
      const y = i * laneH;
      const mid = y + laneH / 2;
      const tone = toneOf[l.status];
      line(ctx, 0, y + laneH, w, y + laneH, alpha(C.line, 0.7));
      if (l.status !== 'pass') {
        ctx.fillStyle = tone;
        ctx.fillRect(0, y + 6, 3, laneH - 12);
      }
      text(ctx, l.name, 12, mid, C.text, { size: 13 * u, weight: 600, max: left - 26 });
      const rate = l.topic?.rate_hz;
      const fact = rate ? `${rate >= 100 ? rate.toFixed(0) : rate.toFixed(1)} Hz` : l.topic ? `${l.topic.messages} msg` : l.presence === 'unknown' ? 'not listed' : 'absent';
      text(ctx, fact, w - 4, mid, l.presence === 'absent' ? tone : C.muted, { size: 13 * u, align: 'right' });
      if (l.presence !== 'recorded') {
        const c = l.presence === 'unknown' ? C.muted : tone;
        const note = l.presence === 'unknown' ? 'LEFT OUT OF THE REPORT’S TOPIC LIST' : none;
        text(ctx, note, left + 14, mid, c, { size: 12 * u, weight: 700, max: pw - 20 });
        line(ctx, Math.min(right, left + 26 + ctx.measureText(note).width), mid, right, mid, alpha(c, 0.6), 1.5, [3, 7]);
      }
      for (const m of l.marks) {
        const x0 = left + m.from * pw;
        const x1 = left + m.to * pw;
        const c = toneOf[m.finding.severity];
        const reached = p >= m.from;
        const on = m.index === selected;
        if (x1 - x0 > 2) {
          const beat = reached && p <= m.to ? 0.3 + 0.14 * Math.sin(t * 9) : reached ? 0.22 : 0.09;
          ctx.fillStyle = alpha(c, beat);
          ctx.fillRect(x0, y + 4, x1 - x0, laneH - 8);
          ctx.strokeStyle = alpha(c, reached || on ? 0.95 : 0.4);
          ctx.lineWidth = on ? 2 : 1;
          ctx.strokeRect(x0, y + 4, x1 - x0, laneH - 8);
        }
        const near = clamp(1 - Math.abs(p - m.from) * 14);
        if (near > 0 || on) {
          ctx.strokeStyle = alpha(c, on ? 0.8 : near);
          ctx.lineWidth = 2;
          ctx.beginPath();
          ctx.arc(x0, mid, 11 + (on ? 2 * Math.sin(t * 5) : (1 - near) * 16), 0, 7);
          ctx.stroke();
        }
        diamond(ctx, x0, mid, on ? 9 : 7, reached || on ? c : alpha(c, 0.65));
      }
      // arrivals at the playhead
      if (rate && p > l.from && p < l.to && !l.quiet.some((q) => p > q.from && p < q.to)) {
        const beat = (t * Math.min(6, 1 + Math.log2(1 + rate))) % 1;
        ctx.fillStyle = alpha(C.text, 1 - beat);
        ctx.beginPath();
        ctx.arc(head, mid, 3 + beat * 7, 0, 7);
        ctx.fill();
      }
    }
    ctx.restore();

    for (const m of data.global) {
      const c = toneOf[m.finding.severity];
      const x0 = left + m.from * pw;
      const x1 = left + m.to * pw;
      ctx.fillStyle = alpha(c, 0.14);
      ctx.fillRect(x0, AXIS, Math.max(2, x1 - x0), h - AXIS);
      diamond(ctx, x0, AXIS, m.index === selected ? 9 : 7, c);
    }
    beam(ctx, head, AXIS - 6, h, C.cyan, 22);
    if (!all.length) text(ctx, 'No topics could be read from this recording', w / 2, h / 2, C.muted, { size: 16 * u, align: 'center' });
    else if (g.maxScroll) {
      const share = (h - AXIS) / (all.length * laneH);
      ctx.fillStyle = C.muted;
      ctx.fillRect(w - 3, AXIS + (g.scroll / (all.length * laneH)) * (h - AXIS), 3, Math.max(16, share * (h - AXIS)));
    }
  });

  const scrollTo = (y: number) => {
    geo.current.scroll = clamp(y, 0, geo.current.maxScroll);
    invalidate();
  };
  const locate = (e: PointerEvent) => {
    const box = e.currentTarget.getBoundingClientRect();
    const g = geo.current;
    const x = e.clientX - box.left;
    const y = e.clientY - box.top;
    const row = y < AXIS ? -1 : Math.floor((y - AXIS + g.scroll) / g.laneH);
    const at = (x - g.left) / (g.right - g.left);
    const slack = 12 / (g.right - g.left);
    const hit = [...(data.lanes[row]?.marks ?? []), ...(y < AXIS + 12 ? data.global : [])]
      .filter((m) => at >= m.from - slack && at <= m.to + slack)
      .sort((a, b) => a.to - a.from - (b.to - b.from))[0];
    return { x, y, at, lane: data.lanes[row], hit };
  };
  const scrub = (at: number) => {
    transport.setPlaying(false);
    transport.seek(at);
  };
  const keys = (e: KeyboardEvent) => {
    const g = geo.current;
    const to: Record<string, number> = { ArrowUp: g.scroll - g.laneH, ArrowDown: g.scroll + g.laneH, PageUp: g.scroll - g.page, PageDown: g.scroll + g.page, Home: 0, End: g.maxScroll };
    if (to[e.key] === undefined || !g.maxScroll) return;
    e.preventDefault();
    scrollTo(to[e.key]!);
  };

  return (
    <Strip>
      <div className="strip-head">{head}</div>
      <div className="relative mt-1 h-64 lg:h-[clamp(130px,21dvh,230px)]">
        <canvas
          ref={ref}
          className="absolute inset-0 h-full w-full cursor-crosshair touch-none"
          role="img"
          tabIndex={0}
          aria-label={`${data.lanes.length} topics over ${seconds(span.dur).toFixed(1)} seconds. Up and Down scroll the topics, Left and Right move the playhead.`}
          onKeyDown={keys}
          onWheel={(e) => scrollTo(geo.current.scroll + e.deltaY)}
          onPointerDown={(e) => {
            const { at, hit } = locate(e);
            const touch = e.pointerType !== 'mouse';
            if (!touch && hit) return onSelect(hit.index);
            // A finger may be starting a scroll, a scrub or a tap; the first movement decides.
            press.current = { x: e.clientX, y: e.clientY, scroll: geo.current.scroll, mode: touch ? null : 'scrub' };
            e.currentTarget.setPointerCapture(e.pointerId);
            if (!touch) scrub(at);
          }}
          onPointerMove={(e) => {
            const { x, y, at, lane, hit } = locate(e);
            const s = press.current;
            if (s && !s.mode) {
              const [dx, dy] = [Math.abs(e.clientX - s.x), Math.abs(e.clientY - s.y)];
              if (Math.max(dx, dy) > 8) s.mode = dy > dx ? 'scroll' : 'scrub';
            }
            if (s?.mode === 'scrub') scrub(at);
            if (s?.mode === 'scroll') {
              if (geo.current.maxScroll) scrollTo(s.scroll + s.y - e.clientY);
              else scrollBy(0, -e.movementY); // nothing to scroll here, so move the page
            }
            const el = tip.current!;
            const show = !s && at >= 0 && at <= 1 && !!lane;
            el.style.opacity = show ? '1' : '0';
            if (!show) return;
            const tpc = lane.topic;
            el.textContent = [
              hit ? `${hit.finding.id}  ${hit.finding.message}` : lane.name,
              tpc ? `${tpc.type || 'unknown type'}, ${int(tpc.messages)} msg, ${bytes(tpc.bytes)}` : lane.presence === 'unknown' ? 'left out of the report’s topic list' : 'not in this recording',
              rfc3339(instant(clamp(at), span)),
            ].join('\n');
            const { clientWidth: w, clientHeight: h } = e.currentTarget;
            const tx = x + 16 + el.offsetWidth > w ? x - el.offsetWidth - 12 : x + 16;
            el.style.transform = `translate(${clamp(tx, 0, Math.max(0, w - el.offsetWidth))}px, ${clamp(y - el.offsetHeight - 10, 0, Math.max(0, h - el.offsetHeight))}px)`;
          }}
          onPointerUp={(e) => {
            const s = press.current;
            press.current = null;
            if (!s || s.mode) return;
            const { at, hit } = locate(e);
            if (hit) onSelect(hit.index);
            else scrub(at);
          }}
          onPointerCancel={() => (press.current = null)}
          onPointerLeave={() => (tip.current!.style.opacity = '0')}
        />
        <div ref={tip} className="pointer-events-none absolute top-0 left-0 w-80 max-w-full rounded border border-line bg-panel/95 px-3 py-2 font-mono text-xs leading-relaxed whitespace-pre-wrap text-ink opacity-0 transition-opacity [overflow-wrap:anywhere]" />
      </div>
      {omitted > 0 && <p className="mt-2 font-mono text-sm text-warn">{int(omitted)} more topics are in the recording but not in this report.</p>}
      <ul className="sr-only">
        {data.lanes.map((l) => (
          <li key={l.name}>
            {l.name}: {l.topic ? `${l.topic.type}, ${l.topic.messages} messages${l.topic.rate_hz ? `, ${l.topic.rate_hz} hertz` : ''}` : l.presence === 'unknown' ? 'not listed in the report' : 'not recorded'}
            {l.status !== 'pass' && `. ${l.status}: ${l.marks.map((m) => m.finding.message).join('; ') || 'see findings'}`}
          </li>
        ))}
      </ul>
    </Strip>
  );
}
