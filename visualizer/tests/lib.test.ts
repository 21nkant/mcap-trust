import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import test from 'node:test';
import { brackets, defaultAnchor, focusSide, frozenViews, lanes, spanOf, tape, tfEdges, waves } from '../src/lib/model.ts';
import { ReportError, parseReport, type Report } from '../src/lib/schema.ts';
import { fraction, instant, rfc3339, spanLabel } from '../src/lib/time.ts';

const dir = new URL('../src/samples/', import.meta.url);
const read = (n: string) => readFileSync(new URL(`${n}.json`, dir), 'utf8');
const names = readdirSync(dir).filter((f) => f.endsWith('.json')).map((f) => f.slice(0, -5));

test('every sample round-trips without losing or inventing a field', () => {
  assert.equal(names.length, 4);
  for (const n of names) assert.deepEqual(parseReport(read(n)), JSON.parse(read(n)), n);
});

test('samples carry the exit codes they are described with', () => {
  assert.deepEqual(Object.fromEntries(names.map((n) => [n, parseReport(read(n)).exit_code])), { clock_tf_sim: 1, crash_frozen: 1, healthy: 0, regression_diff: 3 });
});

test('timestamps match the ones mcap-trust printed, to the nanosecond', () => {
  for (const n of names) {
    for (const f of parseReport(read(n)).findings) if (f.start_ns) assert.equal(rfc3339(BigInt(f.start_ns)), f.time);
  }
});

test('bare 64-bit numbers keep every digit', () => {
  const text = read('healthy').replace(/"start_ns": "(\d+)"/, '"start_ns": 1760000000123456789');
  assert.equal(parseReport(text).recordings.recording!.start_ns, '1760000000123456789');
});

test('scrubbing arithmetic is exact at the ends', () => {
  const s = spanOf(parseReport(read('healthy')).recordings.recording!);
  assert.equal(instant(0, s), s.start);
  assert.equal(instant(1, s), s.start + s.dur);
  assert.ok(Math.abs(fraction(instant(0.37, s), s) - 0.37) < 1e-8);
  assert.equal(fraction(5n, { start: 5n, dur: 0n }), 0);
  assert.equal(spanLabel(90_000_000_000_000n), '1d 01:00:00');
});

test('jumping to a finding lands on its exact nanosecond', () => {
  for (const n of names) {
    const r = parseReport(read(n));
    for (const f of r.findings) {
      if (!f.start_ns) continue;
      const s = spanOf(r.recordings[f.recording]!);
      if (BigInt(f.start_ns) < s.start) continue; // clock windows can open just before the first message
      assert.equal(instant(fraction(f.start_ns, s), s), BigInt(f.start_ns));
    }
  }
  const day = { start: 1760000000000000001n, dur: 86_400_000_000_007n };
  for (let k = 1n; k < 500n; k++) assert.equal(instant(fraction(day.start + k * 172_799_999_983n, day), day), day.start + k * 172_799_999_983n);
});

test('views are derived from the report', () => {
  const crash = parseReport(read('crash_frozen'));
  const rec = crash.recordings.recording!;
  assert.equal(tape(rec, crash.findings).cut, rec.integrity.last_valid_offset);
  assert.equal(frozenViews(crash, 'recording')[0]!.repeats, 200);
  assert.deepEqual(tfEdges(crash, 'recording').map((e) => e.kind), ['missing', 'missing']);
  assert.ok(lanes(crash, 'recording').lanes.some((l) => l.topic === null), 'a missing topic still gets a lane');

  const clocks = parseReport(read('clock_tf_sim'));
  assert.deepEqual(waves(clocks, 'recording').map((w) => w.what), ['clock drift', 'offset step', 'worst skew', 'backward jump', 'simulation speed']);
  assert.equal(tfEdges(clocks, 'recording')[0]!.lagMs?.toFixed(1), '268.4');

  const diff = parseReport(read('regression_diff'));
  assert.equal(focusSide(diff), 'candidate');
  assert.deepEqual(brackets(diff).map((b) => [b.start.event, b.end.event]), [['brake_cmd', 'stopped']]);
  assert.equal(defaultAnchor(diff, brackets(diff)), 'brake_cmd#1');
});

test('a transform that never covers the scans is not described as lag', () => {
  const r = parseReport(read('clock_tf_sim'));
  const f = r.findings.find((x) => x.id === 'TIME002')!;
  assert.equal(tfEdges(r, 'recording')[0]!.headline, '268.4 ms');
  f.message = '40 of 600 scans have no usable odom -> base_link: 40 come before the first transform';
  f.evidence.timestamp_lag_p95_ns = '10000000';
  const e = tfEdges(r, 'recording')[0]!;
  assert.deepEqual([e.headline, e.caption], ['40 of 600', 'scans have no usable transform']);
  assert.equal(e.headlineLimitMs, null);
});

test('reports written before the 1.x additions still load', () => {
  const old = JSON.parse(read('healthy'));
  const rec = old.recordings.recording;
  delete rec.integrity.index_matches_chunks;
  for (const k of ['structure_complete', 'content_complete', 'orphan_messages']) delete rec.coverage[k];
  assert.deepEqual(parseReport(JSON.stringify(old)), old);
});

test('unfamiliar and empty reports still produce views', () => {
  const r: Report = parseReport(read('healthy'));
  const rec = r.recordings.recording!;
  Object.assign(rec, { start_ns: null, end_ns: null, duration_ns: '0', messages: 0, size_bytes: 0, topics: [] });
  Object.assign(rec.integrity, { chunks: 0, last_valid_offset: 0, structure: 'truncated', data_section_complete: false });
  const again = parseReport(JSON.stringify(r));
  assert.deepEqual(tape(rec, []).cells, []);
  assert.deepEqual(lanes(again, 'recording').lanes, []);
  assert.equal(frozenViews(again, 'recording')[0]!.topic, null);
  assert.deepEqual(tfEdges(again, 'recording'), []);
});

test('files that are not reports are refused with a useful message', () => {
  const fails = (text: string, re: RegExp) => assert.throws(() => parseReport(text), (e) => e instanceof ReportError && re.test(e.message));
  fails('{', /Not valid JSON/);
  fails('[]', /expected an object/);
  fails('{"a":1}', /not an mcap-trust report/);
  fails('{"mcap_trust_profile":1}', /baseline profile/);
  fails(read('healthy').replace('"schema_version": "1.0"', '"schema_version": "2.0"'), /2\.0 is not supported/);
  fails(read('healthy').replace('"exit_code": 0', '"exit_code": "x"'), /exit_code: expected a number/);
});
