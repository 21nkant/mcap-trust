import {
  AdditiveBlending, BufferAttribute, BufferGeometry, ConeGeometry, CylinderGeometry, DoubleSide, Group, Mesh, OctahedronGeometry, PlaneGeometry, Quaternion, ShaderMaterial, SphereGeometry, Vector3, type MeshBasicMaterial,
} from 'three';
import { lanes, tfEdges, waves, type Wave } from '../lib/model.ts';
import type { Report } from '../lib/schema.ts';
import { lidarLanes, outside, signalAt, signedLimit, tfLayout, waveScale } from '../lib/story.ts';
import { ms } from '../lib/time.ts';
import { glow, K, lines, neon, PEAK, pool, rand, ring, TONE, wire, type Label, type Stagehand, type StageSet } from './kit.ts';

export const MAX_EDGES = 6;
export const MAX_WAVES = 3;
const LENGTH = 11;
const RIBBON_H = 0.62;
const UP = new Vector3(0, 1, 0);

/** Red, green and blue axes, as every robotics viewer draws a coordinate frame. */
function axes(size: number) {
  const g = new Group();
  for (const [dir, color] of [[new Vector3(1, 0, 0), '#ff3355'], [UP, '#2bff88'], [new Vector3(0, 0, 1), '#3d8bff']] as const) {
    const m = neon(color, 1.9);
    const q = new Quaternion().setFromUnitVectors(UP, dir);
    const shaft = new Mesh(new CylinderGeometry(0.024, 0.024, size, 8).translate(0, size / 2, 0), m);
    const tip = new Mesh(new ConeGeometry(0.075, 0.2, 16).translate(0, size + 0.08, 0), m);
    for (const x of [shaft, tip]) {
      x.quaternion.copy(q);
      g.add(x);
    }
  }
  g.add(new Mesh(new SphereGeometry(0.075, 16, 12), neon(K.ice, 2)));
  return g;
}

const beamMaterial = (hex: string, broken: boolean) =>
  new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending, side: DoubleSide,
    uniforms: { uColor: { value: glow(hex) }, uTime: { value: 0 }, uPulse: { value: 0 } },
    vertexShader: 'varying vec2 vUv; varying vec3 vN,vV; void main(){ vUv=uv; vec4 mv=modelViewMatrix*vec4(position,1.); vN=normalize(normalMatrix*normal); vV=normalize(-mv.xyz); gl_Position=projectionMatrix*mv; }',
    fragmentShader: `uniform vec3 uColor; uniform float uTime,uPulse; varying vec2 vUv; varying vec3 vN,vV;
      void main(){ float core=pow(abs(dot(normalize(vN),normalize(vV))),3.); float flow=pow(max(0.,.5+.5*sin(vUv.y*34.-uTime*7.)),4.); ${broken ? 'if(fract(vUv.y*11.)>.45) discard;' : ''}
      gl_FragColor=vec4(clamp(uColor*core*(.55+flow*.9+uPulse),0.,${PEAK}),1.); }`,
  });

