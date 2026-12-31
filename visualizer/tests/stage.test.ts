import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { BufferGeometry, Material, Vector3, type InstancedMesh, type Mesh, type Object3D } from 'three';
import { brackets, defaultAnchor, focusSide, frozenViews, lanes, waves } from '../src/lib/model.ts';
import { parseReport, type Report } from '../src/lib/schema.ts';
import { holdAt, lidarLanes, MAX_MARKS, MAX_RINGS, outside, race, raceAt, repeatsAt, signalAt, swing, tfLayout, TOTAL, TRACK, trackX, unflagged } from '../src/lib/story.ts';
import { VIEWS, type ViewId } from '../src/lib/views.ts';
import { disposeTree, type Label, type SetFrame, type Stagehand, type StageSet } from '../src/stage/kit.ts';
import { Rig } from '../src/stage/robot.ts';
import { buildSet } from '../src/stage/sets.ts';

const load = (n: string): Report => parseReport(readFileSync(new URL(`../src/samples/${n}.json`, import.meta.url), 'utf8'));
const SAMPLES = ['healthy', 'crash_frozen', 'clock_tf_sim', 'regression_diff'];

interface Said extends Label {
  text: string;
  sub: string;
  on: boolean;
}

/** Builds a set without a GPU and records what its labels say. */
function stage(report: Report, view: ViewId, over: { selected?: number; anchor?: string | null; side?: string } = {}) {
  const said: Said[] = [];
  const hand: Stagehand = {
    cinema: false,
    label(text, o) {
      const l: Said = { at: new Vector3(), text, sub: o?.sub ?? '', on: true, set: (t, s = '') => void ((l.text = t), (l.sub = s)), show: (on) => void (l.on = on), tone() {} };
      said.push(l);
      return l;
    },
  };
  const pairs = view === 'diff' ? brackets(report) : [];
  const side = over.side ?? focusSide(report);
  const anchor = over.anchor !== undefined ? over.anchor : defaultAnchor(report, pairs);
  const set = buildSet({ view, report, side, selected: over.selected ?? null, pairs, anchor }, hand, () => 700);
  const rig = new Rig();
  const at = (p: number, dt = 0.016, f: Partial<SetFrame> = {}) => {
    set.update({ t: 1.5, dt, age: 2, p, moving: true, still: false, ...f }, rig);
    return said.filter((l) => l.on).map((l) => `${l.text}|${l.sub}`);
  };
  return { set, at, said };
}

function count(root: Object3D) {
  let [objects, instances] = [0, 0];
  root.traverse((o) => {
    objects++;
    instances += (o as InstancedMesh).isInstancedMesh ? (o as InstancedMesh).count : 0;
  });
  return { objects, instances };
}

const finite = (set: StageSet, f: SetFrame) => {
  const shot = { pos: new Vector3(), target: new Vector3() };
  set.shoot(f, shot);
  return [...shot.pos.toArray(), ...shot.target.toArray()].every(Number.isFinite);
};

test('every view builds and runs for every sample, and gives all of its GPU memory back', () => {
  for (const n of SAMPLES) {
    for (const v of VIEWS) {
      const { set, at } = stage(load(n), v.id);
      for (const p of [0, 0.2, 0.5, 0.99, 1]) {
        at(p, 0.9);
        assert.ok(finite(set, { t: 1, dt: 0.1, age: 1, p, moving: true, still: false }), `${n}/${v.id} camera`);
      }
      const live = new Set<BufferGeometry | Material>();
      set.root.traverse((o) => {
        const m = o as Mesh;
        for (const x of [m.geometry, ...[m.material ?? []].flat()]) {
          if (!x || live.has(x)) continue;
          live.add(x);
          (x as BufferGeometry).addEventListener('dispose', () => live.delete(x));
        }
        const pos = m.geometry?.getAttribute('position');
        if (pos) assert.ok((pos.array as Float32Array).every(Number.isFinite), `${n}/${v.id} has a broken vertex`);
      });
      assert.ok(live.size > 0);
      disposeTree(set.root);
      assert.equal(live.size, 0, `${n}/${v.id} leaked`);
    }
  }
});

