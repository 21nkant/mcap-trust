import {
  AdditiveBlending, BoxGeometry, CylinderGeometry, DoubleSide, Group, InstancedBufferAttribute, InstancedMesh, Matrix4, Mesh, MeshBasicMaterial, PlaneGeometry, Quaternion, ShaderMaterial,
  TetrahedronGeometry, Vector3, type Color,
} from 'three';
import { tape, type CellState } from '../lib/model.ts';
import type { Report } from '../lib/schema.ts';
import { int } from '../lib/time.ts';
import { clamp, edges, glow, K, lines, neon, PEAK, panel, rand, ripple, smooth, wire, type Label, type Stagehand, type StageSet } from './kit.ts';

const PITCH = 1.62;
const SIZE = new Vector3(1.22, 1.5, 1.7);
const LIFT = 1.12;
const TONES: Record<CellState, string> = { valid: K.green, corrupt: K.red, unverified: K.amber, mixed: K.amber };
const MARK: Record<CellState, string> = { valid: '✓ CRC', corrupt: '≈ CORRUPT', unverified: '? no CRC', mixed: '? unsure' };
const SHARDS = 150;

/** Glass blocks with bright edges and a pattern of bits. The part past the laser is lit. */
const blocks = () =>
  new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending, side: DoubleSide,
    uniforms: { uCyan: { value: glow(K.cyan) }, uDim: { value: glow('#3a5f9e') } },
    vertexShader: `attribute vec3 aTone; attribute float aDone; attribute float aSeed; varying vec2 vUv; varying vec3 vTone; varying float vDone,vSeed,vX;
      void main(){ vUv=uv; vTone=aTone; vDone=aDone; vSeed=aSeed+dot(normal,vec3(3.,5.,7.)); vec4 w=modelMatrix*instanceMatrix*vec4(position,1.); vX=w.x; gl_Position=projectionMatrix*viewMatrix*w; }`,
    fragmentShader: `uniform vec3 uCyan,uDim; varying vec2 vUv; varying vec3 vTone; varying float vDone,vSeed,vX;
      float h(vec2 p){ return fract(sin(dot(p,vec2(12.9898,78.233)))*43758.5453); }
      void main(){ vec2 uv=clamp(vUv,0.,1.); vec2 e=min(uv,1.-uv); float m=min(e.x,e.y); float edge=1.-smoothstep(.0,.028,m); float halo=exp(-m*16.);
        vec2 g=uv*vec2(9.,13.); vec2 c=floor(g); vec2 f=fract(g); float r=h(c+vSeed); float bit=step(.42,r)*step(.18,f.x)*step(.28,f.y)*step(.06,m);
        float read=max(vDone,step(vX,0.)); vec3 tone=mix(mix(uDim,uCyan,read),vTone,vDone);
        float fade=smoothstep(17.,6.,abs(vX));
        vec3 col=tone*(edge*mix(.9,2.1,read)+halo*.22+bit*(.10+.55*read*r)+.035);
        gl_FragColor=vec4(min(col*fade,vec3(${PEAK})),1.); }`,
  });

