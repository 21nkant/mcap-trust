import {
  AdditiveBlending, BufferAttribute, BufferGeometry, DoubleSide, Group, IcosahedronGeometry, Mesh, MeshBasicMaterial, PlaneGeometry, Points, ShaderMaterial, Vector3, type LineBasicMaterial,
} from 'three';
import { frozenViews, lanes, spanOf, check } from '../lib/model.ts';
import type { Report, TopicRow } from '../lib/schema.ts';
import { HOLD_TEXT, holdAt, lidarLanes, repeatsAt, signalAt, unflagged } from '../lib/story.ts';
import { fraction, int } from '../lib/time.ts';
import { clamp, edges, glow, hash, holo, K, lines, neon, rand, ring, smooth, wire, type Stagehand, type StageSet } from './kit.ts';

const W = 3.5;
const H = 2.5;
const APEX = new Vector3(0.1, 1.6, -0.9);

/** A picture made of light: a stand-in for one payload, chosen by its number. Same number, same picture. */
function screen(seed: number) {
  const cols = 84;
  const rows = 60;
  const pts = new Float32Array(cols * rows * 3);
  for (let y = 0, i = 0; y < rows; y++) for (let x = 0; x < cols; x++, i += 3) pts.set([(x / (cols - 1) - 0.5) * W, (y / (rows - 1) - 0.5) * H, 0], i);
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(pts, 3));
  const m = new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending,
    uniforms: { uFrame: { value: 0 }, uSeed: { value: (seed % 1000) / 7 }, uPx: { value: 700 }, uNear: { value: glow(K.ice) }, uFar: { value: glow(K.blue) }, uOn: { value: 1 } },
    vertexShader: `uniform float uFrame,uSeed,uPx,uOn; uniform vec3 uNear,uFar; varying vec3 vC;
      float h(vec2 p){ return fract(sin(dot(p,vec2(41.3,289.1))+uSeed)*43758.5453); }
      void main(){ vec2 uv=position.xy/vec2(${W.toFixed(1)},${H.toFixed(1)}); float s=uFrame*.045+uSeed;
        // a corridor: floor and walls run to a vanishing point, boxes drift through
        float wall=max(abs(uv.x)*1.25,abs(uv.y)*1.7); float d=clamp(wall*1.3,0.,1.); float run=fract(1./(wall+.09)*.55+s);
        float v=d*(.35+.65*smoothstep(.0,.12,run)*smoothstep(1.,.55,run));
        for(int k=0;k<4;k++){ float q=float(k); vec2 c=vec2(sin(s*1.7+q*2.4)*.34,-.12+.17*sin(s*1.1+q*4.)); vec2 b=vec2(.055+.05*h(vec2(q,1.)),.09+.09*h(vec2(q,2.))); vec2 e=abs(uv-c)-b; if(max(e.x,e.y)<0.){ v=.62+.38*h(vec2(q,3.)); d=.85; } }
        v*=.82+.18*h(floor(position.xy*24.)+floor(uFrame));
        vec3 p=position; p.z+=d*.42; vC=mix(uFar,uNear,v)*(.14+1.7*v*v)*uOn; vec4 mv=modelViewMatrix*vec4(p,1.); gl_PointSize=clamp(.036*uPx/-mv.z,1.5,9.); gl_Position=projectionMatrix*mv; }`,
    fragmentShader: 'varying vec3 vC; void main(){ vec2 q=abs(gl_PointCoord-.5); if(max(q.x,q.y)>.42) discard; gl_FragColor=vec4(vC,1.); }',
  });
  const o = new Points(g, m);
  o.frustumCulled = false;
  return { points: o, m };
}

interface Cone {
  root: Group;
  center: Vector3;
  update(frame: number, stuck: boolean, on: boolean, px: number): void;
}

