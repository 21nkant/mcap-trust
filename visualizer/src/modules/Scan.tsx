import { useMemo } from 'react';
import { Fact, Live, Side } from '../Hud.tsx';
import { alpha, C, line, text, useCanvas } from '../lib/canvas.ts';
import { tape } from '../lib/model.ts';
import { bytes, int } from '../lib/time.ts';
import type { ViewProps } from '../lib/views.ts';

/** Peak RSS in the project's benchmark (README: 10 GB file, 33 MiB). Reports do not carry memory use. */
const RSS_MIB = 33;
const MIB = 1024 * 1024;

export default function Scan({ report, side, sample, head }: ViewProps & { sample: boolean }) {
  const rec = report.recordings[side]!;
  const tp = useMemo(() => tape(rec, report.findings.filter((f) => f.recording === side)), [rec, report, side]);
  const [scale, unit] = sample || tp.length >= MIB ? [MIB, 'MiB'] : [1024, 'KiB'];
  const total = tp.length / scale;
  const digits = total < 10 ? 1 : 0;

  const ref = useCanvas(({ ctx, w, h, p }) => {
    // whole file, with damage at its exact byte
    ctx.fillStyle = C.line;
    ctx.fillRect(0, 6, w, 5);
    ctx.fillStyle = alpha(C.cyan, 0.8);
    ctx.fillRect(0, 6, w * p, 5);
    ctx.fillStyle = C.red;
    for (const at of tp.damage) ctx.fillRect((at / tp.length) * w - 1, 1, 3, 15);

    // bytes read against memory held, on one axis
    const top = 34;
    const base = h - 6;
    const max = (Math.max(total, sample ? RSS_MIB : 0) || 1) * 1.1;
    const y = (v: number) => base - (v / max) * (base - top);
    line(ctx, 0, base, w, base, C.line);
    ctx.beginPath();
    ctx.moveTo(0, base);
    ctx.lineTo(p * w, y(total * p));
    ctx.lineTo(p * w, base);
    ctx.fillStyle = alpha(C.cyan, 0.16);
    ctx.fill();
    line(ctx, 0, base, p * w, y(total * p), C.cyan, 2);
    if (sample) {
      line(ctx, 0, y(RSS_MIB), w, y(RSS_MIB), alpha(C.green, 0.4), 1.5, [4, 5]);
      line(ctx, 0, y(RSS_MIB), p * w, y(RSS_MIB), C.green, 2.5);
    }
    ctx.fillStyle = C.cyan;
    ctx.beginPath();
    ctx.arc(p * w, y(total * p), 4, 0, 7);
    ctx.fill();
    text(ctx, `${total.toFixed(digits)} ${unit}`, 0, top - 6, C.muted, { size: 11 });
  });

  const { valid, corrupt, unverified } = tp.crc;
  const none = !valid && !corrupt && !unverified;
  return (
    <Side>
      {head}
      <p className="font-mono">
        <Live className="text-3xl font-extrabold text-cyan" read={(p) => (total * p).toFixed(digits)} /> <span className="text-sm text-mute">{unit} read</span>
      </p>
      <canvas
        ref={ref}
        className="h-28 w-full"
        role="img"
        aria-label={`${bytes(rec.size_bytes)} file, ${rec.integrity.chunks} chunks, structure ${rec.integrity.structure}${tp.cut !== null ? `, readable up to byte ${tp.cut}` : ''}`}
      />
      {sample && <p className="-mt-1 font-mono text-xs text-good">{RSS_MIB} MiB memory, flat (project benchmark, not this report)</p>}
      <dl className="grid gap-1">
        <Fact name={tp.unchunked ? 'data CRC' : 'chunk CRCs'} tone={corrupt ? 'text-bad' : unverified || !valid ? 'text-warn' : 'text-good'}>
          {none ? 'none recorded' : `${int(valid)} valid`}
        </Fact>
        {!none && <Fact name="corrupt" tone={corrupt ? 'text-bad' : 'text-ink'}>{int(corrupt)}</Fact>}
        {!none && <Fact name="without a CRC" tone={unverified ? 'text-warn' : 'text-ink'}>{int(unverified)}</Fact>}
        {tp.damage.length > 0 && <Fact name="damage at byte" tone="text-bad">{tp.damage.slice(0, 3).map(int).join(', ')}{tp.damage.length > 3 && ', …'}</Fact>}
        {tp.cut !== null && <Fact name={rec.integrity.structure === 'truncated' ? 'cut at byte' : 'unreadable from'} tone="text-bad">{int(tp.cut)}</Fact>}
      </dl>
    </Side>
  );
}
