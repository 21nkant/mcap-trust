import {
  ACESFilmicToneMapping, BackSide, BoxGeometry, BufferAttribute, BufferGeometry, Color, DirectionalLight, FogExp2, HalfFloatType, Mesh, MeshBasicMaterial, PerspectiveCamera, PlaneGeometry, PMREMGenerator, Points,
  Scene as World, ShaderMaterial, SphereGeometry, Vector2, Vector3, WebGLRenderer, WebGLRenderTarget,
} from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { Reflector } from 'three/examples/jsm/objects/Reflector.js';
import { EffectComposer } from 'three/examples/jsm/postprocessing/EffectComposer.js';
import { OutputPass } from 'three/examples/jsm/postprocessing/OutputPass.js';
import { RenderPass } from 'three/examples/jsm/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/examples/jsm/postprocessing/UnrealBloomPass.js';
import { frameVersion, invalidate, onFrame, reducedMotion, transport } from '../lib/clock.ts';
import { inside } from '../lib/fit.ts';
import { lanes } from '../lib/model.ts';
import { lidarLanes, signalAt, swing, type Signal } from '../lib/story.ts';
import { disposeTree, glow, K, rand, type Label, type LabelOptions, type SetFrame, type Shot, type Stagehand, type StageSet } from './kit.ts';
import { drawsHalfFloat, type Lifeline } from './lifeline.ts';
import { Lidar, Rig } from './robot.ts';
import { buildSet, CLOUD, TRAVEL, type Scene } from './sets.ts';

/** Vertical view angle the sets are composed for, and the narrowest shape they fit in. */
const FOV = 36;
const MIN_ASPECT = 1.45;

/** Drawing cost, dropped one step at a time when frames take too long. */
const TIERS = [
  { ratio: 1.5, mirror: true },
  { ratio: 1, mirror: true },
  { ratio: 0.8, mirror: false },
] as const;

interface Pin extends Label {
  el: HTMLDivElement;
  on: boolean;
  w: number;
  h: number;
}

/**
 * The one WebGL context of the page. It lives as long as the page does: a view change swaps the set
 * inside it and flies the camera over, so contexts can neither pile up nor flash.
 */
export class Engine {
  private renderer: WebGLRenderer;
  private world = new World();
  private camera = new PerspectiveCamera(FOV, 1, 0.1, 260);
  private composer: EffectComposer;
  private bloom: UnrealBloomPass;
  private controls: OrbitControls;
  private floor: Reflector;
  private mirror: Reflector['onBeforeRender'];
  private sky: ShaderMaterial;
  private env: WebGLRenderTarget;
  private stars: Points | null = null;
  private rig = new Rig();
  private lidar = new Lidar();
  private set: StageSet | null = null;
  private scene: Scene | null = null;
  private signals: (p: number) => [Signal, Signal] = () => ['none', 'none'];
  private pins: Pin[] = [];
  private shot: Shot = { pos: new Vector3(0, 6, 16), target: new Vector3(0, 1, 0) };
  private aim = new Vector3(0, 1, 0);
  private fresh = true;
  private manual = false;
  private age = 0;
  private seen = -1;
  private dirty = true;
  private tier = 0;
  private slow = 0;
  private width = 1;
  private height = 1;
  private hole = { x: 0, y: 0, w: 1, h: 1 };
  private life: Lifeline;
  private host: HTMLElement;
  private layer: HTMLElement;
  private gap: HTMLElement;
  private onManual: (on: boolean) => void;
  private pinned: boolean;

