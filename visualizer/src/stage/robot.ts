import {
  AdditiveBlending, BoxGeometry, BufferAttribute, BufferGeometry, CatmullRomCurve3, CylinderGeometry, DoubleSide, ExtrudeGeometry, Group, Mesh, MeshPhysicalMaterial, MeshStandardMaterial,
  PlaneGeometry, Points, RingGeometry, ShaderMaterial, Shape, SphereGeometry, TorusGeometry, TubeGeometry, Vector3, type BufferGeometry as Geometry, type Color, type Material, type MeshBasicMaterial,
} from 'three';
import type { Signal } from '../lib/story.ts';
import { disposeTree, edges, glow, holo, K, neon, panel, pool, rand, wire } from './kit.ts';

const WHEEL = 0.43;

function extrude(profile: [number, number][], width: number, bevel: number): Geometry {
  const s = new Shape();
  profile.forEach(([x, y], i) => (i ? s.lineTo(x, y) : s.moveTo(x, y)));
  s.closePath();
  const g = new ExtrudeGeometry(s, { depth: width - 2 * bevel, bevelEnabled: true, bevelSize: bevel, bevelThickness: bevel, bevelSegments: 3, steps: 1 });
  g.translate(0, 0, -(width - 2 * bevel) / 2);
  return g;
}

/** The rover: about three units long, driving towards +x, wheels on y = 0. */
export class Rig {
  readonly root = new Group();
  private wheels: Group[] = [];
  private head = new Group();
  private halo: Mesh;
  private accents: { m: MeshBasicMaterial; k: number }[] = [];
  private accent = '';
  private tail: MeshBasicMaterial;
  private holos: ShaderMaterial[] = [];