/** A ribbon through time. Colour means "outside the limit"; the part not yet played stays dim. */
function ribbon(w: Wave, row: number) {
  const steps = 420;
  const y = waveScale(w);
  const pos: number[] = [];
  const info: number[] = [];
  const index: number[] = [];
  for (let i = 0; i <= steps; i++) {
    const u = i / steps;
    const v = w.value(u);
    const jitter = 0.018 * (rand(i, row) - 0.5) + 0.012 * Math.sin(i * 0.5 + row);
    for (const side of [0, 1]) {
      pos.push((u - 0.5) * LENGTH, (y(v) + jitter) * RIBBON_H, (side - 0.5) * 0.3);
      info.push(u, outside(w, v) ? 1 : 0, side);
    }
    if (i < steps) index.push(i * 2, i * 2 + 1, i * 2 + 2, i * 2 + 1, i * 2 + 3, i * 2 + 2);
  }
  // a curtain hangs from the ribbon to its baseline, so its height reads from any angle
  const zero = y(w.baseline) * RIBBON_H;
  const n = pos.length / 3;
  for (let i = 0; i <= steps; i++) {
    const top = pos[i * 6 + 1]!;
    for (const side of [0, 1]) {
      pos.push(pos[i * 6]!, side ? top : zero, 0);
      info.push(i / steps, info[i * 6 + 1]!, 2 + side);
    }
    if (i < steps) index.push(n + i * 2, n + i * 2 + 1, n + i * 2 + 2, n + i * 2 + 1, n + i * 2 + 3, n + i * 2 + 2);
  }
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array(pos), 3));
  g.setAttribute('aInfo', new BufferAttribute(new Float32Array(info), 3));
  g.setIndex(index);
  const m = new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending, side: DoubleSide,
    uniforms: { uP: { value: 0 }, uTime: { value: 0 }, uGood: { value: glow(K.cyan) }, uBad: { value: glow(TONE[w.severity]) } },
    vertexShader: 'attribute vec3 aInfo; varying vec3 vI; void main(){ vI=aInfo; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.); }',
    fragmentShader: `uniform float uP,uTime; uniform vec3 uGood,uBad; varying vec3 vI;
      void main(){ vec3 I=clamp(vI,0.,3.); I.x=min(I.x,1.); float seen=step(I.x,uP); float rim=smoothstep(.36,.5,abs(I.z-.5)); float head=exp(-max(0.,uP-I.x)*45.)*seen;
      float a=mix(.12,.42+rim*1.7+.2*sin(I.x*160.-uTime*5.),seen)+head*2.; if(I.z>1.5){ float k=I.z-2.; a=mix(.05,.10+.5*k*k,seen)*(.7+.3*step(.5,fract(I.x*150.)))+head*.5; } gl_FragColor=vec4(clamp(mix(uGood,uBad,step(.5,I.y))*a,0.,${PEAK}),1.); }`,
  });
  const o = new Mesh(g, m);
  o.frustumCulled = false;
  return { o, m, y };
}

