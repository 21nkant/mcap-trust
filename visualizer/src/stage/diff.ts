import { AdditiveBlending, BoxGeometry, CylinderGeometry, Group, Mesh, PlaneGeometry, TorusGeometry, type MeshBasicMaterial } from 'three';
import type { Bracket } from '../lib/model.ts';
import type { Report } from '../lib/schema.ts';
import { HOLD, race, raceAt, SNAP, TOTAL, TRACK, trackX } from '../lib/story.ts';
import { spanLabel } from '../lib/time.ts';
import { clamp, glow, K, lerp, lines, neon, panel, ripple, smooth, wire, type Label, type Stagehand, type StageSet } from './kit.ts';
import { Rig } from './robot.ts';

const LANE = 1.35;
const APART = 1.5;
const REST = 3.5; // seconds at rest before a playing comparison starts over
type Side = 'baseline' | 'candidate';

/** Two holograms on one track. Distance is illustrative; the seconds and who stops when are measured. */
export function diffSet(report: Report, pairs: Bracket[], anchor: string | null, hand: Stagehand): StageSet {
  const root = new Group();
  const r = race(report, pairs, anchor);
  const failed = r?.span?.failed ?? false;
  const tones: Record<Side, string> = { baseline: K.cyan, candidate: failed || !r ? K.red : K.violet };
  const rigs: Record<Side, Rig> = { baseline: new Rig(tones.baseline), candidate: new Rig(tones.candidate) };
  const lane: Record<Side, number> = { baseline: -LANE, candidate: LANE };
  root.add(rigs.baseline.root, rigs.candidate.root);

  // -- track
  const xs = [-9, 13] as const;
  for (const z of [-2.75, 0, 2.75]) root.add(new Mesh(new BoxGeometry(xs[1] - xs[0], 0.02, z ? 0.04 : 0.02).translate((xs[0] + xs[1]) / 2, 0.02, z), neon(z ? K.blue : K.mute, z ? 2 : 0.8)));
  const slats: number[] = [];
  for (let x = xs[0]; x <= xs[1]; x += 0.5) slats.push(x, 0.015, -2.7, x, 0.015, 2.7);
  root.add(lines(slats, wire(K.blue, 0.8, 0.22)));

  // -- the event both runs share
  const gate = new Group();
  gate.add(new Mesh(new BoxGeometry(0.05, 0.03, 5.6).translate(0, 0.03, 0), neon(K.cyan, 2.6)));
  gate.add(new Mesh(new PlaneGeometry(5.6, 2.3).rotateY(Math.PI / 2).translate(0, 1.15, 0), panel('uniform vec3 uColor; vec4 paint(vec2 uv){ return vec4(uColor,pow(1.-uv.y,2.4)*.22); }', { uColor: { value: glow(K.cyan) } })));
  root.add(gate);
  const shocks = [0, 1, 2].map((i) => {
    const s = ripple(i ? K.cyan : K.ice, 12);
    s.mesh.position.y += i * 0.02;
    root.add(s.mesh);
    return s;
  });
  const dome = new Mesh(new TorusGeometry(1, 0.012, 6, 96), neon(K.cyan, 2.4, 0.99));
  (dome.material as MeshBasicMaterial).blending = AdditiveBlending; // so it fades to nothing, not to black
  dome.rotation.y = Math.PI / 2;
  root.add(dome);

  // -- measured time from the anchor, as light laid on the floor
  const strip = (tone: string) => {
    const m = new Mesh(new BoxGeometry(1, 0.03, 0.62).translate(0.5, 0.03, 0), neon(tone, 1.25, 0.85));
    root.add(m);
    return m;
  };
  const trail = { baseline: strip(K.green), candidate: strip(K.green), over: strip(failed ? K.red : K.violet) };
  const stretch = (m: Mesh, x0: number, x1: number, z: number) => {
    m.visible = x1 - x0 > 0.02;
    m.scale.x = Math.max(0.001, x1 - x0);
    m.position.set(x0, 0, z);
  };

  // -- events along each lane
  const posts = r
    ? (['baseline', 'candidate'] as const).flatMap((side) =>
        r.marks[side].filter((m) => !m.anchor && m.at >= r.from && m.at <= r.to).map((m) => {
          const g = new Group();
          const c = m.missing ? K.red : K.ink;
          g.add(new Mesh(new CylinderGeometry(0.018, 0.018, 1.5, 6).translate(0, 0.75, 0), neon(c, 1.6)), new Mesh(new BoxGeometry(0.05, 0.03, 2.2).translate(0, 0.03, 0), neon(c, 1.4)));
          g.position.set(trackX(r, side, m.at), 0, lane[side]);
          root.add(g);
          return { g, side, m };
        }),
      )
    : [];
  const tags = posts.slice(0, hand.cinema ? 4 : 12).map(({ m, side, g }) => {
    const l = hand.label(m.missing ? `✕ no ${m.label}` : m.label, { tone: m.missing ? K.red : K.ink });
    return { l, side, g };
  });

  const name = (s: Side) => report.recordings[s]?.path.split(/[\\/]/).pop() ?? 'saved profile';
  const names = { baseline: hand.label('BASELINE', { size: 'tag', tone: tones.baseline, sub: name('baseline') }), candidate: hand.label('CANDIDATE', { size: 'tag', tone: tones.candidate, sub: name('candidate') }) };
  const times: Record<Side, Label> = { baseline: hand.label('', { size: 'big', tone: K.ink }), candidate: hand.label('', { size: 'big', tone: failed ? K.red : K.ink }) };
  const shared = r?.marks.baseline.find((m) => m.anchor);
  const pin = hand.label(shared?.label ?? '', { size: 'tag', tone: K.cyan });
  const b0 = report.recordings.baseline?.start_ns;
  const c0 = report.recordings.candidate?.start_ns;
  const lead = b0 && c0 ? BigInt(c0) - BigInt(b0) : null;
  const apart = hand.label(lead === null ? 'not aligned yet' : `${spanLabel(lead)} apart`, { size: 'big', tone: K.amber, sub: lead === null ? '' : `the candidate was recorded ${lead < 0n ? 'earlier' : 'later'}` });
  apart.at.set(1.2, 3.1, 0);

  let clock = 0;
  let asked = false; // "Snap again" pressed while paused: play once
  let opened = false;
  let rest = 0;
  let lookAt = 0;

  return {
    root,
    busy: () => asked && !!r,
    replay() {
      clock = rest = 0;
      asked = true;
    },
    update(f, rig) {
      rig.root.visible = false;
      if (!r) {
        // Nothing to align: both stand still, and no event is drawn.
        for (const s of ['baseline', 'candidate'] as const) {
          rigs[s].place(1, lane[s], 0, 0.9);
          rigs[s].drive(0, 0, 0);
          names[s].at.set(1, 2.1, lane[s]);
          times[s].show(false);
        }
        for (const o of [gate, dome, ...shocks.map((s) => s.mesh), ...Object.values(trail)]) o.visible = false;
        pin.show(false);
        apart.show(false);
        return;
      }
      if (!opened && !f.moving && !asked) {
        // Opened while paused: show the result. Pressing Play then starts from the beginning.
        clock = TOTAL;
        rest = REST;
      }
      opened = true;
      if (f.moving) asked = false; // playback drives it now, so Pause stops it
      if (f.still) clock = TOTAL;
      else if (f.moving || asked) clock += f.dt;
      if (clock >= TOTAL) {
        asked = false;
        rest += f.moving ? f.dt : 0;
        if (rest > REST && !hand.cinema && f.moving) clock = rest = 0;
      }
      const q = raceAt(r, clock);
      const off = (1 - q.snap) * APART;
      const shift: Record<Side, number> = { baseline: -off, candidate: off };
      for (const s of ['baseline', 'candidate'] as const) {
        const x = trackX(r, s, q.s) + shift[s];
        const ends = r.span?.[s] ?? 0;
        rigs[s].place(x - 1.3, lane[s], 0, 0.9); // the nose crosses the line when the event is logged
        rigs[s].drive(trackX(r, s, q.s), f.t * 5, f.t, r.span && q.s > 0 ? (q.s < ends ? 1 : 0.35) : 0);
        names[s].at.set(x - 1.5, 1.95, lane[s]);
        const on = !!r.span && q.s > 0;
        times[s].show(on);
        if (on) {
          const shown = clamp(q.s, 0, ends);
          const extra = s === 'candidate' ? r.span!.candidate - r.span!.baseline : 0;
          times[s].set(`${shown.toFixed(2)} s`, q.s >= ends ? (extra ? `${extra > 0 ? '+' : ''}${extra.toFixed(2)} s against baseline` : `to ${r.span!.end}`) : undefined);
          times[s].at.set(x + 0.75, 0.85, lane[s]);
        }
      }
      const reach = (s: Side) => (r.span && q.s > 0 ? trackX(r, s, q.s) : 0);
      const base = reach('baseline');
      const full = r.span ? trackX(r, 'baseline', r.span.baseline) : 0;
      stretch(trail.baseline, 0, base, lane.baseline);
      stretch(trail.candidate, 0, Math.min(reach('candidate'), full), lane.candidate);
      stretch(trail.over, full, reach('candidate'), lane.candidate);
      if (failed) (trail.over.material as MeshBasicMaterial).color.copy(glow(K.red, 1.5 + 0.5 * Math.sin(f.t * 6)));

      for (const { g, side, m } of posts) g.position.x = trackX(r, side, m.at) + shift[side];
      for (const { l, side, g } of tags) l.at.set(g.position.x, 1.72, lane[side]);

      const together = clock > HOLD + 0.2;
      gate.visible = together;
      pin.show(true);
      pin.at.set(0, 2.55, -2.6);
      apart.show(!together);
      shocks.forEach((s, i) => {
        const age = q.shock === null ? -1 : q.shock - i * 0.12;
        s.set(10 * (1 - Math.exp(-age * 2)), age > 0 ? 1.5 * clamp(1 - age / 1.5) : 0);
      });
      dome.visible = q.shock !== null;
      dome.scale.setScalar(Math.max(0.01, 4.4 * (1 - Math.exp(-(q.shock ?? 0) * 3.4))));
      (dome.material as MeshBasicMaterial).color.copy(glow(K.cyan, 2.6 * clamp(1 - (q.shock ?? 0) / 0.9)));
      lookAt = r.span ? smooth(clamp((q.s - r.from) / (r.to - r.from))) : 0;
    },
    shoot(f, o) {
      const k = lookAt;
      const kick = clock > HOLD && clock < HOLD + SNAP ? 0.5 * Math.sin(((clock - HOLD) / SNAP) * Math.PI) : 0;
      o.pos.set(lerp(-2.2, 5.2, k) + 0.25 * Math.sin(f.t * 0.3), lerp(3.7, 4.1, k) - kick * 0.4, lerp(11.2, 9.8, k) - kick);
      o.target.set(lerp(-1.2, TRACK * 0.5, k), 0.95, 0);
    },
  };
}
