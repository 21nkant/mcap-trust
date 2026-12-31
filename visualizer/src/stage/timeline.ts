import { AdditiveBlending, BufferAttribute, BufferGeometry, DoubleSide, Group, Mesh, OctahedronGeometry, PlaneGeometry, ShaderMaterial } from 'three';
import { lanes, type Lane } from '../lib/model.ts';
import type { Report } from '../lib/schema.ts';
import { lidarLanes, MAX_RINGS, ringRadius, signalAt } from '../lib/story.ts';
import { glow, K, neon, panel, PEAK, TONE, type Label, type Stagehand, type StageSet } from './kit.ts';

const STEPS = 720;
/** The recording runs clockwise around the robot, with a gap between its end and its start. */
const ARC = Math.PI * 1.9;
const START = Math.PI * 0.55;
const angle = (u: number) => START + u * ARC;

/** One ring per topic: flat strips in a single mesh, with the state of every slice baked in. */
function rings(all: Lane[]): BufferGeometry {
  const pos: number[] = [];
  const time: number[] = [];
  const tone: number[] = [];
  const kind: number[] = [];
  const index: number[] = [];
  all.forEach((l, i) => {
    const r = ringRadius(i);
    const y = 0.16 + i * 0.075;
    const rate = l.topic?.rate_hz ?? 0;
    const ticks = Math.round(60 + 46 * Math.log2(1 + rate));
    for (let k = 0; k <= STEPS; k++) {
      const u = k / STEPS;
      const quiet = l.quiet.some((q) => u >= q.from && u <= q.to);
      const mark = l.marks.find((m) => m.to > m.from && u >= m.from && u <= m.to);
      const outside = l.presence !== 'recorded' || u < l.from || u > Math.max(l.to, l.from + 0.004);
      const c = glow(l.presence === 'absent' || l.presence === 'empty' ? TONE[l.status] : quiet ? K.red : mark ? TONE[mark.finding.severity] : l.presence === 'unknown' ? K.mute : K.cyan);
      // 0 messages, 1 silence inside a finding, 2 nothing recorded, 3 outside the topic's own span
      const what = l.presence !== 'recorded' ? 2 : quiet ? 1 : outside ? 3 : 0;
      for (const side of [0, 1]) {
        const q = r + (side - 0.5) * 0.2;
        pos.push(Math.cos(angle(u)) * q, y, Math.sin(angle(u)) * q);
        time.push(u, side, ticks);
        tone.push(c.r, c.g, c.b);
        kind.push(what);
      }
      if (k < STEPS) {
        const a = i * (STEPS + 1) * 2 + k * 2;
        index.push(a, a + 1, a + 2, a + 1, a + 3, a + 2);
      }
    }
  });
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array(pos), 3));
  g.setAttribute('aTime', new BufferAttribute(new Float32Array(time), 3));
  g.setAttribute('aTone', new BufferAttribute(new Float32Array(tone), 3));
  g.setAttribute('aKind', new BufferAttribute(new Float32Array(kind), 1));
  g.setIndex(index);
  return g;
}

