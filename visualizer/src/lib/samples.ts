import clocks from '../samples/clock_tf_sim.json?raw';
import crash from '../samples/crash_frozen.json?raw';
import healthy from '../samples/healthy.json?raw';
import regression from '../samples/regression_diff.json?raw';
import { parseReport, type Report } from './schema.ts';
import type { ViewId } from './views.ts';

export type SampleId = 'healthy' | 'crash' | 'clocks' | 'regression';

/** Real CLI output for synthetic recordings; see scripts/generate_samples.py. */
export const SAMPLES: { id: SampleId; label: string; view: ViewId; report: Report }[] = [
  { id: 'healthy', label: 'Healthy', view: 'scan', report: parseReport(healthy) },
  { id: 'crash', label: 'Crash, frozen camera', view: 'timeline', report: parseReport(crash) },
  { id: 'clocks', label: 'Clock skew, TF lag', view: 'clocks', report: parseReport(clocks) },
  { id: 'regression', label: 'Regression', view: 'diff', report: parseReport(regression) },
];

export const sample = (id: SampleId) => SAMPLES.find((s) => s.id === id)!;