  /** With `ghost`, a see-through hologram in that colour instead of the solid robot. */
  constructor(ghost?: string) {
    const tint = ghost ?? K.cyan;
    const h = ghost ? holo(ghost, 0.24, 0.16) : null;
    if (h) this.holos.push(h);
    const shell: Material = h ?? new MeshPhysicalMaterial({ color: '#0b1526', metalness: 0.75, roughness: 0.38, clearcoat: 0.7, clearcoatRoughness: 0.34, transparent: true, opacity: 0.94 });
    const dark: Material = h ?? new MeshStandardMaterial({ color: '#060a12', metalness: 0.6, roughness: 0.5 });
    const glass: Material = h ?? new MeshPhysicalMaterial({ color: '#123047', metalness: 0.1, roughness: 0.32, transparent: true, opacity: 0.38, side: DoubleSide, depthWrite: false });
    const lineMat = wire(tint, ghost ? 1 : 0.7, ghost ? 0.5 : 0.4);
    const lit = (k: number) => {
      const m = neon(tint, k);
      this.accents.push({ m, k });
      return m;
    };
    const rail = lit(ghost ? 1.3 : 1.8);
    const soft = lit(ghost ? 0.5 : 1);
    const add = (g: Geometry, m: Material, outline = true, at?: [number, number, number]) => {
      const mesh = new Mesh(g, m);
      if (at) mesh.position.set(...at);
      this.root.add(mesh);
      if (outline) {
        const e = edges(g, lineMat);
        if (at) e.position.set(...at);
        this.root.add(e);
      }
      return mesh;
    };

    // hull, canopy and the compute core that shows through it
    add(extrude([[-1.42, 0.36], [-1.5, 0.62], [-1.22, 0.86], [-0.5, 0.97], [0.5, 0.92], [1.3, 0.64], [1.5, 0.46], [1.4, 0.32]], 1.24, 0.06), shell);
    add(extrude([[-1.0, 0.95], [-0.72, 1.24], [0.02, 1.27], [0.72, 0.9]], 0.86, 0.05), glass);
    if (!ghost) add(new BoxGeometry(0.62, 0.13, 0.46), soft, false, [-0.32, 1.03, 0]);
    add(new BoxGeometry(2.5, 0.12, 1.5), dark, false, [0, 0.36, 0]);
    // sensor deck behind the canopy
    add(new BoxGeometry(0.34, 0.1, 0.7), dark, true, [-1.12, 1.0, 0]);

    for (const z of [-1, 1]) {
      const path = new CatmullRomCurve3([new Vector3(-1.46, 0.66, 0.655 * z), new Vector3(-0.6, 0.71, 0.665 * z), new Vector3(0.5, 0.67, 0.665 * z), new Vector3(1.42, 0.5, 0.65 * z)]);
      this.root.add(new Mesh(new TubeGeometry(path, 40, 0.018, 6), rail));
      this.root.add(new Mesh(new BoxGeometry(1.15, 0.025, 0.025).translate(0, 0.31, 0.77 * z), rail));
      for (const x of [-0.95, 0.95]) {
        const w = new Group();
        const tyre = new CylinderGeometry(WHEEL, WHEEL, 0.28, 40, 1).rotateX(Math.PI / 2);
        w.add(new Mesh(tyre, dark), edges(tyre, lineMat, 30));
        for (const side of [-1, 1]) {
          const face = new Mesh(new TorusGeometry(WHEEL * 0.78, 0.02, 8, 48), rail);
          face.position.z = 0.15 * side;
          w.add(face);
        }
        for (let k = 0; k < 5; k++) {
          const spoke = new Mesh(new BoxGeometry(WHEEL * 0.72, 0.026, 0.02).translate(WHEEL * 0.38, 0, 0), soft);
          spoke.rotation.z = (k * Math.PI * 2) / 5;
          spoke.position.z = 0.15 * z;
          w.add(spoke);
        }
        w.position.set(x, WHEEL, 0.87 * z);
        this.wheels.push(w);
        this.root.add(w);
        // fender
        const arch = new Mesh(new TorusGeometry(WHEEL + 0.09, 0.035, 6, 28, Math.PI * 0.86), shell);
        arch.rotation.z = Math.PI * 0.07;
        arch.scale.z = 4.4;
        arch.position.set(x, WHEEL, 0.87 * z);
        this.root.add(arch);
      }
      // stereo cameras under the light bar
      const eye = new Mesh(new SphereGeometry(0.05, 16, 12), soft);
      eye.position.set(1.42, 0.62, 0.3 * z);
      this.root.add(eye, new Mesh(new TorusGeometry(0.08, 0.012, 6, 24).rotateY(Math.PI / 2).translate(1.44, 0.62, 0.3 * z), rail));
    }
    this.root.add(new Mesh(new BoxGeometry(0.03, 0.045, 1.0).translate(1.55, 0.46, 0), ghost ? rail : neon(K.ice, 3)));
    this.tail = neon(tint, 0.6);
    this.root.add(new Mesh(new BoxGeometry(0.03, 0.05, 0.95).translate(-1.55, 0.64, 0), this.tail));
    // antenna
    this.root.add(new Mesh(new CylinderGeometry(0.007, 0.012, 0.75, 6).translate(-1.2, 1.4, 0.28), dark), new Mesh(new SphereGeometry(0.028, 10, 8).translate(-1.2, 1.79, 0.28), rail));

    // spinning LiDAR
    const puck = new CylinderGeometry(0.19, 0.21, 0.17, 36);
    this.head.add(new Mesh(puck, dark), edges(puck, lineMat, 40));
    this.head.add(new Mesh(new TorusGeometry(0.205, 0.02, 8, 48).rotateX(Math.PI / 2), rail));
    this.head.add(new Mesh(new BoxGeometry(0.05, 0.09, 0.16).translate(0.19, 0, 0), neon(ghost ?? K.ice, 3)));
    this.head.position.set(-0.32, 1.43, 0);
    this.halo = new Mesh(new TorusGeometry(0.42, 0.01, 6, 80, Math.PI * 1.5).rotateX(Math.PI / 2), soft);
    this.halo.position.copy(this.head.position);
    this.root.add(this.head, this.halo, new Mesh(new CylinderGeometry(0.11, 0.15, 0.1, 24).translate(-0.32, 1.31, 0), dark));

    const under = pool(tint, 0.45);
    this.accents.push({ m: under as unknown as MeshBasicMaterial, k: 0 });
    const shine = new Mesh(new PlaneGeometry(5.4, 3.6).rotateX(-Math.PI / 2), under);
    shine.position.y = 0.012;
    this.root.add(shine);
    this.accent = tint;
  }