test('a report with 500 topics and 5,000 events stays within a fixed scene size', () => {
  const r = load('regression_diff');
  for (const rec of Object.values(r.recordings)) {
    rec.topics = Array.from({ length: 500 }, (_, i) => ({ ...rec.topics[0]!, topic: `/s${i}` }));
    rec.integrity.chunks = rec.integrity.crc.chunk!.valid = 100_000;
  }
  r.events = Array.from({ length: 5000 }, (_, i) => ({ event: 'e', occurrence: i + 1, baseline_s: i, candidate_s: i }));
  for (const v of VIEWS) {
    const { set, said } = stage(r, v.id);
    const c = count(set.root);
    assert.ok(c.objects < 400 && c.instances <= 64 + 34 + 150, `${v.id}: ${JSON.stringify(c)}`);
    assert.ok(said.length <= 24, `${v.id}: ${said.length} labels`);
    disposeTree(set.root);
  }
});

test('the byte stream certifies blocks as the report does, and stops at the cut', () => {
  const crash = stage(load('crash_frozen'), 'scan');
  assert.ok(crash.at(0.5).some((s) => s.startsWith('✓ CRC|')));
  assert.ok(!crash.at(0.5).some((s) => s.startsWith('FILE CUT')), 'the wall is still out of view');
  assert.ok(crash.at(1).includes('FILE CUT HERE|byte 273,176,576 · nothing after this can be read'));
  const mixed = load('healthy');
  mixed.recordings.recording!.integrity.crc.chunk!.unverified = 1;
  const said = stage(mixed, 'scan').at(0.5).join();
  assert.ok(said.includes('? unsure') && !said.includes('✓'));
  assert.ok(stage(load('healthy'), 'scan').at(1).some((s) => s.startsWith('END OF FILE|')));
});

test('the LiDAR follows its own topics', () => {
  const r = load('crash_frozen');
  const l = lidarLanes(lanes(r, 'recording').lanes);
  assert.deepEqual([l.scan?.name, l.cloud?.name], ['/scan', '/points']);
  const gap = l.scan!.marks.find((m) => m.finding.id === 'GAP001')!;
  const mid = (gap.from + gap.to) / 2;
  assert.deepEqual([signalAt(l.scan, mid), signalAt(l.cloud, mid), signalAt(l.scan, gap.to + 0.05)], ['quiet', 'live', 'live']);
  assert.equal(signalAt(undefined, 0.5), 'none', 'no LiDAR in the report, no point cloud');
  assert.equal(signalAt({ ...l.scan!, from: 0.4 }, 0.05), 'idle');
  const only = lidarLanes(lanes(r, 'recording').lanes.filter((x) => x.name !== '/points'));
  assert.equal(only.cloud?.name, '/scan');
  assert.ok(stage(r, 'timeline').at(mid).some((s) => s.startsWith('/scan is silent')));
  assert.ok(!stage(r, 'timeline').at(0.6).some((s) => s.includes('silent')));
});

test('rings show the worst topics first', () => {
  const r = load('crash_frozen');
  for (let i = 0; i < 40; i++) r.recordings.recording!.topics.push({ ...r.recordings.recording!.topics[0]!, topic: `/fast${i}`, rate_hz: 900 });
  const first = lanes(r, 'recording').lanes.slice(0, MAX_RINGS);
  assert.ok(['/scan', '/camera/image_raw', '/tf_static'].every((t) => first.some((l) => l.name === t)));
});

test('a stuck stream is frozen only while the report says so', () => {
  const r = load('crash_frozen');
  const v = frozenViews(r, 'recording')[0]!;
  assert.deepEqual([v.from - 0.01, v.from, v.to, v.to + 0.01].map((p) => holdAt(v, p)), ['before', 'frozen', 'frozen', 'ended']);
  assert.deepEqual([repeatsAt(v, 0), repeatsAt(v, v.to)], [0, 200]);
  const s = stage(r, 'frozen');
  assert.ok(s.at((v.from + v.to) / 2).includes('×100 identical|CONTENT FROZEN'));
  assert.ok(s.at(0.1).includes('NOT FLAGGED|'), 'the reference stream is not called healthy');
  assert.deepEqual([unflagged('pass'), unflagged('not_evaluable'), unflagged(undefined)], ['NOT FLAGGED', 'NOT EVALUATED', 'NOT EVALUATED']);
});

test('the frozen view follows the selected finding', () => {
  const r = load('crash_frozen');
  r.findings.push({ ...r.findings.at(-1)!, topic: '/points' });
  const says = (selected: number) => stage(r, 'frozen', { selected }).said[0]!.text;
  assert.deepEqual([says(r.findings.length - 1), says(r.findings.length - 2)], ['/points', '/camera/image_raw']);
});

