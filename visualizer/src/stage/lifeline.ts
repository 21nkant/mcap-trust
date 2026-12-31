/**
 * Everything the 3D picture owns, and the one way it can end. Each resource is registered as soon as
 * it exists, so a failure at any point (setup, building a scene, drawing a frame) frees exactly what
 * was made so far and reports once. After that every call is a no-op.
 */
export class Lifeline {
  private undo: (() => void)[] = [];
  private over = false;
  private onFail: (why: unknown) => void;

  constructor(onFail: (why: unknown) => void) {
    this.onFail = onFail;
  }

  own(free: () => void) {
    this.undo.push(free);
  }

  attempt<T>(work: () => T): T | null {
    if (this.over) return null;
    try {
      return work();
    } catch (why) {
      this.close();
      this.onFail(why);
      return null;
    }
  }

  /** Frees in reverse order. One step failing must not keep the rest alive. */
  close() {
    this.over = true;
    for (let free = this.undo.pop(); free; free = this.undo.pop()) {
      try {
        free();
      } catch {
        // already broken; carry on with the others
      }
    }
  }
}

/** Whether this context can draw into the half-float targets that bloom and the room light need. */
export function drawsHalfFloat(gl: WebGL2RenderingContext): boolean {
  if (!gl.getExtension('EXT_color_buffer_float') && !gl.getExtension('EXT_color_buffer_half_float')) return false;
  const tex = gl.createTexture();
  const fb = gl.createFramebuffer();
  gl.bindTexture(gl.TEXTURE_2D, tex);
  gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA16F, 1, 1);
  gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
  gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
  const ok = gl.checkFramebufferStatus(gl.FRAMEBUFFER) === gl.FRAMEBUFFER_COMPLETE;
  gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  gl.bindTexture(gl.TEXTURE_2D, null);
  gl.deleteFramebuffer(fb);
  gl.deleteTexture(tex);
  return ok;
}
