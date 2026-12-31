import { Side } from '../Hud.tsx';
import { blocked, verdictOf, verdictRows } from '../lib/model.ts';
import type { Status } from '../lib/schema.ts';
import type { ViewProps } from '../lib/views.ts';

const TONE: Record<Status, { box: string; icon: string; word: string }> = {
  pass: { box: 'border-good/40 text-good', icon: '✓', word: 'pass' },
  warn: { box: 'border-warn/60 bg-warn/10 text-warn', icon: '!', word: 'warning' },
  fail: { box: 'border-bad bg-bad/15 text-bad', icon: '✕', word: 'fail' },
  not_evaluable: { box: 'border-line text-mute', icon: '–', word: 'not evaluated' },
};

const MARK: Record<Status, string> = { pass: 'text-good', warn: 'text-warn', fail: 'text-bad', not_evaluable: 'text-mute' };

export default function Verdict({ report, head, cinema }: ViewProps & { cinema: boolean }) {
  const v = verdictOf(report);
  const color = v.tone === 'pass' ? 'text-good' : v.tone === 'warn' ? 'text-warn' : v.tone === 'fail' ? 'text-bad' : 'text-mute';
  const failed = report.checks.filter((c) => c.status === 'fail').length;
  const ran = report.checks.filter((c) => c.status !== 'not_evaluable').length;
  const several = Object.keys(report.recordings).length > 1;
  const stuck = blocked(report).length;
  // failures first: the panel is short
  const order = { fail: 0, warn: 1, pass: 2, not_evaluable: 3 };
  const rows = verdictRows(report).sort((a, b) => order[a.status] - order[b.status]);
  return (
    <Side>
      {head}
      <div className="verdict-in @container">
        {/* sized to the panel by letter count, so the longest verdict still fits */}
        <p className={`font-display leading-none font-extrabold whitespace-nowrap ${color}`} style={{ fontSize: `min(3.4rem, ${(100 / (v.label.length * 0.78)).toFixed(1)}cqi)` }}>{v.label}</p>
        <p className={`badge mt-3 font-mono font-extrabold ${color}`}>EXIT {report.exit_code}</p>
        <p className="mt-3 font-mono text-sm">{v.action}</p>
        <p className="mt-1 text-sm text-mute">
          {ran} checks ran, {failed} failed{stuck > 0 && `, ${stuck} required but could not run`}.{report.strict && ' Strict mode: warnings count as failures.'}
        </p>
      </div>
      {several && !cinema && <p className="font-mono text-xs text-mute">Marks, left to right: {Object.keys(report.recordings).join(', ')}</p>}
      <ul className="grid gap-1">
        {rows.filter((r) => !cinema || r.status === 'fail' || r.status === 'warn').map((row, i) => (
          <li
            key={row.id}
            title={row.sides.filter((c) => c.reason).map((c) => (several ? `${c.recording}: ${c.reason}` : c.reason)).join('\n') || undefined}
            className={`check-in flex items-center gap-2 border-l-2 px-2 py-0.5 ${TONE[row.status].box}`}
            style={{ animationDelay: `${150 + i * 35}ms` }}
          >
            {/* every side is marked, so a pass on one never stands in for the other */}
            <span className="flex gap-1">
              {row.sides.map((c) => (
                <span key={c.recording} className={`font-mono text-sm font-extrabold ${MARK[c.status]}`}>
                  <span aria-hidden>{TONE[c.status].icon}</span>
                  <span className="sr-only">{several && `${c.recording}: `}{TONE[c.status].word}. </span>
                </span>
              ))}
            </span>
            <span className="min-w-0 flex-1 text-[0.8125rem] leading-tight text-ink">
              {row.title}
              {row.blocked && <b className="block font-mono text-[0.6875rem] text-warn">COULD NOT RUN</b>}
            </span>
          </li>
        ))}
      </ul>
    </Side>
  );
}
