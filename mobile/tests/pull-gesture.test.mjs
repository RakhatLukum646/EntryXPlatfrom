import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { PullGesture } from '../src/pull-gesture.js';
import { prepareFrontend } from '../scripts/prepare-frontend.mjs';

test('only a long downward pull at the top triggers refresh, once', () => {
  const g = new PullGesture(); g.begin(50, 100, true);
  assert.equal(g.move(52, 240).ready, true);
  assert.equal(g.end(), true); assert.equal(g.end(), false);
});
test('normal scrolling, horizontal swipes, chat, and short pulls do not refresh', () => {
  const g = new PullGesture();
  for (const [top, enabled, x, y] of [[false, true, 52, 260], [true, false, 52, 260], [true, true, 220, 130], [true, true, 50, 40], [true, true, 50, 160]]) {
    g.begin(50, 100, top, enabled); g.move(x, y); assert.equal(g.end(), false);
  }
});
test('reversing or cancelling a gesture never refreshes', () => {
  const g = new PullGesture(); g.begin(50, 100, true); g.move(50, 260); g.move(50, 110); assert.equal(g.end(), false);
  g.begin(50, 100, true); g.move(50, 260); g.cancel(); assert.equal(g.end(), false);
});
test('refresh adapter preserves polling and exposes network failures for manual refresh', async () => {
  const source = await readFile(new URL('../vendor/chat.html', import.meta.url), 'utf8');
  const html = prepareFrontend(source);
  for (const [name, next] of [['loadMe', 'async function loadInbox'], ['loadInbox', 'const convKey']]) {
    const fn = html.slice(html.indexOf(`async function ${name}(`), html.indexOf(`\n${next}`, html.indexOf(`async function ${name}(`)));
    const ctx = vm.createContext({ fetch: async () => ({ ok: false, status: 503 }), S: { agent: 'manager' }, AbortController, setTimeout, clearTimeout });
    vm.runInContext(fn, ctx);
    await assert.rejects(ctx[name](true), /Refresh HTTP 503/);
    await ctx[name]();
  }
  assert.match(html, /window.entryxMobileCanRefresh/);
  assert.match(html, /S.scr === 'today' \|\| S.scr === 'notif'/);
});

test('manual refresh aborts a stalled connection instead of spinning forever', async () => {
  const html = prepareFrontend(await readFile(new URL('../vendor/chat.html', import.meta.url), 'utf8'));
  const fn = html.slice(html.indexOf('async function loadMe('), html.indexOf('\nasync function loadInbox'));
  const ctx = vm.createContext({
    S: { agent: 'manager' }, AbortController,
    setTimeout: callback => { queueMicrotask(callback); return 1; }, clearTimeout() {},
    fetch: (_url, { signal }) => new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => reject(new Error('connection aborted')), { once: true });
    })
  });
  vm.runInContext(fn, ctx);
  await assert.rejects(ctx.loadMe(true), /connection aborted/);
});
