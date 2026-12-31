import type { ReactNode } from 'react';
import { Side, Strip } from '../Hud.tsx';
import { eventKey, sharedEvents, tolerance } from '../lib/model.ts';
import type { ComparisonRow } from '../lib/schema.ts';
import { num } from '../lib/time.ts';
import type { ViewProps } from '../lib/views.ts';

interface Props extends ViewProps {
  cinema: boolean;
  anchor: string | null;
  onAnchor: (key: string) => void;
  onSnap: () => void;
  onSample: () => void;
}

export default function Diff({ report, cinema, head, anchor, onAnchor, onSnap, onSample }: Props) {
  if (report.command !== 'diff') {
    return (
      <Empty head={head} title="This report covers one recording">
        A diff needs two. Run <code>mcap-trust diff base.mcap cand.mcap --config trust.toml --json diff.json</code> and drop the file here.
        <button className="btn mt-4" onClick={onSample}>Show the sample diff</button>
      </Empty>
    );
  }
  if (!report.events?.length) {
    return (
      <Empty head={head} title="These runs were not compared">
        {report.events ? 'No configured event was found in either run, so there is nothing to line up.' : 'mcap-trust compares behavior only when both recordings pass every required check. The findings list names what stopped it.'}
      </Empty>
    );
  }
  const shared = sharedEvents(report);
  if (!shared.length) {
    return (
      <>
        <Empty head={head} title="No event happened in both runs">
          Without a shared event there is nothing to line the runs up on, so no replay is drawn.
          {report.findings.some((f) => f.id === 'DIFF001') && ' The findings list names the events that are missing or extra.'}
        </Empty>
        <Strip><Table rows={report.comparison ?? []} /></Strip>
      </>
    );
  }
  return (
    <>
      {!cinema && <Side>
        {head}
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="w-full text-mute">Align on</span>
            {shared.slice(0, 8).map((e) => (
              <button key={eventKey(e)} className="chip" aria-pressed={eventKey(e) === anchor} onClick={() => onAnchor(eventKey(e))}>
                {e.event}
                {e.occurrence > 1 && ` #${e.occurrence}`}
              </button>
            ))}
            <button className="btn" onClick={onSnap}>Snap again</button>
          </div>
        <p className="sr-only">{report.events.slice(0, 20).map((e) => `${e.event} at ${num(e.baseline_s)} s in baseline, ${num(e.candidate_s)} s in candidate`).join('; ')}</p>
      </Side>}
      {!cinema && <Strip><Table rows={report.comparison ?? []} /></Strip>}
    </>
  );
}

function Empty({ head, title, children }: { head: ReactNode; title: string; children: ReactNode }) {
  return (
    <Side>
      {head}
      <h3 className="font-display text-lg font-bold">{title}</h3>
      <div className="text-sm text-mute [&_code]:font-mono [&_code]:text-xs [&_code]:break-words [&_code]:text-ink">{children}</div>
    </Side>
  );
}

const MAX_ROWS = 200;

function Table({ rows }: { rows: ComparisonRow[] }) {
  if (!rows.length) return <p className="text-sm text-mute">No metric or duration is configured for this comparison.</p>;
  const many = rows.length > MAX_ROWS;
  const shown = many ? [...rows].sort((a, b) => Number(b.status === 'fail') - Number(a.status === 'fail')).slice(0, MAX_ROWS) : rows;
  return (
    <div className="max-h-36 overflow-auto" tabIndex={0} role="region" aria-label="Metrics">
      <table className="w-full font-mono text-sm tabular-nums">
        <thead className="text-left text-mute">
          <tr className="[&>th]:py-1 [&>th]:pr-4 [&>th]:font-medium">
            <th>Metric</th><th className="text-right">Baseline</th><th className="text-right">Candidate</th><th className="text-right">Change</th><th className="text-right">Allowed</th>
            <th className="hidden w-[24%] sm:table-cell">Allowance used</th><th>Result</th>
          </tr>
        </thead>
        <tbody>
          {shown.map((r) => {
            const tol = tolerance(r);
            const unit = r.unit && ` ${r.unit}`;
            const tone = r.status === 'fail' ? 'text-bad' : r.status === 'pass' ? 'text-good' : 'text-warn';
            const over = tol.kind === 'over';
            const note =
              over ? (tol.ratio === null ? 'no change allowed' : `${tol.ratio >= 10 ? tol.ratio.toFixed(0) : tol.ratio.toFixed(1)}× the limit`)
              : tol.kind === 'allowed' ? 'change is in a permitted direction' : '';
            return (
              <tr key={`${r.metric}#${r.occurrence}`} className="border-t border-line [&>td]:py-1.5 [&>td]:pr-4">
                <td className="font-semibold">{r.metric}{r.occurrence > 1 && ` #${r.occurrence}`}</td>
                <td className="text-right">{num(r.baseline)}{r.baseline !== null && unit}</td>
                <td className="text-right">{num(r.candidate)}{r.candidate !== null && unit}</td>
                <td className="text-right">{tol.change === null ? 'n/a' : `${tol.change > 0 ? '+' : ''}${num(tol.change)}${unit}`}</td>
                <td className="text-right text-mute">{num(r.allowed)}{r.allowed !== null && unit}</td>
                <td className="hidden sm:table-cell">
                  {/* the tick is the limit; a bar past it stops at four times the limit */}
                  {(over || tol.ratio !== null) && (
                    <div className="relative h-3 bg-line/60">
                      <div className={`absolute inset-y-0 left-0 ${over ? 'bg-bad' : 'bg-good'}`} style={{ width: `${tol.ratio === null ? 100 : Math.min(100, tol.ratio * 25)}%` }} />
                      {tol.ratio !== null && <div className="absolute -inset-y-1 left-1/4 w-0.5 bg-ink" />}
                    </div>
                  )}
                </td>
                <td className={`font-bold ${tone}`}>
                  {r.status === 'not_evaluable' ? r.note || 'not evaluated' : r.status.toUpperCase()}
                  {note && <span className="ml-2 font-normal">{note}</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {many && <p className="py-2 text-sm text-mute">{rows.length - MAX_ROWS} more rows are in the report. Failures are listed first.</p>}
    </div>
  );
}
