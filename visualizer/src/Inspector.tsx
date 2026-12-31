import { useEffect, useRef, useState } from 'react';
import { blocked } from './lib/model.ts';
import type { Finding, Json, Report } from './lib/schema.ts';
import { viewerActions } from './lib/viewer.ts';
import { VIEWS, viewFor, type ViewId } from './lib/views.ts';

const show = (v: Json) => (typeof v === 'object' ? JSON.stringify(v) : String(v));

export function Copy({ value, children }: { value: string; children: React.ReactNode }) {
  const [state, setState] = useState<'idle' | 'done' | 'failed'>('idle');
  const timer = useRef(0);
  useEffect(() => () => clearTimeout(timer.current), []);
  const copy = async () => {
    const ok = await (navigator.clipboard?.writeText(value).then(() => true, () => false) ?? false); // absent on plain http
    setState(ok ? 'done' : 'failed');
    clearTimeout(timer.current);
    if (!ok) return;
    timer.current = window.setTimeout(() => setState('idle'), 1400);
  };
  if (state === 'failed') {
    return <input className="w-full border border-line bg-bg px-2 py-1 font-mono text-xs" readOnly autoFocus value={value} aria-label="Copy this text by hand" onFocus={(e) => e.currentTarget.select()} />;
  }
  return (
    <button className="btn" onClick={copy}>
      <span aria-live="polite">{state === 'done' ? 'Copied' : children}</span>
    </button>
  );
}

interface Props {
  report: Report;
  view: ViewId;
  selected: number | null;
  onSelect: (i: number) => void;
  onView: (v: ViewId) => void;
}

export default function Inspector({ report, view, selected, onSelect, onView }: Props) {
  const several = Object.keys(report.recordings).length > 1;
  const list = useRef<HTMLUListElement>(null);
  useEffect(() => {
    list.current?.querySelector('[aria-expanded="true"]')?.scrollIntoView({ block: 'nearest' });
  }, [selected]);
  const stuck = blocked(report);
  const hidden = report.checks.reduce((n, c) => n + c.suppressed, 0);
  return (
    <aside className="hud order-4 flex min-h-0 flex-col lg:order-none lg:col-start-3 lg:row-span-2 lg:row-start-1 lg:max-h-full lg:w-72 lg:self-start" aria-label="Findings">
      <h2 className="flex items-baseline justify-between border-b border-line px-4 py-2.5 font-semibold">
        Findings <span className="font-mono text-sm text-mute">{report.findings.length + hidden}</span>
      </h2>
      <ul ref={list} className="min-h-0 flex-1 overflow-y-auto">
        {stuck.map((c) => (
          <li key={`${c.id}/${c.recording}`} className="border-b border-line px-4 py-2.5">
            <p className="font-mono text-[0.8125rem]"><b className="text-warn">COULD NOT CHECK</b> <span className="text-mute">{c.id} {several && c.recording}</span></p>
            <p className="mt-1 text-sm font-semibold">{c.title}</p>
            <p className="text-sm leading-snug break-words text-mute">{c.reason}</p>
          </li>
        ))}
        {!report.findings.length && !stuck.length && <li className="px-4 py-6 text-mute">Nothing found. {report.checks.filter((c) => c.status === 'pass').length} checks passed.</li>}
        {report.findings.map((f, i) => (
          <li key={i} className="border-b border-line">
            <button className={`block w-full px-4 py-2.5 text-left hover:bg-line/30 ${i === selected ? 'bg-line/40' : ''}`} aria-expanded={i === selected} onClick={() => onSelect(i)}>
              <span className="flex items-baseline gap-2 font-mono text-[0.8125rem]">
                <b className={f.severity === 'fail' ? 'text-bad' : 'text-warn'}>{f.severity.toUpperCase()}</b>
                <span className="text-mute">{f.id}</span>
                {several && <span className="text-mute">{f.recording}</span>}
                <span className="ml-auto text-ink">{f.relative_s !== null ? `${f.relative_s.toFixed(3)} s` : f.offset !== null ? 'byte offset' : ''}</span>
              </span>
              {f.topic && <span className="mt-1 block font-mono text-sm font-semibold break-all">{f.topic}</span>}
              <span className={`mt-0.5 block text-sm leading-snug break-words text-mute ${i === selected ? '' : 'line-clamp-2'}`}>{f.message}</span>
            </button>
            {i === selected && <Detail f={f} report={report} view={view} onView={onView} />}
          </li>
        ))}
        {hidden > 0 && <li className="px-4 py-3 text-sm text-mute">{hidden} more were left out of the report.</li>}
      </ul>
    </aside>
  );
}

function Detail({ f, report, view, onView }: { f: Finding; report: Report; view: ViewId; onView: (v: ViewId) => void }) {
  const open = viewerActions(report, f);
  const target = VIEWS.find((v) => v.id === viewFor(f.id))!;
  const rows: [string, string][] = [
    ...(f.start_ns ? ([['start_ns', f.start_ns]] as [string, string][]) : []),
    ...(f.end_ns ? ([['end_ns', f.end_ns]] as [string, string][]) : []),
    ...(f.offset !== null ? ([['offset', String(f.offset)]] as [string, string][]) : []),
    ...Object.entries(f.evidence).map(([k, v]): [string, string] => [k, show(v)]),
  ];
  return (
    <div className="px-4 pb-4">
      {f.time && <p className="mb-2 font-mono text-xs">{f.time}</p>}
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 font-mono text-xs">
        {rows.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-mute">{k}</dt>
            <dd className="text-right break-all">{v}</dd>
          </div>
        ))}
      </dl>
      <div className="mt-3 flex flex-wrap gap-2">
        {target.id !== view && <button className="btn" onClick={() => onView(target.id)}>Show in {target.label}</button>}
        {f.time && <Copy value={f.time}>Copy time</Copy>}
        {f.offset !== null && <Copy value={String(f.offset)}>Copy offset</Copy>}
        {open.foxglove && (
          <a className="btn" href={open.foxglove.href} target="_blank" rel="noreferrer noopener">Open in Foxglove</a>
        )}
        {open.path && <Copy value={open.path}>Copy path</Copy>}
      </div>
      {open.foxglove && <p className="mt-2 text-xs text-mute">Foxglove will load the recording from {open.foxglove.loads}.</p>}
      {open.commands && (
        <div className="mt-3 grid gap-2">
          <Command label="Foxglove" value={open.commands.foxglove} />
          <Command label="Rerun" value={open.commands.rerun} />
          <p className="text-xs text-mute">These commands come from the report. Read them before you run them.{f.time && ` In Rerun, choose the ${report.viewer.rerun_timeline} timeline and go to the copied time.`}</p>
        </div>
      )}
      {open.refused && <p className="mt-2 text-xs text-warn">This report’s viewer link or command is not in the form mcap-trust writes, so it is not offered.</p>}
    </div>
  );
}

/** The whole command is on screen next to the button, so nothing is copied unseen. */
function Command({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <code className="mb-1 block border border-line bg-bg px-2 py-1 font-mono text-xs break-all">{value}</code>
      <Copy value={value}>Copy {label} command</Copy>
    </div>
  );
}