export function timelineSet(report: Report, side: string, hand: Stagehand): StageSet {
  const data = lanes(report, side);
  const shown = data.lanes.slice(0, MAX_RINGS);
  const lidar = lidarLanes(data.lanes);
  const root = new Group();
  const mat = new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending, side: DoubleSide,
    uniforms: { uP: { value: 0 }, uTime: { value: 0 } },
    vertexShader: 'attribute vec3 aTime,aTone; attribute float aKind; varying vec3 vT,vC; varying float vK; void main(){ vT=aTime; vC=aTone; vK=aKind; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.); }',
    fragmentShader: `uniform float uP,uTime; varying vec3 vT,vC; varying float vK;
      void main(){ float u=clamp(vT.x,0.,1.); float across=clamp(vT.y,0.,1.); float seen=step(u,uP); float rim=smoothstep(.34,.5,abs(across-.5));
        float tick=smoothstep(.5,.2,abs(fract(u*vT.z)-.5)); float a;
        if(vK<.5) a=mix(.10,.42,seen)*(.2+tick)+rim*mix(.08,.34,seen)+1.4*exp(-max(0.,uP-u)*70.)*seen;
        else if(vK<1.5) a=rim*mix(.5,1.8,seen)+seen*(.18+.14*sin(uTime*9.))*step(.5,fract(u*180.));
        else if(vK<2.5) a=step(.55,fract(u*70.))*(.5+rim);
        else a=.05*rim;
        gl_FragColor=vec4(clamp(vC*a,0.,${PEAK}),1.); }`,
  });
  const disc = new Mesh(rings(shown), mat);
  disc.frustumCulled = false;
  root.add(disc);

  const outer = ringRadius(Math.max(0, shown.length - 1)) + 0.5;
  const hand3 = new Group();
  const blade = panel('uniform vec3 uColor; vec4 paint(vec2 uv){ return vec4(uColor, pow(1.-uv.y,2.6)*.2+exp(-uv.y*40.)*1.3); }', { uColor: { value: glow(K.cyan) } });
  hand3.add(new Mesh(new PlaneGeometry(outer - 1.9, 1.9).translate((outer + 1.9) / 2, 1.05, 0), blade));
  root.add(hand3);

  // one marker and at most five labels for the findings that have a time
  const flags = shown.flatMap((l, i) => l.marks.map((m) => ({ m, i, l }))).slice(0, 40);
  const gems = flags.map(({ m, i }) => {
    const gem = new Mesh(new OctahedronGeometry(0.13), neon(TONE[m.finding.severity], 2.4));
    gem.position.set(Math.cos(angle(m.from)) * ringRadius(i), 0.42 + i * 0.075, Math.sin(angle(m.from)) * ringRadius(i));
    root.add(gem);
    return gem;
  });
  const tags: Label[] = flags.slice(0, 5).map(({ m, l }, k) => {
    const t = hand.label(`${m.finding.id} ${l.name}`, { tone: TONE[m.finding.severity] });
    t.at.copy(gems[k]!.position);
    t.at.y += 0.6;
    return t;
  });
  const gone = shown.flatMap((l, i) => (l.presence === 'absent' ? [{ l, i }] : [])).slice(0, 2).map(({ l, i }) => {
    const t = hand.label(l.name, { tone: TONE[l.status], sub: 'absent' });
    const a = angle(0.8);
    t.at.set(Math.cos(a) * ringRadius(i), 0.6, Math.sin(a) * ringRadius(i));
    return t;
  });
  const lost = hand.label('', { size: 'tag', tone: K.red });
  lost.at.set(-0.3, 2.45, 0);

  return {
    root,
    update(f, rig) {
      mat.uniforms.uP!.value = f.p;
      mat.uniforms.uTime!.value = f.t;
      hand3.rotation.y = -angle(f.p);
      gems.forEach((g, i) => {
        const near = Math.max(0, 1 - Math.abs(f.p - flags[i]!.m.from) * 16);
        g.rotation.y = f.t * 1.5;
        g.scale.setScalar(1 + near * 1.3);
      });
      for (const t of [...tags, ...gone]) t.show(true);
      const quiet = [lidar.scan, lidar.cloud].find((l) => signalAt(l, f.p) === 'quiet');
      lost.show(!!quiet);
      if (quiet) lost.set(`${quiet.name} is silent`);
      rig.place(0, 0, 0, 1);
      rig.setAccent(quiet ? K.red : K.cyan);
      rig.drive(f.p * 60, signalAt(lidar.scan, f.p) === 'quiet' ? 0 : f.t * 5, f.t);
    },
    shoot(f, o) {
      const a = 0.95 + 0.22 * Math.sin(f.t * 0.12);
      const r = 7.2 + shown.length * 0.13;
      o.pos.set(Math.cos(a) * r * 0.86, 4.1, Math.sin(a) * r * 0.98);
      o.target.set(0, 0.55, 0);
    },
  };
}