/** Projector rays from the robot to a floating frame. */
function cone(topic: TopicRow, center: Vector3): Cone {
  const root = new Group();
  const face = new Group();
  face.position.copy(center);
  face.lookAt(center.x * 0.45, center.y + 0.2, 9);
  const s = screen(hash(topic.topic));
  face.add(s.points);
  const back = new Mesh(new PlaneGeometry(W + 0.16, H + 0.16), new MeshBasicMaterial({ color: '#02050b', transparent: true, opacity: 0.72, side: DoubleSide }));
  back.position.z = -0.05;
  back.renderOrder = -1;
  face.add(back);
  face.updateMatrix();
  const corners = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([x, y]) => new Vector3((x! * (W + 0.16)) / 2, (y! * (H + 0.16)) / 2, 0));
  const border = neon(K.cyan, 1.7);
  corners.forEach((a, i) => {
    const b = corners[(i + 1) % 4]!;
    const bar = new Mesh(new PlaneGeometry(a.distanceTo(b) + 0.03, 0.03), border);
    bar.position.copy(a).lerp(b, 0.5);
    bar.rotation.z = i % 2 ? Math.PI / 2 : 0;
    face.add(bar);
  });
  root.add(face);
  const world = corners.map((c) => c.clone().applyMatrix4(face.matrix));
  const rays = wire(K.cyan, 1.1, 0.7);
  root.add(lines(world.flatMap((c) => [...APEX.toArray(), ...c.toArray()]), rays));
  const sides: number[] = [];
  world.forEach((c, i) => sides.push(...APEX.toArray(), ...c.toArray(), ...world[(i + 1) % 4]!.toArray()));
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array(sides), 3));
  const mist = new MeshBasicMaterial({ color: glow(K.cyan, 0.05), transparent: true, blending: AdditiveBlending, depthWrite: false, side: DoubleSide });
  root.add(new Mesh(g, mist));
  return {
    root, center,
    update(frame, stuck, on, px) {
      const u = s.m.uniforms;
      u.uFrame!.value = frame;
      u.uPx!.value = px;
      u.uOn!.value = on ? 1 : 0.12;
      u.uNear!.value.copy(stuck ? glow('#ff8fa3', 1.1) : glow(K.ice));
      u.uFar!.value.copy(stuck ? glow(K.red, 0.9) : glow(K.blue));
      const c = stuck ? K.red : K.cyan;
      border.color.copy(glow(c, stuck ? 2.6 : 1.7));
      (rays as LineBasicMaterial).color.copy(glow(c, 1.1));
      mist.color.copy(glow(c, 0.05));
    },
  };
}