  /**
   * `gap` is the part of the page left clear of panels; the picture is centred on it.
   * Build it inside `life.attempt`. Closing `life` disposes of it, however far it got.
   */
  constructor(life: Lifeline, host: HTMLElement, layer: HTMLElement, gap: HTMLElement, onManual: (on: boolean) => void, pinned = false) {
    this.life = life;
    this.host = host;
    this.layer = layer;
    this.gap = gap;
    this.onManual = onManual;
    this.pinned = pinned;
    const r = (this.renderer = new WebGLRenderer({ antialias: false, powerPreference: 'high-performance' }));
    life.own(() => r.domElement.remove());
    life.own(() => r.forceContextLoss());
    life.own(() => r.dispose());
    if (!drawsHalfFloat(r.getContext() as WebGL2RenderingContext)) throw new Error('no half-float render targets');
    // three.js only logs a shader that does not compile, and leaves its objects out of the picture.
    r.debug.onShaderError = (gl, program) => {
      throw new Error(`shader failed: ${gl.getProgramInfoLog(program)}`);
    };
    r.toneMapping = ACESFilmicToneMapping;
    r.toneMappingExposure = 1.05;
    r.domElement.className = 'absolute inset-0';
    host.append(r.domElement);

    this.world.background = new Color(K.void);
    this.world.fog = new FogExp2(new Color(K.void), 0.032);
    life.own(() => disposeTree(this.world));
    const env = (this.env = this.lightRoom());
    life.own(() => env.dispose());
    this.world.environment = this.env.texture;
    this.world.environmentIntensity = 1.1;
    const lamp = (hex: string, k: number, x: number, y: number, z: number) => {
      const l = new DirectionalLight(hex, k);
      l.position.set(x, y, z);
      this.world.add(l);
    };
    lamp('#dff6ff', 1.6, 4, 8, 7);
    lamp(K.cyan, 3.2, -7, 4, -6);
    lamp('#6d5cff', 2.6, 7, 3, -7);

    this.sky = this.buildSky();
    const floor = (this.floor = this.buildFloor());
    life.own(() => floor.dispose());
    // Mirrored stars would show as specks on the floor.
    const reflect = this.floor.onBeforeRender;
    this.mirror = (...args) => {
      this.stars!.visible = false;
      reflect.apply(this.floor, args);
      this.stars!.visible = true;
    };
    this.world.add(this.rig.root, this.lidar.root);

    const target = new WebGLRenderTarget(1, 1, { type: HalfFloatType, samples: 4 });
    life.own(() => target.dispose());
    const composer = (this.composer = new EffectComposer(r, target));
    life.own(() => composer.dispose());
    life.own(() => composer.passes.forEach((p) => p.dispose()));
    this.bloom = new UnrealBloomPass(new Vector2(1, 1), 0.42, 0.5, 0.55);
    this.composer.addPass(new RenderPass(this.world, this.camera));
    this.composer.addPass(this.bloom);
    this.composer.addPass(new OutputPass());

    const c = (this.controls = new OrbitControls(this.camera, r.domElement));
    life.own(() => c.dispose());
    c.enableDamping = !reducedMotion();
    c.minDistance = 3;
    c.maxDistance = 26;
    c.maxPolarAngle = Math.PI * 0.49;
    r.domElement.style.touchAction = 'pan-y'; // sideways drags turn the camera, the page still scrolls
    c.addEventListener('start', () => {
      if (this.manual) return;
      c.target.copy(this.aim);
      this.manual = true;
      this.onManual(true);
    });
    c.addEventListener('change', () => (this.dirty = true));

    const watch = new ResizeObserver(() => void life.attempt(() => this.measure()));
    life.own(() => watch.disconnect());
    watch.observe(host);
    watch.observe(gap);
    r.domElement.addEventListener('webglcontextrestored', invalidate);
    this.measure();
    life.own(() => this.clear());
    life.own(onFrame((t, dt) => void life.attempt(() => this.frame(t, dt))));
  }

  private lightRoom() {
    const room = new World();
    const strip = (hex: string, k: number, w: number, h: number, x: number, y: number, z: number) => {
      const m = new Mesh(new BoxGeometry(w, h, 0.1), new MeshBasicMaterial({ color: glow(hex, k) }));
      m.position.set(x, y, z);
      m.lookAt(0, 0, 0);
      room.add(m);
    };
    strip('#dff6ff', 7, 9, 1.2, 0, 8, 2);
    strip(K.cyan, 9, 1, 7, -8, 2, -3);
    strip('#7c6cff', 8, 1, 7, 8, 2, -3);
    strip('#9fd8ff', 3, 7, 0.5, 0, 1.5, 9);
    room.background = new Color('#04070f');
    const gen = new PMREMGenerator(this.renderer);
    try {
      return gen.fromScene(room, 0.03);
    } finally {
      gen.dispose();
      disposeTree(room);
    }
  }