export function clocksSet(report: Report, side: string, hand: Stagehand): StageSet {
  const root = new Group();
  const lidar = lidarLanes(lanes(report, side).lanes);
  const list = tfEdges(report, side).slice(0, MAX_EDGES);
  const place = new Map([...tfLayout(list)].map(([k, q], i) => [k, new Vector3(q.x * 2.5, 3.75 + q.y * 0.9, 0.5 + 0.7 * Math.sin(i * 2.1))]));

  // -- frames
  const bad = new Set(list.filter((e) => e.status === 'fail' || e.status === 'warn').map((e) => e.child));
  const topics = new Set(list.filter((e) => e.kind === 'source').flatMap((e) => [e.parent, e.child]));
  const nodes: Group[] = [];
  for (const [name, at] of place) {
    const g = new Group();
    g.position.copy(at);
    const tone = bad.has(name) ? K.red : list.some((e) => e.status === 'not_evaluable') ? K.mute : K.green;
    // A topic feeding the transform buffer is not a coordinate frame, so it gets no axes.
    g.add(topics.has(name) ? new Mesh(new OctahedronGeometry(0.26), neon(tone, 1.4)) : axes(0.8), ring(0.5, 0.012, neon(tone, 2.4)));
    root.add(g, lines([at.x, at.y - 0.25, at.z, at.x, 0.02, at.z], wire(tone, 0.7, 0.35)));
    const spot = new Mesh(new PlaneGeometry(1.6, 1.6).rotateX(-Math.PI / 2), pool(tone, 0.6));
    spot.position.set(at.x, 0.015, at.z);
    root.add(spot);
    nodes.push(g);
    const l = hand.label(name, { size: 'tag', tone });
    l.at.copy(at).add(new Vector3(0, -0.6, 0));
  }

  // -- transforms
  const beams = list.map((e, i) => {
    const a = place.get(e.parent)!;
    const b = place.get(e.child)!;
    const dir = b.clone().sub(a);
    const m = beamMaterial(TONE[e.status], e.kind === 'missing');
    const tube = new Mesh(new CylinderGeometry(0.055, 0.055, Math.max(0.01, dir.length() - 0.9), 12, 1, true), m);
    tube.position.copy(a).lerp(b, 0.5);
    tube.quaternion.setFromUnitVectors(UP, dir.clone().normalize());
    root.add(tube);
    const stamp = new Mesh(new SphereGeometry(0.13, 20, 14), neon(K.cyan, 2.6));
    const late = new Mesh(new SphereGeometry(0.13, 20, 14), neon(TONE[e.status], 2.6));
    if (e.kind !== 'missing') root.add(stamp);
    if (e.kind === 'lagging') root.add(late);
    const mid = a.clone().lerp(b, 0.5);
    if (e.kind === 'lagging') {
      const l = hand.label(e.headline, { size: 'big', tone: TONE[e.status], sub: [e.caption, e.headlineLimitMs !== null && `limit ${ms(e.headlineLimitMs)}`].filter(Boolean).join(' · ') });
      l.at.copy(mid).add(new Vector3(0, 0.95, 0));
    } else {
      const l = hand.label(e.kind === 'missing' ? 'MISSING' : e.note, { tone: TONE[e.status] });
      l.at.copy(mid).add(new Vector3(0, 0.4, 0));
    }
    return { e, a, b, m, stamp, late, phase: i * 0.3 };
  });

  // -- waves
  const all = waves(report, side).slice(0, MAX_WAVES);
  const strips = all.map((w, i) => {
    const r = ribbon(w, i);
    const at = new Vector3(0, 0.35 + i * 0.95, -2.6 - i * 0.7);
    r.o.position.copy(at);
    root.add(r.o);
    const zero = r.y(w.baseline) * RIBBON_H;
    root.add(lines([-LENGTH / 2, at.y + zero, at.z, LENGTH / 2, at.y + zero, at.z], wire(K.blue, 0.8, 0.5)));
    const limit = signedLimit(w);
    if (limit !== null) {
      const y = at.y + r.y(limit) * RIBBON_H;
      root.add(lines([-LENGTH / 2, y, at.z, LENGTH / 2, y, at.z], wire(K.amber, 1.5, 0.9)));
    }
    const dot = new Mesh(new SphereGeometry(0.1, 16, 12), neon(K.ice, 3));
    root.add(dot);
    let l: Label | null = null;
    if (!hand.cinema || i < 3) {
      l = hand.label(`${w.label} ${w.readout}`, { size: 'note' });
      l.at.set(-LENGTH / 2 + 1.2, at.y + RIBBON_H + 0.16, at.z);
    }
    return { ...r, w, at, dot, l };
  });

  return {
    root,
    update(f, rig) {
      nodes.forEach((g, i) => {
        g.rotation.y = 0.35 * Math.sin(f.t * 0.5 + i);
      });
      for (const b of beams) {
        b.m.uniforms.uTime!.value = f.t;
        b.m.uniforms.uPulse!.value = b.e.status === 'pass' ? 0 : 0.6 + 0.6 * Math.sin(f.t * 5);
        const k = (0.8 + f.t * 0.45 + b.phase) % 1;
        const put = (o: Mesh, x: number) => {
          o.visible = x > 0.08 && x < 0.92;
          o.position.copy(b.a).lerp(b.b, x);
        };
        put(b.stamp, k);
        put(b.late, k - 0.3); // the newest transform trails the scan it should match
      }
      for (const s of strips) {
        s.m.uniforms.uP!.value = f.p;
        s.m.uniforms.uTime!.value = f.t;
        const v = s.w.value(f.p);
        const hot = outside(s.w, v);
        s.dot.position.set((f.p - 0.5) * LENGTH, s.at.y + s.y(v) * RIBBON_H, s.at.z);
        (s.dot.material as MeshBasicMaterial).color.copy(glow(hot ? TONE[s.w.severity] : K.ice, 3));
        s.l?.tone(hot ? TONE[s.w.severity] : K.ice);
      }
      rig.place(0.6, 0.9, 0.35, 1);
      rig.setAccent(K.cyan);
      rig.drive(f.p * 60, signalAt(lidar.scan, f.p) === 'quiet' ? 0 : f.t * 5, f.t);
    },
    shoot(f, o) {
      o.pos.set(2.6 + 0.9 * Math.sin(f.t * 0.17), 3.1, 11.4);
      o.target.set(0, 2.45, -0.6);
    },
  };
}
