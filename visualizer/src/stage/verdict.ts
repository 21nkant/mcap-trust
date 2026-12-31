import { BoxGeometry, Group, Mesh, OctahedronGeometry, type MeshBasicMaterial } from 'three';
import { lanes, verdictOf, verdictRows } from '../lib/model.ts';
import type { Report } from '../lib/schema.ts';
import { lidarLanes, signalAt } from '../lib/story.ts';
import { edges, glow, neon, ring, ripple, smooth, TONE, wire, type Stagehand, type StageSet } from './kit.ts';

const RADIUS = 4.3;

/** Every check stands around the robot, coloured by its result. */
export function verdictSet(report: Report, side: string, hand: Stagehand): StageSet {
  const root = new Group();
  const rows = verdictRows(report);
  const tone = TONE[verdictOf(report).tone];
  const lidar = lidarLanes(lanes(report, side).lanes);
  const posts = rows.map((r, i) => {
    const a = (i / rows.length) * Math.PI * 2;
    const loud = r.status === 'fail' || r.status === 'warn';
    const h = r.status === 'fail' ? 1.5 : r.status === 'warn' ? 1.1 : r.status === 'pass' ? 0.55 : 0.25;
    const c = TONE[r.status];
    const g = new Group();
    g.position.set(Math.cos(a) * RADIUS, 0, Math.sin(a) * RADIUS);
    g.rotation.y = -a;
    g.add(new Mesh(new BoxGeometry(0.05, h, 0.05).translate(0, h / 2, 0), neon(c, loud ? 2 : 0.9)));
    const gem = new OctahedronGeometry(loud ? 0.24 : 0.13);
    // A required check that could not run is an empty outline: there is no result to fill it with.
    const top = r.blocked ? edges(gem, wire(c, 2.4, 1)) : new Mesh(gem, neon(c, r.status === 'not_evaluable' ? 0.8 : loud ? 2.4 : 1.5));
    top.position.y = h + 0.3;
    g.add(top);
    root.add(g);
    return { top, h, loud, r, g };
  });
  for (const { r, g, h } of posts.filter((x) => x.loud).slice(0, 6)) {
    const l = hand.label(r.id, { tone: TONE[r.status], sub: r.blocked ? 'COULD NOT RUN' : r.title });
    l.at.set(g.position.x, h + 0.95, g.position.z);
  }
  const floor = [2.6, RADIUS].map((x) => {
    const o = ring(x, 0.02, neon(tone, 2.2), 128);
    o.position.y = 0.04;
    root.add(o);
    return o;
  });
  const wave = ripple(tone, 12);
  root.add(wave.mesh);

  return {
    root,
    update(f, rig) {
      for (const { top, h, loud } of posts) {
        top.rotation.y = f.t * (loud ? 1.6 : 0.6);
        top.position.y = h + 0.3 + (loud ? 0.06 * Math.sin(f.t * 3) : 0);
      }
      const k = (f.t * 0.35) % 1;
      wave.set(2.6 + k * 8, 1 - k);
      (floor[0]!.material as MeshBasicMaterial).color.copy(glow(tone, 1.8 + 0.6 * Math.sin(f.t * 2)));
      rig.place(0, 0, 0, 1.15);
      rig.setAccent(tone);
      rig.drive(f.p * 60, signalAt(lidar.scan, f.p) === 'quiet' ? 0 : f.t * 5, f.t);
    },
    shoot(f, o) {
      const k = smooth(f.age / 4.5);
      const a = 0.62 + 0.16 * f.t;
      const r = 6.2 + 3.4 * k;
      o.pos.set(Math.cos(a) * r, 1.9 + 2.3 * k, Math.sin(a) * r);
      o.target.set(0, 0.95, 0);
    },
  };
}