  private buildSky() {
    const m = new ShaderMaterial({
      side: BackSide, depthWrite: false, fog: false, uniforms: { uTime: { value: 0 } },
      vertexShader: 'varying vec3 vP; void main(){ vP=normalize(position); gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.); }',
      fragmentShader: `varying vec3 vP; uniform float uTime;
        float h(vec2 p){ return fract(sin(dot(p,vec2(127.1,311.7)))*43758.5453); }
        float n(vec2 p){ vec2 i=floor(p),f=fract(p); f=f*f*(3.-2.*f); return mix(mix(h(i),h(i+vec2(1,0)),f.x),mix(h(i+vec2(0,1)),h(i+vec2(1,1)),f.x),f.y); }
        void main(){ float y=vP.y; float a=atan(vP.z,vP.x); float band=exp(-abs(y)*7.5);
          vec3 c=vec3(.0012,.0025,.006)+vec3(.006,.035,.075)*band+vec3(.02,.13,.19)*exp(-abs(y)*42.);
          float cloud=n(vec2(a*2.2+uTime*.006,y*5.))*n(vec2(a*5.,y*9.+3.)); c+=vec3(.035,.02,.10)*cloud*smoothstep(0.,.25,y)*smoothstep(.95,.2,y);
          gl_FragColor=vec4(c,1.); }`,
    });
    const dome = new Mesh(new SphereGeometry(130, 40, 24), m);
    dome.renderOrder = -10;
    this.world.add(dome);
    const pos = new Float32Array(1100 * 3);
    const col = new Float32Array(1100 * 3);
    for (let i = 0; i < 1100; i++) {
      const y = rand(i, 1) ** 1.4;
      const a = rand(i, 2) * Math.PI * 2;
      const q = Math.sqrt(1 - y * y);
      pos.set([Math.cos(a) * q * 120, y * 120 + 1, Math.sin(a) * q * 120], i * 3);
      glow(rand(i, 3) > 0.8 ? K.violet : K.ice, 0.25 + 1.3 * rand(i, 4) ** 5).toArray(col, i * 3);
    }
    const g = new BufferGeometry();
    g.setAttribute('position', new BufferAttribute(pos, 3));
    g.setAttribute('aColor', new BufferAttribute(col, 3));
    const stars = new ShaderMaterial({
      transparent: true, depthWrite: false,
      vertexShader: 'attribute vec3 aColor; varying vec3 vC; void main(){ vC=aColor; gl_PointSize=1.8; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.); }',
      fragmentShader: 'varying vec3 vC; void main(){ gl_FragColor=vec4(vC,1.); }',
    });
    this.stars = new Points(g, stars);
    this.world.add(this.stars);
    return m;
  }

  private buildFloor() {
    const f = new Reflector(new PlaneGeometry(240, 240), {
      textureWidth: 512, textureHeight: 512, multisample: 0,
      shader: {
        name: 'Floor',
        uniforms: { color: { value: null }, tDiffuse: { value: null }, textureMatrix: { value: null }, uTravel: { value: 0 }, uTime: { value: 0 }, uMirror: { value: 1 }, uLine: { value: glow(K.cyan) } },
        vertexShader: 'uniform mat4 textureMatrix; varying vec4 vR; varying vec3 vW; void main(){ vR=textureMatrix*vec4(position,1.); vW=(modelMatrix*vec4(position,1.)).xyz; gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.); }',
        fragmentShader: `uniform sampler2D tDiffuse; uniform vec3 uLine; uniform float uTravel,uTime,uMirror; varying vec4 vR; varying vec3 vW;
          float grid(vec2 p,float s,float w){ vec2 q=p/s; vec2 d=fwidth(q)+1e-5; vec2 a=abs(fract(q-.5)-.5)/d; float l=1.-min(min(a.x,a.y)/w,1.); return l*clamp(1.4-max(d.x,d.y)*2.2,0.,1.); }
          void main(){ float r=length(vW.xz); vec2 p=vW.xz+vec2(uTravel,0.); float fade=exp(-r*.062);
            vec2 uv=vR.xy/vR.w; vec3 m=vec3(0.);
            if(uMirror>.5 && vR.w>0.){ float b=.0016+.0004*r; m=(texture2D(tDiffuse,uv).rgb*2.+texture2D(tDiffuse,uv+vec2(b,0.)).rgb+texture2D(tDiffuse,uv-vec2(b,0.)).rgb+texture2D(tDiffuse,uv+vec2(0.,b*1.8)).rgb+texture2D(tDiffuse,uv-vec2(0.,b*1.8)).rgb)/6.; }
            float pulse=exp(-abs(r-mod(uTime*5.,46.))*.9)*.9;
            float g=grid(p,1.,1.1)*.11+grid(p,5.,1.5)*.42;
            vec3 c=vec3(.0012,.0028,.0062)+min(m,vec3(2.5))*.30*exp(-r*.05)+uLine*g*fade*(1.+pulse*1.6);
            c=mix(c,vec3(.004,.022,.040),smoothstep(35.,110.,r));
            gl_FragColor=vec4(c,1.); }`,
      },
    });
    f.rotation.x = -Math.PI / 2;
    this.world.add(f);
    return f;
  }

