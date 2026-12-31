import { useMemo } from 'react';
import { Live, Side } from '../Hud.tsx';
import { check, tfEdges, waves } from '../lib/model.ts';
import { outside } from '../lib/story.ts';
import { ms } from '../lib/time.ts';
import type { ViewProps } from '../lib/views.ts';

const MAX_ROWS = 5;
const MAX_EDGES = 6;
const TEXT = { pass: 'text-good', warn: 'text-warn', fail: 'text-bad', not_evaluable: 'text-mute' } as const;

export default function Clocks({ report, side, head }: ViewProps) {
  const all = useMemo(() => waves(report, side), [report, side]);
  const edges = useMemo(() => tfEdges(report, side), [report, side]);
  const skew = check(report, side, 'TIME001');
  const tf = check(report, side, 'TIME002');
  const status = tf?.status === 'not_evaluable' ? tf.reason : !edges.length ? 'This recording has no transforms.' : edges[0]!.kind === 'source' && tf?.status === 'pass' ? 'TIME002 passed: transforms kept up with the scans it compared.' : (tf?.reason ?? '');
  const limits = [!all.length && skew?.status === 'pass' && 'TIME001 passed for the sensors it could judge.', skew?.reason, (skew?.suppressed ?? 0) > 0 && `${skew!.suppressed} more findings were left out of the report.`].filter(Boolean).join(' ');
  return (
    <Side>
      {head}
      <ul className="grid gap-2">
        {edges.slice(0, MAX_EDGES).map((e, i) => (
          <li key={i} className="border-l-2 border-line pl-3 font-mono text-[0.8125rem]">
            <p className="font-semibold break-all">{e.parent} → {e.child}</p>
            <p className={TEXT[e.status]}>
              {e.kind === 'missing' ? 'missing' : e.kind === 'lagging' ? `${e.headline} ${e.caption}` : e.note}
            </p>
            {e.kind === 'lagging' && e.maxMs !== null && e.limitMs !== null && <p className="text-xs text-mute">worst timestamp lag {ms(e.maxMs)}, lag limit {ms(e.limitMs)}</p>}
          </li>
        ))}
      </ul>
      {edges.length > MAX_EDGES && <p className="font-mono text-xs text-mute">{edges.length - MAX_EDGES} more edges in the findings list</p>}
      {all.length > 0 && (
        <ul className="grid gap-2">
          {all.slice(0, MAX_ROWS).map((w, i) => (
            <li key={i} className="border-l-2 border-line pl-3 font-mono text-[0.8125rem]">
              <p className="font-semibold break-all">{w.label}</p>
              <p className="flex flex-wrap justify-between gap-x-3">
                <span className="text-mute">{w.what}</span>
                <span className="font-semibold">{w.readout}</span>
              </p>
              <p className="flex justify-between text-xs">
                <span className="text-warn">{w.limit !== null ? `limit ${w.unit === 'x' ? `${w.limit}×` : ms(w.limit)}` : w.limitText}</span>
                <Live className={w.severity === 'fail' ? 'text-bad' : 'text-warn'} read={(p) => (outside(w, w.value(p)) ? 'outside now' : '')} />
              </p>
            </li>
          ))}
        </ul>
      )}
      {all.length > MAX_ROWS && <p className="font-mono text-xs text-mute">{all.length - MAX_ROWS} more in the findings list</p>}
      {[limits, status].filter(Boolean).map((s) => <p key={s} className="font-mono text-xs text-mute">{s}</p>)}
    </Side>
  );
}
