import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import Inspector from './Inspector.tsx';
import Playbar from './Playbar.tsx';
import { onFrame, reducedMotion, subscribeMotion, transport } from './lib/clock.ts';
import { CHAPTERS, DEMO_SECONDS, LENGTHS } from './lib/demo.ts';
import { brackets, defaultAnchor, focusSide, spanOf, statusOf, verdictOf } from './lib/model.ts';
import { sample, SAMPLES, type SampleId } from './lib/samples.ts';
import { parseReport, ReportError, type Report, type Status } from './lib/schema.ts';
import { chapterAt, flag, keyAction } from './lib/sequence.ts';
import { bytes, fraction, int, seconds } from './lib/time.ts';
import { VIEWS, type ViewId } from './lib/views.ts';
import Clocks from './modules/Clocks.tsx';
import Diff from './modules/Diff.tsx';
import Frozen from './modules/Frozen.tsx';
import Scan from './modules/Scan.tsx';
import Timeline from './modules/Timeline.tsx';
import Verdict from './modules/Verdict.tsx';

/** three.js is large; the panels should not wait for it. */
const Stage = lazy(() => import('./stage/Stage.tsx'));

interface Loaded {
  /** null for a file the user opened. */
  sample: SampleId | null;
  /** Different for every report opened, so no view keeps state from the one before. */
  key: string;
  name: string;
  report: Report;
}

const fromSample = (id: SampleId): Loaded => ({ sample: id, key: id, name: sample(id).label, report: sample(id).report });
const params = new URLSearchParams(location.search);
/** `?quality=high` never trades detail for speed; use it for captures. */
const PINNED = params.get('quality') === 'high';
const TEXT: Record<Status, string> = { pass: 'text-good', warn: 'text-warn', fail: 'text-bad', not_evaluable: 'text-mute' };
const ICON: Record<Status, string> = { pass: '✓', warn: '!', fail: '✕', not_evaluable: '–' };

