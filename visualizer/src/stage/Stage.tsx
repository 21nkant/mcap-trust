import { useEffect, useRef, useState, type RefObject } from 'react';
import { Engine } from './engine.ts';
import { Lifeline } from './lifeline.ts';
import type { Scene } from './sets.ts';

interface Props extends Scene {
  cinema: boolean;
  /** Counts "Snap again" presses. */
  run: number;
  gap: RefObject<HTMLElement | null>;
  recenter: RefObject<(() => void) | null>;
  onManual: (on: boolean) => void;
  /** Always draw at full quality. */
  pinned: boolean;
}

/** The 3D picture behind the panels. Everything it shows is also in the panels as text. */
export default function Stage({ view, report, side, selected, pairs, anchor, cinema, run, gap, recenter, onManual, pinned }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const layer = useRef<HTMLDivElement>(null);
  const engine = useRef<Engine | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const forget = () => {
      engine.current = null;
      recenter.current = null;
    };
    // Whatever goes wrong, now or in any later frame, ends here. The panels still carry every fact.
    const life = new Lifeline((why) => {
      console.warn('The 3D view stopped:', why);
      forget();
      onManual(false);
      setFailed(true);
    });
    engine.current = life.attempt(() => new Engine(life, host.current!, layer.current!, gap.current!, onManual, pinned));
    if (engine.current) recenter.current = () => engine.current?.follow();
    return () => {
      life.close();
      forget();
    };
  }, [gap, recenter, onManual, pinned]);

  // Only the frozen view draws the selected finding differently.
  const pick = view === 'frozen' ? selected : null;
  const [p, a] = view === 'diff' ? [pairs, anchor] : [null, null];
  useEffect(() => {
    engine.current?.show({ view, report, side, selected: pick, pairs: p ?? [], anchor: a }, cinema);
  }, [view, report, side, pick, p, a, cinema]);
  useEffect(() => {
    if (run) engine.current?.replay();
  }, [run]);

  return (
    <div className="absolute inset-x-0 top-0 h-dvh overflow-hidden" aria-hidden>
      <div ref={host} className="absolute inset-0" />
      <div ref={layer} className="pointer-events-none absolute inset-0 overflow-hidden" />
      {failed && <p className="absolute inset-x-0 top-1/2 text-center text-mute">The 3D view is not available here. The panels hold the full report.</p>}
    </div>
  );
}
