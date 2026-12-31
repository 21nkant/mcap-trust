import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { step, transport } from '../src/lib/clock.ts';
import { fit, inside } from '../src/lib/fit.ts';
import { brackets, defaultAnchor, frozenViews, lanes, laneWindow, sharedEvents, spanOf, statusOf, tape, tfEdges, tolerance, verdictOf, verdictRows } from '../src/lib/model.ts';
import { parseReport, type ComparisonRow, type CrcTally, type EventRow, type Finding, type Report } from '../src/lib/schema.ts';
import { chapterAt, flag, keyAction } from '../src/lib/sequence.ts';
import { fraction, instant } from '../src/lib/time.ts';
import { viewerActions } from '../src/lib/viewer.ts';

const load = (n: string): Report => parseReport(readFileSync(new URL(`../src/samples/${n}.json`, import.meta.url), 'utf8'));
const finding = (f: Partial<Finding>): Finding => ({ id: 'X', severity: 'fail', message: '', topic: null, start_ns: null, end_ns: null, offset: null, evidence: {}, recording: 'recording', time: null, relative_s: null, foxglove_url: null, ...f });

// -- CRC coverage

function crcTape(chunks: number, crc: Omit<CrcTally, 'state'>, findings: Finding[] = []) {
  const rec = load('healthy').recordings.recording!;
  rec.integrity.chunks = chunks;
  rec.integrity.crc.chunk = { state: 'valid', ...crc };
  return tape(rec, findings);
}

test('chunks are certified only when every one was verified', () => {
  assert.deepEqual(crcTape(2, { valid: 2, corrupt: 0, unverified: 0 }).cells, ['valid', 'valid']);
  assert.deepEqual(crcTape(2, { valid: 1, corrupt: 0, unverified: 1 }).cells, ['mixed', 'mixed']);
  assert.deepEqual(crcTape(3, { valid: 2, corrupt: 0, unverified: 0 }).cells, ['mixed', 'mixed', 'mixed'], 'a chunk missing from the counts');
  assert.deepEqual(crcTape(2, { valid: 0, corrupt: 0, unverified: 2 }).cells, ['unverified', 'unverified']);
});

test('a corrupt chunk is placed approximately and its neighbours are not certified', () => {
  const t = crcTape(4, { valid: 3, corrupt: 1, unverified: 0 }, [finding({ id: 'MCAP002', offset: 0, evidence: { section: 'chunk' } })]);
  assert.deepEqual(t.cells, ['corrupt', 'mixed', 'mixed', 'mixed']);
  assert.deepEqual([t.damage, t.crc.corrupt], [[0], 1]);
});

test('damage outside the chunks marks no chunk', () => {
  const t = crcTape(2, { valid: 2, corrupt: 0, unverified: 0 }, [finding({ id: 'MCAP002', offset: 9, evidence: { section: 'attachment' } }), finding({ id: 'MCAP001', offset: 10, message: 'corrupt: malformed chunk index: x' })]);
  assert.deepEqual(t.cells, ['valid', 'valid']);
  assert.deepEqual(t.damage, [9, 10]);
});

// -- diff

const row = (r: Partial<ComparisonRow>): ComparisonRow => ({ metric: 'm', occurrence: 1, unit: 's', baseline: 1, candidate: 1, allowed: 0.1, status: 'pass', note: '', log_ns: null, ...r });

function bigDiff(pairs: number): Report {
  const r = load('regression_diff');
  const round = (v: number) => Math.round(v * 1e4) / 1e4;
  r.events = [];
  r.comparison = [];
  for (let k = 1; k <= pairs; k++) {
    const [b, c, db, dc] = [k * 10.00003, k * 10.00007, 1 + (k % 977) / 1000, 2 + (k % 613) / 1000];
    r.events.push({ event: 'go', occurrence: k, baseline_s: round(b), candidate_s: round(c) }, { event: 'halt', occurrence: k, baseline_s: round(b + db), candidate_s: round(c + dc) });
    r.comparison.push(row({ occurrence: k, baseline: db, candidate: dc, status: k === 7 ? 'fail' : 'pass' }));
  }
  return r;
}