export default function App() {
  const [loaded, setLoaded] = useState<Loaded>(() => fromSample('crash'));
  const [view, setView] = useState<ViewId>('scan');
  const [side, setSide] = useState(() => focusSide(loaded.report));
  const [selected, setSelected] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [over, setOver] = useState(false);
  const [chapter, setChapter] = useState<number | null>(flag(params, 'demo') ? 0 : null);
  const [bare, setBare] = useState(flag(params, 'hide'));
  const picker = useRef<HTMLInputElement>(null);
  const progress = useRef<HTMLDivElement>(null);
  const gap = useRef<HTMLDivElement>(null);
  const recenter = useRef<(() => void) | null>(null);
  const [manual, setManual] = useState(false);
  const [run, setRun] = useState(0);
  const [aligned, setAligned] = useState<{ key: string; anchor: string } | null>(null);
  const opened = useRef(0);
  const demo = chapter !== null;
  const still = useSyncExternalStore(subscribeMotion, reducedMotion);

  const open = useCallback((next: Loaded, v?: ViewId) => {
    setLoaded(next);
    setSide(focusSide(next.report));
    setSelected(null);
    setError(null);
    if (v) setView(v);
    transport.seek(0);
    transport.setPlaying(!reducedMotion());
  }, []);

  const read = useCallback(
    async (file: File | undefined) => {
      if (!file) return;
      try {
        const report = parseReport(await file.text());
        setChapter(null);
        setBare(false);
        open({ sample: null, key: `file ${++opened.current}`, name: file.name, report }, report.command === 'diff' && report.events ? 'diff' : 'scan');
      } catch (e) {
        setError(`${file.name}: ${e instanceof ReportError ? e.message : 'the file could not be read'}`);
      }
    },
    [open],
  );

  const select = useCallback(
    (i: number) => {
      const f = loaded.report.findings[i]!;
      setSelected((now) => (now === i ? null : i));
      const rec = loaded.report.recordings[f.recording];
      if (!rec) return;
      setSide(f.recording);
      transport.setPlaying(false);
      if (f.start_ns) transport.seek(fraction(f.start_ns, spanOf(rec)), BigInt(f.start_ns));
      else if (f.offset !== null) transport.seek(f.offset / Math.max(1, rec.integrity.data_section_complete ? rec.size_bytes : rec.integrity.last_valid_offset));
    },
    [loaded],
  );

  useEffect(() => {
    transport.setPlaying(!reducedMotion());
  }, []);

  // Demo mode moves the playhead itself; React only hears about chapter changes.
  // Under reduced motion nothing advances by itself: the reader steps through finished chapters.
  const current = useRef(0);
  useEffect(() => {
    if (!demo) return;
    transport.driven = true;
    let elapsed = LENGTHS.slice(0, current.current).reduce((a, b) => a + b, 0);
    const stop = still
      ? undefined
      : onFrame((_, dt) => {
          elapsed += dt;
          const { index, into } = chapterAt(LENGTHS, elapsed);
          const c = CHAPTERS[index]!;
          transport.seek(c.from + (c.to - c.from) * Math.min(1, into / c.arrive));
          if (progress.current) progress.current.style.transform = `scaleX(${(elapsed % DEMO_SECONDS) / DEMO_SECONDS})`;
          if (index !== current.current) setChapter((current.current = index));
        });
    return () => {
      stop?.();
      transport.driven = false;
      transport.seek(0);
    };
  }, [demo, still]);
  useEffect(() => {
    if (!still || chapter === null) return;
    transport.seek(CHAPTERS[chapter]!.to);
    if (progress.current) progress.current.style.transform = `scaleX(${(chapter + 1) / CHAPTERS.length})`;
  }, [still, chapter]);

  const turn = useCallback((by: number) => setChapter((c) => (c === null ? c : (current.current = (c + by + CHAPTERS.length) % CHAPTERS.length))), []);
  const toggleDemo = useCallback(() => {
    current.current = 0;
    setChapter((c) => (c === null ? 0 : null));
  }, []);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      const onControl = !!(e.target as HTMLElement).closest?.('button, a, input');
      const a = keyAction(e, { demo, onControl });
      if (!a) return;
      if (a.do === 'hide') setBare((b) => !b);
      else if (a.do === 'demo') toggleDemo();
      else if (a.do === 'fullscreen') void (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {});
      else if (a.do === 'leave') {
        setChapter(null);
        setBare(false);
      } else if (a.do === 'chapter') still && turn(a.by);
      else if (a.do === 'toggle') {
        e.preventDefault();
        transport.toggle();
      } else if (a.do === 'step') {
        transport.setPlaying(false);
        transport.seek(transport.p + a.by);
      } else if (a.do === 'view') setView(VIEWS[a.index]!.id);
    };
    addEventListener('keydown', key);
    return () => removeEventListener('keydown', key);
  }, [demo, still, turn, toggleDemo]);

  // With controls hidden, any click or tap brings them back; a phone has no H or Esc key.
  useEffect(() => {
    if (!bare) return;
    const reveal = (e: Event) => {
      e.preventDefault();
      e.stopPropagation();
      if (e.type === 'click') setBare(false);
    };
    addEventListener('pointerdown', reveal, true);
    addEventListener('click', reveal, true);
    return () => {
      removeEventListener('pointerdown', reveal, true);
      removeEventListener('click', reveal, true);
    };
  }, [bare]);

  useEffect(() => {
    let depth = 0;
    const files = (e: DragEvent) => e.dataTransfer?.types.includes('Files');
    const enter = (e: DragEvent) => files(e) && (depth++, setOver(true));
    const leave = (e: DragEvent) => files(e) && --depth <= 0 && ((depth = 0), setOver(false));
    const move = (e: DragEvent) => files(e) && e.preventDefault();
    const drop = (e: DragEvent) => {
      if (!files(e)) return;
      e.preventDefault();
      depth = 0;
      setOver(false);
      void read(e.dataTransfer!.files[0]);
    };
    addEventListener('dragenter', enter);
    addEventListener('dragleave', leave);
    addEventListener('dragover', move);
    addEventListener('drop', drop);
    return () => {
      removeEventListener('dragenter', enter);
      removeEventListener('dragleave', leave);
      removeEventListener('dragover', move);
      removeEventListener('drop', drop);
    };
  }, [read]);

  const ch = demo ? CHAPTERS[chapter]! : null;
  const shown = ch ? fromSample(ch.sample) : loaded;
  const { report } = shown;
  const nowSide = ch ? focusSide(report) : side;
  const nowView = ch ? ch.view : view;
  const rec = report.recordings[nowSide]!;
  const sides = Object.keys(report.recordings);
  const meta = VIEWS.find((v) => v.id === nowView)!;
  const verdict = verdictOf(report);
  const cinema = demo || bare;
  const pairs = useMemo(() => (nowView === 'diff' ? brackets(report) : []), [report, nowView]);
  const anchor = useMemo(() => (aligned?.key === shown.key && !ch ? aligned.anchor : nowView === 'diff' ? defaultAnchor(report, pairs) : null), [aligned, shown.key, ch, report, pairs, nowView]);
  const pick = ch ? null : selected;
  const head = !demo && (
    <div>
      <h2 className="font-display text-[1.0625rem] leading-tight font-bold">{meta.title}</h2>
      <p className="mt-1 font-mono text-xs leading-relaxed text-mute">
        <span className="break-all text-ink">{rec.path.split(/[\\/]/).pop()}</span> {bytes(rec.size_bytes)}, {seconds(BigInt(rec.duration_ns)).toFixed(1)} s, {int(rec.messages)} msg
      </p>
      {nowView !== 'diff' && nowView !== 'verdict' && sides.length > 1 && !bare && (
        <p className="mt-2 flex gap-2">
          {sides.map((s) => (
            <button key={s} className="chip" aria-pressed={s === side} onClick={() => { setSide(s); setSelected(null); transport.seek(transport.p); }}>{s}</button>
          ))}
        </p>
      )}
    </div>
  );
  const props = { report, side: nowSide, selected: pick, onSelect: select, head };

  return (
    <div className={`relative flex min-h-dvh flex-col lg:h-dvh lg:overflow-hidden ${bare ? 'cursor-none' : ''}`}>
      <Suspense>
        <Stage view={nowView} report={report} side={nowSide} selected={pick} pairs={pairs} anchor={anchor} cinema={cinema} run={run} gap={gap} recenter={recenter} onManual={setManual} pinned={PINNED} />
      </Suspense>
      <div className="scanlines" />

      {/* isolate: the caption's scrim sits behind the panels but in front of the 3D picture */}
      <div className="pointer-events-none relative isolate flex min-h-0 flex-1 flex-col gap-2.5 p-3 lg:p-4">
        <header className="flex flex-wrap items-center gap-x-3 gap-y-2 [&>*]:pointer-events-auto">
          <h1 className="font-display text-xl font-extrabold">mcap-trust</h1>
          {shown.sample ? (
            <span className="rounded border border-warn/60 bg-bg/60 px-2 py-0.5 font-mono text-[0.6875rem] font-bold text-warn">SAMPLE SCENARIO</span>
          ) : (
            <span className="max-w-60 truncate font-mono text-sm text-cyan" title={shown.name}>{shown.name}</span>
          )}
          {!cinema && (
            <nav className="flex flex-wrap gap-1.5" aria-label="Sample scenarios">
              {SAMPLES.map((s) => (
                <button key={s.id} className="chip" aria-pressed={loaded.sample === s.id} onClick={() => open(fromSample(s.id), s.view)}>{s.label}</button>
              ))}
            </nav>
          )}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            {!bare && (
              <>
                {!demo && <button className="btn" onClick={() => picker.current!.click()}>Open report</button>}
                <button className="btn" onClick={() => setBare(true)} title="Hide controls. Click anywhere, or press H or Esc, to bring them back">Hide <kbd className="font-mono text-mute">H</kbd></button>
                <button className="btn btn-main" onClick={toggleDemo}>{demo ? 'Exit demo' : 'Play demo'} <kbd className="font-mono opacity-60">D</kbd></button>
              </>
            )}
            {nowView !== 'verdict' && (
              <span className={`rounded border bg-bg/60 px-2.5 py-1 font-mono text-xs font-extrabold ${TEXT[verdict.tone]}`}>{verdict.label} · exit {report.exit_code}</span>
            )}
          </div>
          <input ref={picker} type="file" accept=".json,application/json" hidden onChange={(e) => { void read(e.target.files?.[0]); e.target.value = ''; }} />
        </header>

        {error && (
          <div role="alert" className="hud flex items-start gap-3 border-bad! px-4 py-2 text-sm">
            <span className="min-w-0 flex-1 break-words">{error}</span>
            <button className="font-semibold underline" onClick={() => setError(null)}>Dismiss</button>
          </div>
        )}

        {!cinema && (
          <nav className="grid grid-cols-2 gap-1.5 sm:grid-cols-3 lg:grid-cols-6 [&>*]:pointer-events-auto" aria-label="Views">
            {VIEWS.map((v) => {
              const s = v.id === 'verdict' ? verdict.tone : statusOf(report.checks, v.checks);
              const on = v.id === view;
              return (
                <button key={v.id} aria-current={on} onClick={() => setView(v.id)} className={`flex items-center gap-2 rounded-lg border px-3 py-1.5 text-left text-sm font-semibold backdrop-blur-md transition-colors ${on ? 'border-cyan bg-cyan/15 shadow-[0_0_24px_#22d3ee40]' : 'border-line bg-panel/55 hover:border-mute'}`}>
                  <span className={`w-3 font-mono font-extrabold ${TEXT[s]}`} aria-label={s.replace('_', ' ')}>{ICON[s]}</span>
                  {v.label}
                </button>
              );
            })}
          </nav>
        )}

        <main className="grid min-h-0 flex-1 gap-2.5 lg:grid-cols-[auto_minmax(0,1fr)_auto] lg:grid-rows-[minmax(0,1fr)_auto]">
          {/* the free middle: the stage centres its picture here */}
          <div ref={gap} className="relative order-1 h-[46dvh] min-w-0 lg:order-none lg:col-start-2 lg:row-start-1 lg:h-auto">
            {manual && !cinema && <button className="btn pointer-events-auto absolute right-2 bottom-2" onClick={() => recenter.current?.()}>Reset camera</button>}
          </div>
          <div key={`${shown.key}/${nowView}`} className="contents">
            {nowView === 'scan' && <Scan {...props} sample={shown.sample !== null} />}
            {nowView === 'timeline' && <Timeline {...props} />}
            {nowView === 'frozen' && <Frozen {...props} />}
            {nowView === 'clocks' && <Clocks {...props} />}
            {nowView === 'diff' && <Diff {...props} cinema={cinema} anchor={anchor} onAnchor={(a) => setAligned({ key: shown.key, anchor: a })} onSnap={() => setRun((n) => n + 1)} onSample={() => open(fromSample('regression'), 'diff')} />}
            {nowView === 'verdict' && <Verdict {...props} cinema={cinema} />}
          </div>
          {!cinema && <Inspector report={report} view={view} selected={selected} onSelect={select} onView={setView} />}
        </main>

        {ch ? (
          <footer className="scrim pb-1 [&>*]:pointer-events-auto">
            <div key={chapter} className="caption-in px-1 pb-3">
              <p className="caption font-display text-[clamp(1.75rem,3.2vw,3.75rem)] leading-tight font-extrabold">{ch.title}</p>
              <p className="caption mt-1 font-mono text-[clamp(1rem,1.3vw,1.5rem)] text-cyan">{ch.detail}</p>
            </div>
            {still && !bare && (
              <p className="flex items-center gap-2 px-1 pb-3">
                <button className="btn" onClick={() => turn(-1)}>Back</button>
                <button className="btn" onClick={() => turn(1)}>Next</button>
                <span className="text-sm text-mute">Your system asks for less motion, so chapters wait for you.</span>
              </p>
            )}
            <div className="flex items-center gap-4">
              <div className="h-1 flex-1 overflow-hidden rounded bg-line">
                <div ref={progress} className="h-full origin-left bg-cyan" style={{ transform: 'scaleX(0)' }} />
              </div>
              <p className="max-w-[46%] text-right text-[0.6875rem] leading-tight text-mute">{meta.note}</p>
            </div>
          </footer>
        ) : (
          <>
            {!bare && <Playbar report={report} side={nowSide} selected={selected} onSelect={select} />}
            <p className="caption text-[0.6875rem] leading-tight text-mute">{meta.note}</p>
          </>
        )}
      </div>

      {over && (
        <div className="fixed inset-0 z-50 grid place-items-center bg-bg/85">
          <p className="border-2 border-dashed border-cyan px-14 py-10 font-display text-3xl font-bold">Drop report.json or diff.json</p>
        </div>
      )}
    </div>
  );
}