  /** Colour of rails, rims and core. */
  setAccent(hex: string) {
    if (hex === this.accent) return;
    this.accent = hex;
    for (const { m, k } of this.accents) {
      if (k) m.color.copy(glow(hex, k));
      else ((m as unknown as ShaderMaterial).uniforms.uColor!.value as Color).copy(glow(hex, 0.45));
    }
  }

  place(x = 0, z = 0, heading = 0, scale = 1) {
    this.root.position.set(x, 0, z);
    this.root.rotation.set(0, heading, 0);
    this.root.scale.setScalar(scale);
  }

  /** `travel` is distance rolled, `sweep` the LiDAR azimuth in radians. */
  drive(travel: number, sweep: number, t: number, braking = 0) {
    for (const w of this.wheels) w.rotation.z = -travel / WHEEL;
    this.head.rotation.y = -sweep;
    this.halo.rotation.y = sweep * 0.4;
    this.tail.color.copy(braking ? glow('#ff3b30', 0.8 + 3 * braking) : glow(this.accent, 0.6));
    for (const h of this.holos) h.uniforms.uTime!.value = t;
  }

  dispose() {
    disposeTree(this.root);
  }
}

/** Length of the scenery the scanner sees before it repeats. */
const LOOP = 40;

/** Scenery as LiDAR returns: scan lines across walls, pillars and crates beside the lane. */
function scenery(): Float32Array {
  const out: number[] = [];
  const put = (x: number, y: number, z: number, k: number) => out.push(x + 0.03 * (rand(k, 1) - 0.5), y, z + 0.05 * (rand(k, 2) - 0.5));
  let k = 0;
  const box = (cx: number, cz: number, w: number, d: number, h: number) => {
    for (let y = 0.12; y < h; y += 0.17) {
      const round = 2 * (w + d);
      for (let s = 0; s < round; s += 0.085) {
        if (rand(k++, 7) < 0.12) continue;
        const [x, z] = s < w ? [s, 0] : s < w + d ? [w, s - w] : s < 2 * w + d ? [2 * w + d - s, d] : [0, round - s];
        put(cx - w / 2 + x, y, cz - d / 2 + z, k);
      }
    }
  };
  for (let i = 0; i < 10; i++) {
    const x = (i / 10) * LOOP;
    box(x, -7.4 - 0.8 * rand(i, 3), 0.5, 0.5, 3.6); // pillars
    if (i % 2) box(x + 1.7, 7.2 + rand(i, 4), 0.5, 0.5, 2.6);
    box(x + 2 * rand(i, 5), -10.5 - rand(i, 6), 1.2 + 1.6 * rand(i, 8), 1.2, 0.8 + 1.5 * rand(i, 9)); // crates
  }
  for (let y = 0.12; y < 4; y += 0.3) for (let x = 0; x < LOOP; x += 0.11) if (Math.floor(x / 2.5) % 4 && rand(k++, 11) > 0.1) put(x, y, -13.2, k); // back wall
  return new Float32Array(out);
}

function floorRings(): Float32Array {
  const out: number[] = [];
  for (let i = 0; i < 15; i++) {
    const r = 2.1 * 1.145 ** i;
    const n = Math.round(110 + r * 34);
    for (let j = 0; j < n; j++) {
      const a = (j / n) * Math.PI * 2;
      const q = r + 0.05 * (rand(i, j) - 0.5);
      out.push(Math.cos(a) * q, 0.03 + 0.03 * rand(j, i), Math.sin(a) * q);
    }
  }
  return new Float32Array(out);
}