  private floorUniform(k: string) {
    return (this.floor.material as ShaderMaterial).uniforms[k]!;
  }

  // -- labels

  private label = (text: string, o: LabelOptions & { sub?: string } = {}): Label => {
    const el = document.createElement('div');
    el.className = `pin pin-${o.size ?? 'tag'}`;
    const main = document.createElement('b');
    const sub = document.createElement('span');
    el.append(main, sub);
    this.layer.append(el);
    let [shown, under, tone] = ['', '', ''];
    const pin: Pin = {
      el, on: true, w: 0, h: 0, at: new Vector3(),
      set(text, more = '') {
        if (text !== shown) {
          main.textContent = shown = text;
          pin.w = 0;
        }
        if (more !== under) {
          sub.textContent = under = more;
          pin.w = 0;
        }
      },
      show: (on) => void (pin.on = on),
      tone(hex) {
        if (hex !== tone) el.style.setProperty('--tone', (tone = hex));
      },
    };
    pin.set(text, o.sub);
    pin.tone(o.tone ?? K.ink);
    this.pins.push(pin);
    return pin;
  };

  private v = new Vector3();
  private placePins() {
    const { x, y, w, h } = this.hole;
    const taken: [number, number, number, number][] = [];
    for (const pin of this.pins) {
      this.v.copy(pin.at).project(this.camera);
      const px = ((this.v.x + 1) / 2) * this.width;
      const py = ((1 - this.v.y) / 2) * this.height;
      const on = pin.on && this.v.z < 1 && px > x - 20 && px < x + w + 20 && py > y - 10 && py < y + h + 10;
      pin.el.style.visibility = on ? 'visible' : 'hidden';
      if (!on) continue;
      if (!pin.w) [pin.w, pin.h] = [pin.el.offsetWidth, pin.el.offsetHeight];
      const half = Math.min(pin.w, w) / 2;
      const cx = inside(px, half, x, x + w);
      // Earlier labels keep their place; a later one that would cover them moves up.
      // None may leave the gap: the caption and the panels are right below it.
      let cy = inside(py, pin.h / 2, y, y + h);
      for (let tries = 0; tries < 6; tries++) {
        const hit = taken.find((b) => Math.abs(b[0] - cx) < b[2] + half + 4 && Math.abs(b[1] - cy) < b[3] + pin.h / 2 + 3);
        if (!hit) break;
        cy = hit[1] - hit[3] - pin.h / 2 - 4;
      }
      taken.push([cx, cy, half, pin.h / 2]);
      pin.el.style.transform = `translate(${Math.round(cx)}px, ${Math.round(cy)}px) translate(-50%, -50%)`;
    }
  }

  // -- size and camera

  private measure() {
    const box = this.host.getBoundingClientRect();
    if (!box.width || !box.height) return;
    const g = this.gap.getBoundingClientRect();
    this.width = box.width;
    this.height = box.height;
    this.hole = { x: g.left - box.left, y: g.top - box.top, w: Math.max(80, g.width), h: Math.max(80, g.height) };
    const tier = TIERS[this.tier]!;
    this.renderer.setPixelRatio(Math.min(tier.ratio, devicePixelRatio || 1));
    this.renderer.setSize(box.width, box.height);
    this.composer.setPixelRatio(this.renderer.getPixelRatio());
    this.composer.setSize(box.width, box.height);
    this.floorUniform('uMirror').value = tier.mirror ? 1 : 0;
    this.floor.onBeforeRender = tier.mirror ? this.mirror : () => {};
    const { x, y, w, h } = this.hole;
    // Keep the composed view inside the gap, whatever the panels leave of the page.
    const tall = Math.tan((FOV * Math.PI) / 360) * Math.max(1, (MIN_ASPECT * h) / w);
    this.camera.fov = (Math.atan((tall * box.height) / h) * 360) / Math.PI;
    this.camera.aspect = box.width / box.height;
    this.camera.setViewOffset(box.width, box.height, box.width / 2 - (x + w / 2), box.height / 2 - (y + h / 2), box.width, box.height);
    this.lidar.setPixels(this.pixels());
    this.dirty = true;
  }