test('transform frames come from the report', () => {
  const r = load('clock_tf_sim');
  const f = r.findings.find((x) => x.id === 'TIME002')!;
  f.evidence.edge = 'map_7 -> drone/gimbal';
  const said = stage(r, 'clocks').at(0.5);
  assert.ok(said.some((s) => s.startsWith('map_7|')) && said.some((s) => s.startsWith('drone/gimbal|')) && !said.some((s) => /odom|base_link/.test(s)));
  assert.ok(said.some((s) => s.startsWith('268.4 ms|')));
  const loop = tfLayout([{ parent: 'a', child: 'b' }, { parent: 'b', child: 'a' }]);
  assert.deepEqual([...loop.keys()].sort(), ['a', 'b'], 'a cycle still lays out');
});

test('waves change colour exactly at their limit', () => {
  const step = waves(load('clock_tf_sim'), 'recording').find((w) => w.what === 'offset step')!;
  assert.deepEqual([outside(step, 100), outside(step, 100.1), outside(step, -100.1)], [false, true, true]);
  const speed = waves(load('clock_tf_sim'), 'recording').find((w) => w.unit === 'x')!;
  assert.deepEqual([outside(speed, 1), outside(speed, 0.6)], [false, true]);
});

test('each ghost stops at its own measured time', () => {
  const r = load('regression_diff');
  const g = race(r, brackets(r), 'brake_cmd#1')!;
  assert.deepEqual(g.span, { baseline: 1.479612592, candidate: 2.96052101, end: 'stopped', failed: true });
  assert.equal(trackX(g, 'baseline', 0), 0);
  assert.equal(trackX(g, 'candidate', 0), 0);
  const stop = (s: 'baseline' | 'candidate', d: number) => trackX(g, s, d);
  assert.ok(Math.abs(stop('candidate', 2.96052101) - TRACK) < 1e-9);
  assert.equal(stop('baseline', 1.479612592), stop('baseline', 9), 'at rest from its end event on');
  assert.ok(stop('baseline', 1.4) < stop('baseline', 1.479612592));
  assert.ok(stop('candidate', 9) > stop('baseline', 9) * 1.9, 'the slower run overshoots');
});

test('the runs start apart, snap once, and end aligned', () => {
  const g = race(load('regression_diff'), brackets(load('regression_diff')), 'brake_cmd#1')!;
  assert.deepEqual([raceAt(g, 0).snap, raceAt(g, 0).shock, raceAt(g, 0).s], [0, null, g.from]);
  assert.ok(raceAt(g, 1.4).shock !== null);
  const end = raceAt(g, TOTAL);
  assert.ok(end.snap === 1 && end.shock === null && end.done && Math.abs(end.s - g.to) < 1e-9);
});

test('without a shared event no ghost is lined up and no event is named', () => {
  const r = load('regression_diff');
  r.events = r.events!.map((e) => ({ ...e, candidate_s: null }));
  assert.equal(race(r, brackets(r), defaultAnchor(r, brackets(r))), null);
  const said = stage(r, 'diff').at(1, 9);
  assert.deepEqual(said.map((s) => s.split('|')[0]), ['BASELINE', 'CANDIDATE']);
});

test('aligning on an event without a duration still replays the events', () => {
  const r = load('regression_diff');
  const g = race(r, brackets(r), 'stopped#1')!;
  assert.equal(g.span, null);
  assert.ok(g.from < 0 && g.marks.baseline.length === 3);
  const many = { ...r, events: Array.from({ length: 5000 }, (_, i) => ({ event: 'e', occurrence: i + 1, baseline_s: i, candidate_s: i })) };
  assert.equal(race(many, [], 'e#2500')!.marks.baseline.length, MAX_MARKS);
  assert.ok(race(many, [], 'e#2500')!.marks.baseline.some((m) => m.anchor));
});

