import type { ReactNode } from 'react';
import type { Report } from './schema.ts';

export interface ViewProps {
  report: Report;
  side: string;
  selected: number | null;
  onSelect: (finding: number) => void;
  /** Title and recording facts, placed at the top of the view's panel. */
  head: ReactNode;
}

export type ViewId = 'scan' | 'timeline' | 'frozen' | 'clocks' | 'diff' | 'verdict';

export const VIEWS: { id: ViewId; label: string; title: string; checks: string[]; note: string }[] = [
  { id: 'scan', label: 'Byte stream', title: 'Every chunk is read once and its CRC checked', checks: ['MCAP001', 'MCAP002', 'MCAP003', 'LIMIT001'], note: 'Blocks are drawn equal because chunk sizes are not reported. Byte offsets are exact; a corrupt block marks the approximate place.' },
  { id: 'timeline', label: 'Timeline', title: 'When each topic spoke, and when it went quiet', checks: ['REC001', 'REC002', 'REC003', 'TOP001', 'TOP002', 'TOP003', 'RATE001', 'GAP001', 'DECODE001'], note: 'One ring per topic, worst first, clockwise through the recording. Starts, ends and findings are exact; ticks follow the average rate, and the LiDAR scenery is illustrative.' },
  { id: 'frozen', label: 'Frozen sensors', title: 'Publishing is not the same as alive', checks: ['STALE001'], note: 'Pictures are stand-ins for payloads. The report proves which messages were identical; it does not prove that streams it never flagged kept changing.' },
  { id: 'clocks', label: 'Clocks and TF', title: 'How far stamps and transforms fall behind', checks: ['TIME001', 'TIME002', 'TIME003', 'TIME004', 'CLOCK001'], note: 'Peaks, limits and times are measured. Curve shapes between them and the placement of frames are illustrative.' },
  { id: 'diff', label: 'Aligned diff', title: 'Two runs, lined up on the same event', checks: ['DIFF001', 'DIFF002', 'PROFILE001', 'PROFILE002'], note: 'Durations and event order are measured. Distances and speeds are illustrative, and the offset before alignment is not to scale.' },
  { id: 'verdict', label: 'Verdict', title: 'What CI sees', checks: [], note: 'One marker per check, coloured by its result.' },
];

export function viewFor(checkId: string): ViewId {
  if (checkId === 'TOP002') return 'clocks';
  return VIEWS.find((v) => v.checks.includes(checkId))?.id ?? 'timeline';
}