export function scanSet(report: Report, side: string, hand: Stagehand): StageSet {
  const rec = report.recordings[side]!;
  const tp = tape(rec, report.findings.filter((f) => f.recording === side));
  const n = tp.cells.length;
  const root = new Group();
  const cutTone = tp.cut !== null ? K.red : K.green;

  // -- chunks: one draw call, at most 64 instances
  const geo = new BoxGeometry(SIZE.x, SIZE.y, SIZE.z);
  const done = new InstancedBufferAttribute(new Float32Array(Math.max(1, n)), 1);
  const tone = new Float32Array(Math.max(1, n) * 3);
  const seed = new Float32Array(Math.max(1, n));
  tp.cells.forEach((c, i) => {
    glow(TONES[c]).toArray(tone, i * 3);
    seed[i] = rand(i, 77) * 90;
  });
  geo.setAttribute('aDone', done);
  geo.setAttribute('aTone', new InstancedBufferAttribute(tone, 3));
  geo.setAttribute('aSeed', new InstancedBufferAttribute(seed, 1));
  const chunks = new InstancedMesh(geo, blocks(), Math.max(1, n));
  chunks.count = n;
  chunks.frustumCulled = false;
  root.add(chunks);

  // -- conveyor
  const bed = new Mesh(new BoxGeometry(40, 0.06, 2.1).translate(0, 0.18, 0), new MeshBasicMaterial({ color: '#04070d' }));
  root.add(bed);
  for (const z of [-1.05, 1.05]) root.add(new Mesh(new BoxGeometry(40, 0.035, 0.035).translate(0, 0.24, z), neon(K.cyan, 1.5)));
  const slats: number[] = [];
  for (let x = -20; x <= 20; x += PITCH / 2) slats.push(x, 0.225, -1, x, 0.225, 1);
  const belt = lines(slats, wire(K.cyan, 0.7, 0.5));
  root.add(belt);

  // -- laser gate at x = 0
  const gate = new Group();
  const frame = neon(K.cyan, 2.6);
  const H = 2.75;
  const W = 2.9;
  for (const z of [-1, 1]) {
    gate.add(new Mesh(new BoxGeometry(0.07, H, 0.07).translate(0, H / 2, (W / 2) * z), frame));
    const post = new BoxGeometry(0.42, H + 0.2, 0.3).translate(0, H / 2, (W / 2 + 0.2) * z);
    gate.add(new Mesh(post, new MeshBasicMaterial({ color: '#070d18' })), edges(post, wire(K.cyan, 0.9, 0.6)));
  }
  gate.add(new Mesh(new BoxGeometry(0.07, 0.07, W).translate(0, H, 0), frame));
  const sheet = panel(
    `uniform vec3 uColor; uniform float uTime,uFlash; vec4 paint(vec2 uv){ float l=pow(max(0.,.5+.5*sin(uv.y*150.)),6.)*.35; float s=exp(-abs(uv.y-fract(uTime*.55))*26.)*1.5; float side=exp(-min(uv.x,1.-uv.x)*22.)*.7; return vec4(uColor,.13+l+s+side+uFlash); }`,
    { uColor: { value: glow(K.cyan) }, uTime: { value: 0 }, uFlash: { value: 0 } },
  );
  gate.add(new Mesh(new PlaneGeometry(W, H).rotateY(Math.PI / 2).translate(0, H / 2, 0), sheet));
  root.add(gate);

  // -- what the tape runs into: the crash cut, or the end of the file
  const end = new Group();
  root.add(end);
  const wall = panel(
    tp.cut !== null
      ? `uniform vec3 uColor; uniform float uTime; vec4 paint(vec2 uv){ float jag=.80+.12*hash(vec2(floor(uv.x*15.),2.))-.08*abs(fract(uv.x*15.)-.5); float on=step(uv.y,jag); float bars=pow(max(0.,.5+.5*sin(uv.x*110.)),10.); float n=hash(vec2(floor(uv.y*60.),floor(uTime*9.))); return vec4(uColor,on*(.10+bars*.42+.10*n+exp(-abs(uv.y-jag)*40.)*1.2)); }`
      : `uniform vec3 uColor; uniform float uTime; vec4 paint(vec2 uv){ float e=exp(-min(min(uv.x,1.-uv.x),min(uv.y,1.-uv.y))*30.); return vec4(uColor,e+.05); }`,
    { uColor: { value: glow(cutTone, 1.15) }, uTime: { value: 0 } },
  );
  end.add(new Mesh(new PlaneGeometry(tp.cut !== null ? 5.2 : 2.6, tp.cut !== null ? 3.7 : 2.4).rotateY(Math.PI / 2).translate(0.05, tp.cut !== null ? 1.85 : 1.35, 0), wall));
  const spikes: { q: Quaternion; at: Vector3; s: Vector3 }[] = [];
  let shards: InstancedMesh | null = null;
  let thorns: InstancedMesh | null = null;
  if (tp.cut !== null) {
    // jagged teeth in the barrier
    thorns = new InstancedMesh(new CylinderGeometry(0, 0.13, 1, 4), neon('#ff1238', 0.85), 34);
    const m = new Matrix4();
    for (let i = 0; i < 34; i++) {
      const z = -2.5 + (5 * i) / 33;
      const up = i % 2 === 0;
      const h = 0.5 + 1.5 * rand(i, 3);
      const q = new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), (up ? 0 : Math.PI) + 0.5 * (rand(i, 4) - 0.5));
      m.compose(new Vector3(0.05 + 0.25 * (rand(i, 5) - 0.5), up ? h / 2 : 3.4 - h / 2 + 0.3 * rand(i, 6), z), q, new Vector3(1, h, 1));
      thorns.setMatrixAt(i, m);
    }
    end.add(thorns);
    // the record that was being written when the file ended
    shards = new InstancedMesh(new TetrahedronGeometry(0.13), neon('#ff1238', 1), SHARDS);
    shards.frustumCulled = false;
    for (let i = 0; i < SHARDS; i++) {
      spikes.push({
        at: new Vector3(0.35 + SIZE.x * rand(i, 1), LIFT + SIZE.y * (rand(i, 2) - 0.5), SIZE.z * (rand(i, 3) - 0.5)),
        q: new Quaternion().setFromAxisAngle(new Vector3(rand(i, 4) - 0.5, rand(i, 5) - 0.5, rand(i, 6) - 0.5).normalize(), rand(i, 7) * 6),
        s: new Vector3().setScalar(0.35 + 1.3 * rand(i, 8) ** 2),
      });
    }
    end.add(shards);
  }
  const pulse = ripple(cutTone, 9);
  end.add(pulse.mesh);

  const head = hand.label('', { size: 'tag', tone: K.cyan });
  head.at.set(0, H + 0.42, 0);
  const marks: Label[] = Array.from({ length: 2 }, () => hand.label(''));
  const stop = hand.label(
    tp.cut === null ? 'END OF FILE' : rec.integrity.structure === 'truncated' ? 'FILE CUT HERE' : 'UNREADABLE',
    { size: 'big', tone: cutTone, sub: tp.cut === null ? (rec.integrity.index_matches_chunks === false ? 'index is wrong' : `index: ${rec.integrity.index}`) : `byte ${int(tp.cut)} · nothing after this can be read` },
  );

  const m = new Matrix4();
  const spin = new Quaternion();
  const none = new Quaternion();
  const at = new Vector3();
  const full = new Vector3(1, 1, 1);
  const Y = new Vector3(0, 1, 0);

  return {
    root,
    update(f, rig) {
      const pos = f.p * n;
      const now = Math.floor(pos);
      for (let i = 0; i < n; i++) {
        const passed = pos >= i + 1;
        done.setX(i, passed ? 1 : 0);
        const bob = 0.035 * Math.sin(f.t * 1.7 + i);
        // a verified block hops as it leaves the laser
        const hop = passed ? 0.2 * Math.max(0, 1 - (pos - i - 1) * 1.6) : 0;
        m.compose(at.set((i + 0.5 - pos) * PITCH, LIFT + 0.1 + bob + hop, 0), none, full);
        chunks.setMatrixAt(i, m);
      }
      done.needsUpdate = true;
      chunks.instanceMatrix.needsUpdate = true;
      belt.position.x = -((pos * PITCH) % (PITCH / 2));

      const endX = (n - pos) * PITCH;
      end.position.x = endX;
      end.visible = endX < 17;
      wall.uniforms.uTime!.value = f.t;
      const hit = smooth((f.p - 0.985) / 0.015);
      if (shards) {
        for (let i = 0; i < SHARDS; i++) {
          const s = spikes[i]!;
          const out = 0.1 + hit * (0.7 + 3.4 * rand(i, 9));
          at.copy(s.at);
          at.x += out * (0.35 + 0.9 * rand(i, 10));
          at.y = Math.max(0.1, at.y + (s.at.y - LIFT) * out * 1.1 + 0.07 * Math.sin(f.t * 1.3 + i));
          at.z += s.at.z * out * 1.15;
          spin.setFromAxisAngle(Y, f.t * 0.5 * (rand(i, 11) - 0.5) + out).multiply(s.q);
          shards.setMatrixAt(i, m.compose(at, spin, s.s));
        }
        shards.instanceMatrix.needsUpdate = true;
      }
      const beat = (f.t * 0.7) % 1;
      pulse.set(1 + beat * 7, (1 - beat) * (0.15 + 0.85 * hit));

      const blocked = tp.cut !== null && hit > 0.5;
      frame.color.copy(glow(blocked ? K.red : K.cyan, 2.6));
      (sheet.uniforms.uColor!.value as Color).copy(glow(blocked ? K.red : K.cyan));
      sheet.uniforms.uTime!.value = f.t;
      sheet.uniforms.uFlash!.value = now > 0 && f.p < 1 ? 0.35 * Math.max(0, 1 - (pos - now) * 3) : 0;

      head.show(!blocked);
      head.set(`byte ${int(f.p * tp.length)}`);
      head.tone(blocked ? K.red : K.cyan);
      marks.forEach((l, k) => {
        const i = now - 1 - k;
        l.show(i >= 0 && i < n);
        if (i < 0 || i >= n) return;
        const a = i * tp.perCell + 1;
        const b = Math.min(rec.integrity.chunks, (i + 1) * tp.perCell);
        l.set(MARK[tp.cells[i]!], k ? '' : tp.unchunked ? 'records' : a === b ? `chunk ${a}` : `chunks ${a}–${b}`);
        l.tone(TONES[tp.cells[i]!]);
        l.at.set((i + 0.5 - pos) * PITCH, 2.35, 0);
      });
      stop.show(endX < 6.2);
      stop.at.set(endX + 1.9, 4.05, 0);

      rig.place(4.2, -5, -2.3, 1.25);
      rig.setAccent(blocked ? K.red : K.cyan);
      rig.drive(0, f.t * 5, f.t);
    },
    shoot(f, o) {
      const near = clamp(1 - ((1 - f.p) * n * PITCH) / 7);
      const k = smooth(near);
      const sway = 0.35 * Math.sin(f.t * 0.23);
      o.pos.set(4.4 + 1.3 * k + sway, 3.3 + 0.3 * k, 9.8 + 0.5 * k);
      o.target.set(0.1 + 0.6 * k, 1.45 + 0.35 * k, 0);
    },
  };
}
