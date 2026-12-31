import { useMemo } from 'react';
import { Fact, Live, Side } from '../Hud.tsx';
import { check, frozenViews } from '../lib/model.ts';
import { HOLD_TEXT, holdAt, repeatsAt, unflagged } from '../lib/story.ts';
import { evidenceMs, int, ms } from '../lib/time.ts';
import type { ViewProps } from '../lib/views.ts';

export default function Frozen({ report, side, selected, onSelect, head }: ViewProps) {
  const views = useMemo(() => frozenViews(report, side), [report, side]);
  // The findings list, these tabs and the stage share one selection, so they cannot disagree.
  const v = views.find((x) => x.index === selected && x.frozen) ?? views[0]!;
  const row = check(report, side, 'STALE001');
  const lasted = evidenceMs(v.frozen?.evidence.duration_ns);
  const limit = evidenceMs(v.frozen?.evidence.threshold_ns);
  const moving = v.frozen?.evidence.robot_moving;
  return (
    <Side>
      {head}
      {views.length > 1 && (
        <div className="flex flex-wrap gap-2">
          {views.map((x, i) => (
            <button key={i} className="chip" aria-pressed={x === v} onClick={() => x.index !== selected && onSelect(x.index)}>
              {x.topic?.topic ?? x.frozen?.topic}
            </button>
          ))}
        </div>
      )}
      <div>
        <p className="font-mono text-sm font-semibold break-all">{v.topic?.topic ?? v.frozen?.topic ?? 'No sensor stream'}</p>
        <Live
          className={`font-display text-xl font-extrabold ${v.frozen ? 'text-bad' : 'text-mute'}`}
          read={(p) => {
            const h = holdAt(v, p);
            return h === 'clear' ? unflagged(row?.status) : HOLD_TEXT[h];
          }}
        />
      </div>
      {v.frozen && (
        <dl className="grid gap-1">
          <Fact name="identical so far" tone="text-bad"><Live read={(p) => `${int(repeatsAt(v, p))} of ${int(v.repeats)}`} /></Fact>
          {lasted !== null && <Fact name="lasted">{ms(lasted)}</Fact>}
          {limit !== null && <Fact name="limit">{ms(limit)}</Fact>}
          {typeof moving === 'boolean' && <Fact name="robot">{moving ? 'was moving' : 'not known to move'}</Fact>}
        </dl>
      )}
      {v.reference && <p className="font-mono text-xs break-words text-mute">Beside it: {v.reference.topic}, {unflagged(row?.status).toLowerCase()}</p>}
      {row && (!v.frozen || row.reason || row.suppressed > 0) && (
        <p className={`font-mono text-xs ${row.status === 'pass' ? 'text-good' : 'text-mute'}`}>
          {[!v.frozen && row.status === 'pass' && 'STALE001 passed: no sensor it could judge repeated itself past its limit.', row.reason, row.suppressed > 0 && `${row.suppressed} more findings were left out of the report.`].filter(Boolean).join(' ')}
        </p>
      )}
    </Side>
  );
}