export function frozenSet(report: Report, side: string, selected: number | null, hand: Stagehand, pixels: () => number): StageSet {
  const views = frozenViews(report, side);
  const v = views.find((x) => x.index === selected && x.frozen) ?? views[0]!;
  const span = spanOf(report.recordings[side]!);
  const row = check(report, side, 'STALE001');
  const lidar = lidarLanes(lanes(report, side).lanes);
  const root = new Group();
  const pair = v.reference && v.topic;
  const main = v.topic ? cone(v.topic, new Vector3(pair ? 2.75 : 0, 3.35, 0.5)) : null;
  const other = v.reference ? cone(v.reference, new Vector3(v.topic ? -2.75 : 0, 3.35, 0.5)) : null;
  for (const c of [main, other]) if (c) root.add(c.root);

  /** Number of the message at the playhead. */
  const message = (tp: TopicRow, p: number) => {
    const a = tp.first_ns ? fraction(tp.first_ns, span) : 0;
    const b = tp.last_ns ? fraction(tp.last_ns, span) : 1;
    return Math.floor(clamp((p - a) / Math.max(1e-9, b - a)) * (tp.messages - 1));
  };

  // -- the crystal that closes around a stuck stream
  const crystal = new Group();
  const halos: Mesh[] = [];
  const spikes = new Group();
  if (main && v.frozen) {
    const g = new IcosahedronGeometry(1, 1);
    const pos = g.getAttribute('position');
    // corners of the same vertex move together, so the shell stays closed
    for (let i = 0; i < pos.count; i++) {
      const k = 1 + 0.16 * (rand(Math.round(pos.getX(i) * 50), Math.round(pos.getY(i) * 50) + 100 * Math.round(pos.getZ(i) * 50)) - 0.4);
      pos.setXYZ(i, pos.getX(i) * k * 2.55, pos.getY(i) * k * 1.95, pos.getZ(i) * k * 1.25);
    }
    g.computeVertexNormals();
    crystal.add(new Mesh(g, holo(K.red, 0.3, 0.05)), edges(g, wire(K.red, 2.2, 0.95), 1));
    for (let i = 0; i < 3; i++) {
      const h = ring(2.75 + i * 0.2, 0.014, neon(K.red, 2.4), 6 + i * 45);
      h.rotation.set(0.15 * (i - 1), 0, 0);
      halos.push(h);
      spikes.add(h);
    }
    crystal.add(spikes);
    crystal.position.copy(main.center);
    crystal.position.z += 0.2;
    root.add(crystal);
  }

  const rate = (t: TopicRow) => `${t.type.split('/').pop()}${t.rate_hz ? ` · publishing at ${t.rate_hz.toFixed(1)} Hz` : ''}`;
  const title = v.topic ? hand.label(v.topic.topic, { size: 'tag', sub: rate(v.topic) }) : hand.label('No sensor stream with content to compare', { tone: K.mute });
  title.at.set(main ? main.center.x : 0, main ? 5.1 : 3, 0.5);
  const state = hand.label('', { size: 'big', tone: K.red });
  state.at.set(main ? main.center.x + 0.3 : 0, 0.95, 1.2);
  if (other && v.reference) {
    const l = hand.label(v.reference.topic, { size: 'tag', sub: rate(v.reference) });
    l.at.set(other.center.x, 5.1, 0.5);
    const s = hand.label(unflagged(row?.status), { size: 'tag', tone: K.mute });
    s.at.set(other.center.x, 1.75, 0.8);
  }

  return {
    root,
    update(f, rig) {
      const hold = holdAt(v, f.p);
      const stuck = hold === 'frozen';
      const px = pixels();
      if (main && v.topic) {
        // The robot rolls on; only the picture stops, at the first repeated message.
        main.update(message(v.topic, stuck ? v.from : f.p), stuck, true, px);
        state.set(hold === 'clear' ? unflagged(row?.status) : stuck && repeatsAt(v, f.p) > 1 ? `×${int(repeatsAt(v, f.p))} identical` : HOLD_TEXT[hold], stuck ? HOLD_TEXT.frozen : undefined);
        state.tone(stuck ? K.red : hold === 'clear' ? K.mute : K.ink);
      } else state.show(false);
      if (other && v.reference) other.update(message(v.reference, f.p), false, true, px);
      crystal.visible = stuck;
      if (stuck) {
        const k = smooth((f.p - v.from) / 0.02);
        crystal.scale.setScalar(1.5 - 0.5 * k + 0.012 * Math.sin(f.t * 6));
        crystal.rotation.y = 0.12 * Math.sin(f.t * 0.6);
        halos.forEach((h, i) => {
          h.rotation.z = f.t * (0.35 + 0.2 * i) * (i % 2 ? -1 : 1);
          (h.material as MeshBasicMaterial).color.copy(glow(K.red, 1.2 + 1.6 * (0.5 + 0.5 * Math.sin(f.t * 6 - i))));
        });
      }
      rig.place(0, -0.9, -Math.PI / 2 + 0.42, 1.12);
      rig.setAccent(K.cyan);
      rig.drive(f.p * 90, signalAt(lidar.scan, f.p) === 'quiet' ? 0 : f.t * 5, f.t);
    },
    shoot(f, o) {
      o.pos.set(1.5 * Math.sin(f.t * 0.2), 2.5, 12.8);
      o.target.set(0, 2.75, 0);
    },
  };
}
