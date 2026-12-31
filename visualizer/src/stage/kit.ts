import {
  AdditiveBlending, BufferAttribute, BufferGeometry, Color, DoubleSide, EdgesGeometry, Group, LineBasicMaterial, LineSegments, Mesh, MeshBasicMaterial, PlaneGeometry,
  ShaderMaterial, TorusGeometry, Vector3, type InstancedMesh, type Material, type Object3D, type Texture,
} from 'three';
import type { Rig } from './robot.ts';

/** Stage colours. Green, amber and red always carry a status, as in the panels. */
export const K = { cyan: '#22d3ee', ice: '#a5f3fc', blue: '#3b82f6', violet: '#a78bfa', green: '#10b981', amber: '#f59e0b', red: '#ff2f55', mute: '#5b7299', ink: '#eaf1fc', void: '#03060d' } as const;
export const TONE = { pass: K.green, warn: K.amber, fail: K.red, not_evaluable: K.mute } as const;

/** Emission above 1 is what the bloom pass picks up. */
export const glow = (hex: string, k = 1) => new Color(hex).multiplyScalar(k);

export const neon = (hex: string, k = 2.2, opacity = 1) =>
  new MeshBasicMaterial({ color: glow(hex, k), transparent: opacity < 1, opacity, depthWrite: opacity >= 1 });

export const wire = (hex: string, k = 1, opacity = 1) =>
  new LineBasicMaterial({ color: glow(hex, k), transparent: true, opacity, blending: AdditiveBlending, depthWrite: false });

export const edges = (g: BufferGeometry, m: Material, angle = 24) => new LineSegments(new EdgesGeometry(g, angle), m);

export function lines(points: number[], m: Material) {
  const g = new BufferGeometry();
  g.setAttribute('position', new BufferAttribute(new Float32Array(points), 3));
  return new LineSegments(g, m);
}

export function ring(radius: number, tube: number, m: Material, segments = 96) {
  const r = new Mesh(new TorusGeometry(radius, tube, 8, segments), m);
  r.rotation.x = Math.PI / 2;
  return r;
}

/** Additive surface with a bright rim and fine scanlines. */
export function holo(hex: string, power = 1, body = 0.05) {
  return new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending, side: DoubleSide,
    uniforms: { uColor: { value: glow(hex) }, uPower: { value: power }, uBody: { value: body }, uTime: { value: 0 } },
    vertexShader: `varying vec3 vN; varying vec3 vV; varying vec3 vW;
      void main(){ vec4 w = modelMatrix*vec4(position,1.); vW=w.xyz; vec4 mv = viewMatrix*w; vN = normalize(normalMatrix*normal); vV = normalize(-mv.xyz); gl_Position = projectionMatrix*mv; }`,
    fragmentShader: `uniform vec3 uColor; uniform float uPower,uBody,uTime; varying vec3 vN; varying vec3 vV; varying vec3 vW;
      void main(){ float rim = pow(max(0.,1.-abs(dot(normalize(vN),normalize(vV)))),2.4); float scan = .75+.25*sin(vW.y*70.-uTime*4.);
      gl_FragColor = vec4(min(uColor*(rim*1.5+uBody)*uPower*scan,vec3(${PEAK})),1.); }`,
  });
}

/**
 * Brightest value a custom shader may write. Multisampling evaluates faces seen edge-on far outside
 * their own coordinates, and one runaway pixel there would make the bloom flash the whole screen
 * white. So shaders also clamp the coordinates they receive.
 */
export const PEAK = '6.0';