test('duration endpoints are found among 10,000 events without a pairwise search', () => {
  const r = bigDiff(5000);
  // Count reads instead of timing them: the old search read events rows x events times.
  let reads = 0;
  r.events = r.events!.map((e) => new Proxy(e, { get: (o, k) => (reads++, o[k as keyof EventRow]) }));
  const found = brackets(r);
  assert.equal(found.length, 5000);
  assert.ok(found.every((b) => b.start.event === 'go' && b.end.event === 'halt' && b.start.occurrence === b.row.occurrence && b.end.occurrence === b.row.occurrence));
  const seen = reads;
  assert.equal(defaultAnchor(r, found), 'go#7');
  assert.ok(reads < 40 * r.events.length, `${reads} reads, ${seen} of them in brackets()`);
});

test('ambiguous and undecided durations get no bracket', () => {
  const r = bigDiff(1);
  r.events!.push({ ...r.events![1]!, event: 'halt_too' });
  assert.deepEqual(brackets(r), []);
  const n = bigDiff(1);
  n.comparison![0]!.status = 'not_evaluable';
  assert.deepEqual(brackets(n), []);
});

test('runs without a common event have nothing to align on', () => {
  const r = load('regression_diff');
  r.events = [{ event: 'a', occurrence: 1, baseline_s: null, candidate_s: null }, { event: 'b', occurrence: 1, baseline_s: null, candidate_s: null }];
  assert.deepEqual(sharedEvents(r), []);
  assert.equal(defaultAnchor(r, brackets(r)), null);
});

test('one-sided tolerances never contradict the tool', () => {
  assert.deepEqual(tolerance(row({ baseline: 2, candidate: 1, allowed: 0.1 })), { kind: 'allowed', change: -1, ratio: null }, 'an improvement is not over the limit');
  assert.equal(tolerance(row({ baseline: 1, candidate: 1.05 })).kind, 'within');
  assert.deepEqual(tolerance(row({ baseline: 1, candidate: 2, allowed: 0, status: 'fail' })), { kind: 'over', change: 1, ratio: null });
  assert.deepEqual(tolerance(row({ allowed: 0 })), { kind: 'within', change: 0, ratio: null });
  assert.equal(tolerance(row({ candidate: null, allowed: null, status: 'not_evaluable' })).kind, 'unknown');
});

// -- precision

test('a selected instant is exact in a recording too long for a 52-bit playhead', () => {
  const s = { start: 1_760_000_000_000_000_000n, dur: 9_007_199_254_740_993n };
  const at = s.start + 1n;
  assert.notEqual(instant(fraction(at, s), s), at, 'the fraction alone cannot hold it');
  transport.seek(fraction(at, s), at);
  assert.equal(transport.exact, at);
  transport.seek(transport.p);
  assert.equal(transport.exact, null, 'moving the playhead lets go of the instant');
  transport.seek(0.5, at);
  transport.setPlaying(true);
  step(0.016);
  transport.setPlaying(false);
  assert.equal(transport.exact, null, 'so does playing');
});

// -- viewer actions

test('baseline findings never offer the candidate', () => {
  const r = load('regression_diff');
  const cand = viewerActions(r, r.findings[0]!);
  assert.ok(cand.commands && /nav_pr_1182/.test(cand.commands.rerun));
  const base = viewerActions(r, { ...r.findings[0]!, recording: 'baseline' });
  assert.deepEqual(base, { foxglove: null, commands: null, path: 'nav_main.mcap', refused: false });
});