  /** Drawing-buffer pixels covered by one unit at distance one. Point sizes scale with it. */
  private pixels = () => (this.height * this.renderer.getPixelRatio()) / (2 * Math.tan((this.camera.fov * Math.PI) / 360));

  /** Give the camera back to the scene after the reader moved it. */
  follow() {
    if (!this.manual) return;
    this.manual = false;
    this.onManual(false);
    this.dirty = true;
  }

  show(scene: Scene, cinema: boolean) {
    this.life.attempt(() => this.stage(scene, cinema));
  }

  private stage(scene: Scene, cinema: boolean) {
    const moved = !this.scene || this.scene.view !== scene.view || this.scene.report !== scene.report;
    this.clear();
    this.scene = scene;
    const hand: Stagehand = { label: this.label, cinema };
    this.set = buildSet(scene, hand, this.pixels);
    this.world.add(this.set.root);
    const lidar = lidarLanes(lanes(scene.report, scene.side).lanes);
    this.signals = (p) => [signalAt(lidar.scan, p), signalAt(lidar.cloud, p)];
    this.rig.root.visible = true;
    this.controls.enabled = !cinema;
    if (moved) {
      this.age = 0;
      this.follow();
    }
    this.dirty = true;
    this.measure();
  }

  replay() {
    this.life.attempt(() => this.set?.replay?.());
    this.dirty = true;
  }

  private clear() {
    if (this.set) disposeTree(this.set.root);
    for (const p of this.pins) p.el.remove();
    this.pins = [];
    this.set = null;
  }

  // -- frames

  private frame(t: number, dt: number) {
    const { set, scene } = this;
    if (!set || !scene) return;
    const still = reducedMotion();
    const flying = !this.manual && !this.fresh && (this.camera.position.distanceToSquared(this.shot.pos) > 1e-5 || this.aim.distanceToSquared(this.shot.target) > 1e-5);
    if (this.manual) this.controls.update();
    if (!this.dirty && !flying && !set.busy?.() && this.seen === frameVersion()) return;
    this.seen = frameVersion();
    this.dirty = false;
    const moving = (transport.isPlaying() || transport.driven) && !still;
    if (moving) this.age += dt;
    const f: SetFrame = { t, dt, p: transport.p, age: still ? 99 : this.age, moving, still };

    set.update(f, this.rig);
    const travel = f.p * TRAVEL[scene.view];
    const level = CLOUD[scene.view];
    const [scan, cloud] = level ? this.signals(f.p) : (['none', 'none'] as const);
    this.lidar.root.visible = level > 0;
    this.lidar.update(scan, cloud, travel, t * 5, t, level);
    this.floorUniform('uTravel').value = travel;
    this.floorUniform('uTime').value = t;
    this.sky.uniforms.uTime!.value = t;

    set.shoot(f, this.shot);
    if (!this.manual) {
      // Glide to the shot. The first frame, and every frame under reduced motion, cuts straight to it.
      const k = this.fresh || still ? 1 : 1 - Math.exp(-dt * 3.4);
      const at = swing(this.camera.position, this.shot.pos, k);
      this.camera.position.set(at.x, at.y, at.z);
      this.aim.lerp(this.shot.target, k);
      this.camera.lookAt(this.aim);
      this.fresh = false;
    }
    this.camera.updateMatrixWorld();
    this.placePins();
    this.composer.render(dt);
    this.pace(dt, moving);
  }

  /** Steps the drawing cost down if frames stay slow. `pinned` keeps full quality, for captures. */
  private pace(dt: number, moving: boolean) {
    if (this.pinned || !moving || this.tier >= TIERS.length - 1) return;
    this.slow = this.slow * 0.96 + (dt > 0.03 ? 0.04 : 0);
    if (this.slow < 0.7) return;
    this.slow = 0;
    this.tier++;
    this.measure();
  }
}