/** Flat additive quad whose look is a GLSL expression `vec4 paint(vec2 uv)`. */
export function panel(paint: string, uniforms: Record<string, { value: unknown }>) {
  return new ShaderMaterial({
    transparent: true, depthWrite: false, blending: AdditiveBlending, side: DoubleSide, uniforms,
    vertexShader: 'varying vec2 vUv; void main(){ vUv=uv; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.); }',
    fragmentShader: `varying vec2 vUv; float hash(vec2 p){ return fract(sin(dot(p,vec2(41.3,289.1)))*43758.5453); } ${paint}
      void main(){ vec4 c = paint(clamp(vUv,0.,1.)); gl_FragColor = vec4(min(c.rgb*c.a,vec3(${PEAK})),1.); }`,
  });
}

/** A ring of light spreading over the floor. Its line keeps the same width at any radius. */
export function ripple(hex: string, reach: number) {
  const m = panel('uniform vec3 uColor; uniform float uR,uGain; vec4 paint(vec2 uv){ float d=length(uv-.5)*2.*' + reach.toFixed(1) + '; float l=exp(-abs(d-uR)*26.)*2.2+exp(-max(0.,uR-d)*2.6)*step(d,uR)*.16; return vec4(uColor,l*uGain); }', { uColor: { value: glow(hex) }, uR: { value: 0 }, uGain: { value: 0 } });
  const mesh = new Mesh(new PlaneGeometry(reach * 2, reach * 2).rotateX(-Math.PI / 2), m);
  mesh.position.y = 0.04;
  return {
    mesh,
    set(radius: number, gain: number) {
      mesh.visible = gain > 0.01;
      m.uniforms.uR!.value = radius;
      m.uniforms.uGain!.value = gain;
    },
  };
}

/** Soft pool of light on the floor. */
export const pool = (hex: string, k = 1) =>
  panel('uniform vec3 uColor; vec4 paint(vec2 uv){ float d=length(uv-.5)*2.; return vec4(uColor, pow(max(0.,1.-d),2.2)); }', { uColor: { value: glow(hex, k) } });

/** Frees everything a set put on the GPU. Shared resources never live inside a set. */
export function disposeTree(root: Object3D) {
  root.traverse((o) => {
    const m = o as Mesh;
    m.geometry?.dispose();
    for (const mat of [m.material ?? []].flat()) {
      for (const v of Object.values(mat)) if ((v as Texture | null)?.isTexture) (v as Texture).dispose();
      mat.dispose();
    }
    if ((o as InstancedMesh).isInstancedMesh) (o as InstancedMesh).dispose();
  });
  root.removeFromParent();
}

/** Text pinned to a point in the scene. Drawn by the page, so bloom never blurs it. */
export interface Label {
  at: Vector3;
  set(text: string, sub?: string): void;
  show(on: boolean): void;
  tone(hex: string): void;
}
export interface LabelOptions {
  tone?: string;
  size?: 'tag' | 'big' | 'bare' | 'note';
}

/** What a set may ask of the stage. */
export interface Stagehand {
  label(text: string, o?: LabelOptions & { sub?: string }): Label;
  /** Fewer labels: demo mode, or controls hidden. */
  cinema: boolean;
}

export interface SetFrame {
  /** Animation seconds; stands still while paused. */
  t: number;
  /** Real seconds since the last frame. */
  dt: number;
  /** Seconds since this set appeared, or a large number under reduced motion. */
  age: number;
  p: number;
  /** False while paused, or under reduced motion. */
  moving: boolean;
  still: boolean;
}

export interface Shot {
  pos: Vector3;
  target: Vector3;
}

export interface StageSet {
  root: Group;
  update(f: SetFrame, rig: Rig): void;
  shoot(f: SetFrame, out: Shot): void;
  /** True while a transition the reader asked for still needs frames, even when paused. */
  busy?(): boolean;
  replay?(): void;
}

export const clamp = (v: number, a = 0, b = 1) => Math.min(b, Math.max(a, v));
export const lerp = (a: number, b: number, k: number) => a + (b - a) * k;
export const smooth = (k: number) => {
  const x = clamp(k);
  return x * x * (3 - 2 * x);
};
export { rand, hash } from '../lib/noise.ts';