test('only commands mcap-trust could have written are offered', () => {
  const r = load('crash_frozen');
  const f = r.findings.at(-1)!;
  const offered = (foxglove: string, rerun: string) => {
    r.viewer.local_commands = { foxglove, rerun };
    return viewerActions(r, f).commands !== null;
  };
  const n = 'dock_approach_0413.mcap';
  assert.ok(offered(`start "" "C:\\bags\\${n}"`, `rerun "C:\\bags\\${n}"`));
  assert.ok(offered(`open '/data/it'\\''s/${n}'`, `rerun '/data/it'\\''s/${n}'`));
  assert.ok(!offered('some-other-program', 'some-other-program'));
  assert.ok(!offered(`start "" "C:\\bags\\${n}"`, `rerun "C:\\other\\${n}"`), 'the two must agree');
  for (const p of [`"; calc; "${n}`, `$(calc)\\${n}`, `\`calc\`\\${n}`, `%COMSPEC%\\${n}`, `C:\\a\ncalc\\${n}`, `C:\\\u201d; calc; \u201c\\${n}`, `C:\\\u202e\\${n}`, 'C:\\x\\other.mcap', 'C:\\x\\program.exe']) {
    assert.ok(!offered(`start "" "${p}"`, `rerun "${p}"`), p);
  }
  assert.ok(!offered(`open '/a'; calc; '/${n}'`, `rerun '/a'; calc; '/${n}'`));
  assert.ok(viewerActions(r, f).refused);
});

test('a Foxglove link must be the one mcap-trust writes', () => {
  const r = load('crash_frozen');
  const f = r.findings.at(-1)!;
  const url = 'https://bags.example/run 1.mcap?sig=a+b&x=1';
  r.viewer.artifact_url = url;
  const good = `https://app.foxglove.dev/~/view?ds=remote-file&ds.url=${encodeURIComponent(url)}&time=${encodeURIComponent(f.time!)}`;
  const link = (u: string) => viewerActions(r, { ...f, foxglove_url: u }).foxglove;
  assert.deepEqual(link(good), { href: good, loads: 'bags.example' });
  for (const u of ['javascript:alert(1)', good.replace('app.foxglove.dev', 'app.foxglove.dev.other.example'), good.replace('https://', 'https://app.foxglove.dev@other.example/'), good.replace('https:', 'http:'), good.replace('/~/view', '/login'), good.replace('bags.example', 'other.example'), `${good}&next=x`, `${good}&time=1`]) {
    assert.equal(link(u), null, u);
  }
  r.viewer.artifact_url = 'file:///tmp/a.mcap';
  assert.equal(link(good), null);
});

// -- timeline

test('the tick canvas is bounded by the view, not by the number of topics', () => {
  const [view, lane, margin] = [900, 30, 4];
  for (const scroll of [0, 1, 7000, 500 * lane - view]) {
    const { first, last } = laneWindow(scroll, view, lane, 500, margin);
    assert.ok((last - first) * lane <= view + (2 * margin + 2) * lane, `scroll ${scroll}`);
    assert.ok(first * lane <= scroll && last * lane >= scroll + view, 'covers the view');
  }
  assert.deepEqual(laneWindow(0, 900, 30, 3, 4), { first: 0, last: 3 });
  assert.deepEqual(laneWindow(0, 900, 30, 0, 4), { first: 0, last: 0 });
});

test('topics left out of the report are not called absent', () => {
  const r = load('healthy');
  const presence = (over: Partial<Finding>) => {
    r.findings = [finding({ id: 'STALE001', topic: '/extra' }), finding({ topic: '/extra', ...over })];
    return lanes(r, 'recording').lanes.find((l) => l.name === '/extra')!.presence;
  };
  assert.equal(presence({}), 'absent');
  r.recordings.recording!.coverage.topics_omitted = 3;
  assert.equal(presence({}), 'unknown');
  assert.equal(presence({ id: 'TOP001', message: 'required topic is missing' }), 'absent', 'the check looked at every topic');
});

test('a recorder stall silences every topic', () => {
  const r = load('healthy');
  const s = spanOf(r.recordings.recording!);
  r.findings = [finding({ id: 'REC003', start_ns: String(instant(0.25, s)), end_ns: String(instant(0.5, s)) })];
  for (const l of lanes(r, 'recording').lanes) assert.deepEqual(l.quiet.map((q) => [q.from.toFixed(6), q.to.toFixed(6)]), [['0.250000', '0.500000']]);
});

// -- claims about health