test('the lag limit is never shown as an arrival-delay limit', () => {
  const r = load('clock_tf_sim');
  const label = () => stage(r, 'clocks').said.find((s) => / ms$|^late$|^\d+ of/.test(s.text) && /scan/.test(s.sub))!;
  assert.deepEqual([label().text, label().sub], ['268.4 ms', 'older than the scan (p95) · limit 40.0 ms']);
  // TIME002's third way to fail: lag within threshold_ns, arrival delay over a limit the report omits.
  const f = r.findings.find((x) => x.id === 'TIME002')!;
  f.evidence.timestamp_lag_p95_ns = '10000000';
  f.message = 'covering odom -> base_link arrives 260.0ms after the scan at p95 (limit 100.0ms)';
  assert.deepEqual([label().text, label().sub], ['260.0 ms', 'arrives after the scan (p95)']);
  f.message = '40 of 600 scans have no usable odom -> base_link: 40 come before the first transform';
  assert.deepEqual([label().text, label().sub], ['40 of 600', 'scans have no usable transform']);
});

const PAUSED = { moving: false };
const run = (s: ReturnType<typeof stage>, seconds: number, f: Partial<SetFrame> = {}) => {
  let out: string[] = [];
  for (let i = 0; i < seconds / 0.05; i++) out = s.at(0, 0.05, f);
  return out;
};

test('Pause freezes a comparison in the middle of its first replay', () => {
  const s = stage(load('regression_diff'), 'diff');
  const seen = run(s, 3);
  assert.notDeepEqual(run(s, 0.5), seen, 'it was still moving');
  const frozen = s.at(0, 0.05, PAUSED);
  assert.ok(!s.set.busy!());
  assert.deepEqual(run(s, 10, PAUSED), frozen);
  assert.notDeepEqual(run(s, 0.5), frozen, 'Play carries on');
});

test('Pause also stops a replay asked for with "Snap again" while playing', () => {
  const s = stage(load('regression_diff'), 'diff');
  run(s, 1);
  s.set.replay!();
  run(s, 3);
  const frozen = s.at(0, 0.05, PAUSED);
  assert.ok(!s.set.busy!());
  assert.deepEqual(run(s, 10, PAUSED), frozen);
  // and one asked for while paused, then handed over to playback
  s.set.replay!();
  run(s, 1, PAUSED);
  assert.ok(s.set.busy!());
  run(s, 2);
  const again = s.at(0, 0.05, PAUSED);
  assert.ok(!s.set.busy!());
  assert.deepEqual(run(s, 10, PAUSED), again);
});

test('"Snap again" while paused plays once, then rests', () => {
  const s = stage(load('regression_diff'), 'diff');
  const result = s.at(0, 0.05, PAUSED);
  assert.ok(!s.set.busy!(), 'opening it while paused starts nothing');
  assert.ok(result.some((x) => x.startsWith('2.96 s|')), 'and shows the result');
  assert.deepEqual(run(s, 5, PAUSED), result);
  s.set.replay!();
  assert.ok(s.set.busy!());
  assert.notDeepEqual(run(s, 1, PAUSED), result);
  assert.deepEqual(run(s, TOTAL, PAUSED), result);
  assert.ok(!s.set.busy!());
  s.set.replay!();
  s.at(0, 0.016, { moving: false, still: true });
  assert.ok(!s.set.busy!(), 'reduced motion goes straight to the result');
});

test('Play starts a comparison that was opened while paused from the beginning', () => {
  const s = stage(load('regression_diff'), 'diff');
  const result = s.at(0, 0.05, PAUSED);
  s.at(0, 0.05);
  assert.notDeepEqual(run(s, 0.5), result);
});

test('the camera swings around the scene, never through it', () => {
  const to = { x: 5, y: 3, z: 9 };
  let at = { x: -6, y: 4, z: -7 };
  let closest = Infinity;
  for (let i = 0; i < 400; i++) {
    at = swing(at, to, 0.05);
    closest = Math.min(closest, Math.hypot(at.x, at.z));
  }
  assert.ok(closest > 9, `came within ${closest}`);
  assert.ok(Math.hypot(at.x - to.x, at.y - to.y, at.z - to.z) < 1e-6, 'and arrives');
  assert.deepEqual(swing({ x: 1, y: 0, z: 0 }, { x: 0, y: 2, z: 3 }, 1).y, 2);
});

test('the finale marks a required check that could not run', () => {
  const r = load('healthy');
  Object.assign(r.checks.find((c) => c.id === 'TIME002')!, { status: 'not_evaluable', required: true, reason: 'x' });
  assert.ok(stage(r, 'verdict').at(1).includes('TIME002|COULD NOT RUN'));
});
