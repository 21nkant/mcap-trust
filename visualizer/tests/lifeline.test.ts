import assert from 'node:assert/strict';
import test from 'node:test';
import { drawsHalfFloat, Lifeline } from '../src/stage/lifeline.ts';

function life() {
  const log: string[] = [];
  return { log, life: new Lifeline((why) => log.push(`failed: ${(why as Error).message}`)) };
}
const boom = (m: string) => () => {
  throw new Error(m);
};

test('a failure halfway through setup frees what was made, newest first, and reports once', () => {
  const { log, life: l } = life();
  const made = l.attempt(() => {
    l.own(() => log.push('free renderer'));
    l.own(() => log.push('free light'));
    boom('no composer')();
    l.own(() => log.push('free composer'));
    return 'engine';
  });
  assert.equal(made, null);
  assert.deepEqual(log, ['free light', 'free renderer', 'failed: no composer']);
});

test('a failing scene or frame takes the same way out, and nothing runs after it', () => {
  const { log, life: l } = life();
  assert.equal(l.attempt(() => (l.own(() => log.push('freed')), 7)), 7);
  l.attempt(boom('frame'));
  l.attempt(boom('frame again'));
  l.attempt(() => log.push('drawn'));
  l.close();
  assert.deepEqual(log, ['freed', 'failed: frame']);
});

test('one broken cleanup step does not keep the others alive', () => {
  const { log, life: l } = life();
  l.own(() => log.push('canvas'));
  l.own(boom('lost context'));
  l.own(() => log.push('loop'));
  l.close();
  l.close();
  assert.deepEqual(log, ['loop', 'canvas'], 'an ordinary unmount is not a failure');
});

test('half-float drawing needs an extension and a complete framebuffer', () => {
  const gl = (ext: string[], status: number) => {
    let live = 0;
    const fake = {
      FRAMEBUFFER_COMPLETE: 1, getExtension: (n: string) => (ext.includes(n) ? {} : null), checkFramebufferStatus: () => status,
      createTexture: () => ++live, createFramebuffer: () => ++live, deleteTexture: () => --live, deleteFramebuffer: () => --live,
      bindTexture() {}, bindFramebuffer() {}, texStorage2D() {}, framebufferTexture2D() {},
    };
    const ok = drawsHalfFloat(fake as unknown as WebGL2RenderingContext);
    assert.equal(live, 0);
    return ok;
  };
  assert.equal(gl(['EXT_color_buffer_float'], 1), true);
  assert.equal(gl(['EXT_color_buffer_half_float'], 1), true);
  assert.equal(gl([], 1), false);
  assert.equal(gl(['EXT_color_buffer_float'], 0), false);
});