test('a required check that could not run is never covered by a pass on the other side', () => {
  const r = load('regression_diff');
  const c = r.checks.find((x) => x.id === 'STALE001' && x.recording === 'baseline')!;
  Object.assign(c, { status: 'not_evaluable', required: true, reason: 'x' });
  const v = verdictRows(r).find((x) => x.id === 'STALE001')!;
  assert.deepEqual([v.status, v.blocked, v.sides.map((s) => s.status)], ['warn', true, ['not_evaluable', 'pass']]);
  assert.equal(statusOf(r.checks, ['STALE001']), 'warn');
});

test('transforms are not drawn healthy unless the check ran', () => {
  const r = load('healthy');
  assert.ok(tfEdges(r, 'recording').every((e) => e.status === 'pass'));
  r.checks.find((c) => c.id === 'TIME002')!.status = 'not_evaluable';
  assert.ok(tfEdges(r, 'recording').every((e) => e.status === 'not_evaluable'));
});

test('each frozen view knows the finding it shows', () => {
  const r = load('crash_frozen');
  r.findings.push({ ...r.findings.at(-1)!, topic: '/points' });
  for (const v of frozenViews(r, 'recording')) assert.equal(r.findings[v.index], v.frozen);
  assert.deepEqual(frozenViews(r, 'recording').map((v) => v.topic?.topic), ['/camera/image_raw', '/points']);
});

test('an unknown verdict is shown without a judgement', () => {
  const r = parseReport(JSON.stringify({ ...load('healthy'), verdict: 'constructor' }));
  assert.deepEqual([verdictOf(r).label, verdictOf(r).tone], ['CONSTRUCTOR', 'not_evaluable']);
});

// -- interaction

test('long labels are shortened in a handful of measurements', () => {
  let calls = 0;
  const width = (s: string) => (calls++, s.length * 8);
  assert.equal(fit('x'.repeat(100_000), 80, width), `${'x'.repeat(9)}…`);
  assert.ok(calls <= 11, `${calls} measurements`);
  assert.equal(fit('/scan', 80, width), '/scan');
  assert.equal(fit('/scan', -5, width), '/…');
});

test('chapters advance in order and loop', () => {
  const l = [3.5, 4.5, 2];
  assert.deepEqual([0, 3.4, 3.5, 7.9, 8, 9.9, 10, 13.5].map((t) => chapterAt(l, t).index), [0, 0, 1, 1, 2, 2, 0, 1]);
  assert.equal(chapterAt(l, 5.75).into, 0.5);
});

test('address flags accept explicit values', () => {
  const p = new URLSearchParams('demo&hide=0&a=false&b=1');
  assert.deepEqual(['demo', 'hide', 'a', 'b', 'c'].map((k) => flag(p, k)), [true, false, false, true, false]);
});

test('keyboard shortcuts', () => {
  const key = (k: string, over: object = {}, c = { demo: false, onControl: false }) => keyAction({ key: k, shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, ...over }, c);
  const demo = { demo: true, onControl: false };
  assert.deepEqual(key('H'), { do: 'hide' });
  assert.equal(key('f', { ctrlKey: true }), null, 'browser shortcuts are left alone');
  assert.deepEqual(key(' '), { do: 'toggle' });
  assert.equal(key(' ', {}, { demo: false, onControl: true }), null, 'Space still presses a focused button');
  assert.deepEqual(key('ArrowRight', { shiftKey: true }), { do: 'step', by: 0.05 });
  assert.deepEqual(key('ArrowLeft', {}, demo), { do: 'chapter', by: -1 });
  assert.deepEqual(key('6'), { do: 'view', index: 5 });
  assert.equal(key('2', {}, demo), null);
  assert.deepEqual(key('Escape', {}, demo), { do: 'leave' });
});

test('a 3D label never reaches past its area into the caption', () => {
  assert.equal(inside(300, 20, 50, 560), 300, 'untouched where it fits');
  for (const y of [40, 55, 545, 560, 570]) {
    const c = inside(y, 20, 50, 560);
    assert.ok(c - 20 >= 50 && c + 20 <= 560, `${y} -> ${c}`);
  }
  assert.equal(inside(100, 40, 50, 100), 60, 'too tall to fit: still clear of the caption');
});
