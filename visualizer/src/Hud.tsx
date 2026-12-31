import { useEffect, useRef, type ReactNode } from 'react';
import { onFrame, transport } from './lib/clock.ts';

/** Text that follows the playhead without rendering React. */
export function Live({ read, className }: { read: (p: number) => string; className?: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const latest = useRef(read);
  useEffect(() => {
    latest.current = read;
  });
  useEffect(() => {
    let shown: string | null = null;
    return onFrame(() => {
      const s = latest.current(transport.p);
      if (s !== shown && ref.current) ref.current.textContent = shown = s;
    });
  }, []);
  return <span ref={ref} className={className} />;
}

/** Glass panel on the left edge of the stage. The middle stays free for the 3D scene. */
export const Side = ({ children }: { children: ReactNode }) => (
  <section className="hud view-in order-2 flex min-w-0 flex-col gap-3 p-4 lg:order-none lg:col-start-1 lg:row-start-1 lg:max-h-full lg:w-72 lg:self-start lg:overflow-y-auto">{children}</section>
);

/** Glass panel along the bottom edge. */
export const Strip = ({ children }: { children: ReactNode }) => (
  <section className="hud view-in order-3 min-w-0 p-3 lg:order-none lg:col-span-2 lg:col-start-1 lg:row-start-2">{children}</section>
);

export const Fact = ({ name, children, tone = 'text-ink' }: { name: string; children: ReactNode; tone?: string }) => (
  <div className="flex items-baseline justify-between gap-3 font-mono text-[0.8125rem]">
    <dt className="text-mute">{name}</dt>
    <dd className={`min-w-0 text-right font-semibold break-words ${tone}`}>{children}</dd>
  </div>
);