const cloudMaterial = (loop: number, size: number) =>
  new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending,
    uniforms: { uTravel: { value: 0 }, uSweep: { value: 0 }, uGain: { value: 1 }, uGlitch: { value: 0 }, uTime: { value: 0 }, uSize: { value: size }, uPx: { value: 700 }, uLow: { value: glow(K.cyan) }, uHigh: { value: glow(K.violet) }, uAlarm: { value: 0 } },
    vertexShader: `uniform float uTravel,uSweep,uGain,uGlitch,uTime,uSize,uPx,uAlarm; uniform vec3 uLow,uHigh; varying vec3 vC;
      float h(float n){ return fract(sin(n)*43758.5453); }
      void main(){ vec3 q=position; ${loop ? `q.x = mod(q.x-uTravel+${(loop / 2).toFixed(1)},${loop.toFixed(1)})-${(loop / 2).toFixed(1)};` : ''}
        float n = h(dot(position,vec3(12.98,78.23,37.71)));
        q += uGlitch*(vec3(h(n+floor(uTime*18.)),h(n*2.+floor(uTime*18.)),h(n*3.+floor(uTime*18.)))-.5);
        float age = fract((uSweep-atan(q.z,q.x))/6.2831853); float d = length(q.xz);
        float b = (.16+1.7*pow(1.-age,7.)+.5*pow(1.-age,2.))*smoothstep(19.,7.,d)*uGain;
        vC = mix(mix(uLow,uHigh,clamp(q.y/3.4,0.,1.)), vec3(1.,.06,.16)*1.5, uAlarm)*b;
        vec4 mv = modelViewMatrix*vec4(q,1.); gl_PointSize = clamp(uSize*uPx/-mv.z,1.,9.); gl_Position = projectionMatrix*mv; }`,
    fragmentShader: 'varying vec3 vC; void main(){ float d=length(gl_PointCoord-.5); if(d>.5) discard; gl_FragColor=vec4(clamp(vC*(1.-d*1.4),0.,6.),1.); }',
  });

/** Point cloud around the robot. Floor rings stand for the 2D scan, scenery for the 3D cloud. */
export class Lidar {
  readonly root = new Group();
  private rings: ShaderMaterial;
  private world: ShaderMaterial;
  private fan: ShaderMaterial;
  private blade: Mesh;

  constructor() {
    const cloud = (pts: Float32Array, m: ShaderMaterial) => {
      const g = new BufferGeometry();
      g.setAttribute('position', new BufferAttribute(pts, 3));
      const o = new Points(g, m);
      o.frustumCulled = false; // the shader moves the points
      this.root.add(o);
      return m;
    };
    this.rings = cloud(floorRings(), cloudMaterial(0, 0.03));
    this.world = cloud(scenery(), cloudMaterial(LOOP, 0.034));
    this.fan = panel('uniform vec3 uColor; vec4 paint(vec2 uv){ vec2 q=uv*2.-1.; float a=atan(q.y,q.x)/6.2831853; float r=length(q); return vec4(uColor, smoothstep(.86,1.,fract(1.+a))*(1.-r)*step(r,1.)*.55); }', { uColor: { value: glow(K.cyan) } });
    this.blade = new Mesh(new RingGeometry(0.3, 9, 64, 1), this.fan);
    // RingGeometry's uv spans the outer radius, which is what the fan shader expects.
    this.blade.rotation.x = Math.PI / 2;
    this.blade.position.y = 0.06;
    this.root.add(this.blade);
  }

  setPixels(px: number) {
    this.rings.uniforms.uPx!.value = this.world.uniforms.uPx!.value = px;
  }

  update(scan: Signal, cloud: Signal, travel: number, sweep: number, t: number, level = 1) {
    const feed = (m: ShaderMaterial, s: Signal, k: number) => {
      const u = m.uniforms;
      const lost = s === 'quiet';
      // A dropped stream leaves a red stutter where its returns used to be.
      u.uGain!.value = s === 'none' || s === 'idle' ? 0 : lost ? 0.32 * (0.35 + 0.65 * rand(Math.floor(t * 14), 3)) : k * level;
      u.uGlitch!.value = lost ? 0.35 : 0;
      u.uAlarm!.value = lost || s === 'frozen' ? 1 : 0;
      u.uTravel!.value = travel;
      u.uSweep!.value = sweep;
      u.uTime!.value = t;
    };
    feed(this.rings, scan, 0.95);
    feed(this.world, cloud, 1.15);
    this.blade.visible = scan === 'live' || scan === 'frozen';
    this.blade.rotation.z = sweep;
    (this.fan.uniforms.uColor!.value as Color).copy(glow(scan === 'frozen' ? K.red : K.cyan, 0.5 * level));
  }

  dispose() {
    disposeTree(this.root);
  }
}
