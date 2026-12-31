import { brackets, focusSide, frozenViews, lanes, tfEdges } from './model.ts';
import { sample, type SampleId } from './samples.ts';
import type { Report } from './schema.ts';
import { bytes, evidenceMs, int, ms } from './time.ts';
import type { ViewId } from './views.ts';

export interface Chapter {
  sample: SampleId;
  view: ViewId;
  seconds: number;
  /** Playhead at the start and end of the chapter, and the share of the chapter it takes to get there. */
  from: number;
  to: number;
  arrive: number;
  title: string;
  detail: string;
}

/** Captions quote the sample reports, so they stay true if the samples are regenerated. */
function build(): Chapter[] {
  const rec = (r: Report) => r.recordings[focusSide(r)]!;
  const healthy = sample('healthy').report;
  const crash = sample('crash').report;
  const clocks = sample('clocks').report;
  const diff = sample('regression').report;
  const frozen = frozenViews(crash, focusSide(crash))[0]!;
  const gap = lanes(crash, focusSide(crash)).lanes.flatMap((l) => l.marks).find((m) => m.finding.id === 'GAP001');
  const silent = evidenceMs(gap?.finding.evidence.gap_ns);
  const lag = tfEdges(clocks, focusSide(clocks)).find((e) => e.kind === 'lagging');
  const b = brackets(diff).find((x) => x.row.status === 'fail');
  return [
    { sample: 'healthy', view: 'scan', seconds: 3, from: 0.2, to: 0.62, arrive: 1, title: `${bytes(rec(healthy).size_bytes)} of robot data, streamed once.`, detail: 'Every chunk CRC checked. Memory stays flat.' },
    { sample: 'crash', view: 'scan', seconds: 4, from: 0.84, to: 1, arrive: 0.5, title: 'The recorder died mid-write.', detail: `Nothing can be read past byte ${int(rec(crash).integrity.last_valid_offset)}.` },
    { sample: 'crash', view: 'timeline', seconds: 3.5, from: Math.max(0, (gap?.from ?? 0.1) - 0.06), to: (gap?.to ?? 0.2) + 0.03, arrive: 1, title: gap ? `${gap.finding.topic} went silent.` : 'Every topic, every gap.', detail: silent === null ? '' : `${ms(silent)} without a message, while everything else kept talking.` },
    { sample: 'crash', view: 'frozen', seconds: 4, from: Math.max(0, frozen.from - 0.07), to: frozen.to, arrive: 0.95, title: 'Still publishing. Not alive.', detail: `${frozen.repeats} identical messages, every one with a fresh timestamp.` },
    { sample: 'clocks', view: 'clocks', seconds: 3.5, from: 0.3, to: 0.95, arrive: 1, title: 'The robot is navigating in the past.', detail: `Its transform is ${lag?.lagMs ? ms(lag.lagMs) : 'far'} older than the scan. The limit is ${lag?.limitMs ? ms(lag.limitMs) : 'lower'}.` },
    { sample: 'regression', view: 'diff', seconds: 4.5, from: 0, to: 1, arrive: 1, title: b ? `Line both runs up on ${b.start.event}.` : 'Line both runs up on one event.', detail: b ? `The new build takes ${(b.row.candidate! - b.row.baseline!).toFixed(2)} s longer to stop.` : '' },
    { sample: 'regression', view: 'verdict', seconds: 2.5, from: 1, to: 1, arrive: 1, title: `Exit ${diff.exit_code}. The merge is blocked.`, detail: 'mcap-trust: can you trust this recording?' },
  ];
}

export const CHAPTERS = build();
export const LENGTHS = CHAPTERS.map((c) => c.seconds);
export const DEMO_SECONDS = LENGTHS.reduce((a, b) => a + b, 0);
