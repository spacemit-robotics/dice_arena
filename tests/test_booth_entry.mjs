// Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
// SPDX-License-Identifier: Apache-2.0
// Run the real game bootstrap, session client and dice module with a simulated browser.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { runInNewContext } from 'node:vm';

const portal = new URL('../python/spacemit_dice_arena/booth_web/', import.meta.url);
const asset = name => readFileSync(new URL(name, portal), 'utf8');

test('equipment and game shortcuts share a public homepage and respect device ownership', async () => {
  const elements = new Map([...asset('index.html').matchAll(/id="([^"]+)"/g)]
    .map(([, id]) => [id, { classList: { toggle() {} } }]));
  const el = id => elements.get(id);
  let state = { game: false, applied: true, table: true, calibrated: true };
  const requests = [];
  const context = {
    document: { getElementById: el }, window: { addEventListener() {} },
    location: new URL('http://booth.test/booth/'), URLSearchParams, clearTimeout,
    fetch: async (path, options) => {
      requests.push(path);
      if (path === '/booth/audio') {
        assert.equal(options.method, undefined);
        return { ok: true, json: async () => ({ outputs: [], selected: null }) };
      }
      return { ok: true, json: async () => state };
    },
  };
  runInNewContext(asset('app.js'), context);
  await new Promise(setImmediate);
  assert.deepEqual(requests, ['/booth/state', '/booth/audio']);
  assert.match(el('audioStatus').textContent, /未检测到音箱/);
  assert.equal(el('start').disabled, false);
  assert.equal(el('start').textContent, '开始游戏');
  for (const id of ['quick', 'prep', 'audio']) assert.equal(el(id).hidden, false);
  assert.equal(el('gate').hidden, true);
  state = { game: true, player: true };
  await context.refresh();
  assert.equal(el('prep').hidden, true);
  assert.equal(el('start').textContent, '返回游戏');
  assert.equal(el('next').disabled, true);
  el('next').onclick();
  state = { game: false, interrupted: true, inspect_first: true };
  await context.refresh();
  assert.equal(el('fault').hidden, false);
  assert.equal(el('inspectFirst').hidden, false);
  for (const id of ['quick', 'prep', 'gate']) assert.equal(el(id).hidden, true);
  assert.deepEqual(requests.filter(path => path === '/booth/state'), Array(3).fill('/booth/state'));
});

test('service shutdown requires confirmation, handles a busy booth and stops refreshing', async () => {
  const elements = new Map([...asset('index.html').matchAll(/id="([^"]+)"/g)]
    .map(([, id]) => [id, { classList: { toggle() {} } }]));
  const el = id => elements.get(id);
  const dialog = el('shutdownDialog');
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; };
  const state = { game: true };
  const calls = [];
  let busy = true;
  const context = {
    document: { getElementById: el }, window: { addEventListener() {} },
    location: new URL('http://booth.test/booth/'), URLSearchParams, clearTimeout, setTimeout,
    AbortController,
    fetch: async (path, options) => {
      calls.push(path);
      if (path === '/booth/audio') return { ok: true, json: async () => ({ outputs: [] }) };
      if (path === '/booth/state') return { ok: true, json: async () => state };
      assert.equal(path, '/booth/shutdown');
      assert.equal(options.method, 'POST');
      assert.deepEqual(JSON.parse(options.body), { confirmed: true, token: 'current' });
      return { ok: !busy, json: async () => busy ? { error: '设备正在使用' } : { stopping: true } };
    },
  };
  runInNewContext(asset('app.js'), context);
  await new Promise(setImmediate);
  assert.equal(el('shutdown').disabled, true);
  Object.assign(state, { game: false, active: true, shutdown_token: 'current' });
  await context.refresh();
  assert.equal(el('shutdown').disabled, true);
  state.active = false;
  await context.refresh();
  assert.equal(el('shutdown').hidden, false);
  el('shutdown').onclick();
  assert.equal(dialog.open, true);
  el('cancelShutdown').onclick();
  assert.equal(dialog.open, false);
  assert.ok(!calls.includes('/booth/shutdown'));
  el('shutdown').onclick();
  await el('confirmShutdown').onclick();
  assert.equal(el('error').textContent, '设备正在使用');
  assert.equal(el('workspace').inert, false);
  busy = false;
  el('shutdown').onclick();
  await Promise.all([el('confirmShutdown').onclick(), el('confirmShutdown').onclick()]);
  assert.equal(el('stopped').hidden, false);
  assert.equal(el('workspace').hidden, true);
  assert.deepEqual(calls.slice(-2), ['/booth/shutdown', '/booth/shutdown']);
});

test('audio warnings do not delay entry or replace a newer manual selection', async () => {
  const elements = new Map([...asset('index.html').matchAll(/id="([^"]+)"/g)]
    .map(([, id]) => [id, { classList: { toggle() {} }, replaceChildren() {}, add() {} }]));
  const el = id => elements.get(id);
  const working = { outputs: [{ id: 7, label: '扬声器' }], selected: 7, volume: 40 };
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  let reply = pending;
  const context = {
    document: { getElementById: el }, window: { addEventListener() {} },
    location: new URL('http://booth.test/booth/'), URLSearchParams, clearTimeout,
    Option: class {},
    fetch: async path => ({ ok: true, json: async () => path === '/booth/state'
      ? { game: false } : reply }),
  };
  runInNewContext(asset('app.js'), context);
  await new Promise(setImmediate);
  assert.equal(el('start').disabled, false);
  reply = working;
  await context.sound({ output_id: 7 });
  release({ outputs: [], selected: null });
  await new Promise(setImmediate);
  assert.equal(el('audioStatus').textContent, '');
  for (const [change, expected] of [
    [{ selected: null }, /未选择/], [{ muted: true }, /静音/], [{ volume: 0 }, /音量为零/],
  ]) {
    reply = { ...working, ...change };
    await context.sound();
    assert.match(el('audioStatus').textContent, expected);
    assert.equal(el('start').disabled, false);
  }
  reply = working;
  await context.sound();
  assert.equal(el('audioStatus').textContent, '');
});

let page = 0;
async function boot(t, { url = '/?start=dice', booth = true, phase = 'standby',
  existing = false, enabled = true, reject = false, omitRound = false, readRound,
  pollRound } = {}) {
  const saved = { window: globalThis.window, document: globalThis.document,
    fetch: globalThis.fetch, EventSource: globalThis.EventSource };
  t.after(() => Object.assign(globalThis, saved));
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const phases = [], actions = [], nodes = new Map();
  const element = () => ({
    style: {}, dataset: {}, append() {}, setAttribute() {},
    addEventListener() {}, removeEventListener() {},
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
  });
  globalThis.document = {
    body: element(), createElement: element, addEventListener() {},
    querySelector: selector => selector === '.companion-status'
      ? {style: {}, replaceChildren() {}} : null,
    querySelectorAll: () => [],
    getElementById(id) {
      if (id === 'micSettings' || id === 'speakerSettings') return null;
      if (!nodes.has(id)) nodes.set(id, element());
      return nodes.get(id);
    },
  };
  const location = new URL(url, 'http://booth.test');
  globalThis.window = {
    addEventListener() {}, location,
    history: { replaceState(_state, _title, href) { location.href = new URL(href, location); } },
    ArenaTheme: { resolveMeta: (_, value) => value, renderPhase: name => phases.push(name) },
  };
  if (booth) runInNewContext(asset('nav.js'), { document, window });
  let stream;
  globalThis.EventSource = class extends EventTarget {
    constructor() { super(); stream = this; }
    close() {}
  };
  const round = { round_id: 'r', status: 'running', state: 'rules', revision: 1, events: [] };
  const lobby = { shared: true, session_id: 's', revision: 1, phase, selected_game: 'dice' };
  const playing = { ...lobby, phase: 'game', game_id: 'dice', round_id: 'r', round, revision: 2 };
  if (omitRound) delete playing.round;
  let revision = playing.revision;
  async function push(state, id = 'r') {
    revision++;
    const update = { ...playing, round_id: id, revision,
      round: { ...round, round_id: id, state, revision } };
    stream.dispatchEvent(new MessageEvent('update', { data: JSON.stringify(update) }));
    await new Promise(setImmediate);
  }
  const game = { id: 'dice', enabled, participants: { player: 'LEFT', agent: 'RIGHT' } };
  globalThis.fetch = async (path, options = {}) => {
    if (options.method === 'POST') actions.push({ path, ...JSON.parse(options.body) });
    const response = data => ({ ok: true, json: async () => data });
    if (path === '/api/games') return response({ games: [game] });
    if (path === '/api/session' && options.headers?.['X-Dice-Round'] && pollRound) {
      return response({ ...playing, revision: ++revision, round: pollRound(round) });
    }
    if (path === '/api/session') return response(existing ? playing : lobby);
    if (path === '/api/session/actions') {
      if (reject) return { ok: false, status: 409, json: async () => ({ code: 'GAME_DISABLED' }) };
      return response(playing);
    }
    if (path === '/api/game/rounds/r') return response(readRound ? await readRound() : round);
    if (path.endsWith('/speech/current')) return response({});
    throw new Error('Unexpected game request ' + path);
  };
  const load = async () => {
    await import('../game/web/app.js?booth-entry=' + (++page));
    await new Promise(setImmediate);
  };
  await load();
  return { phases, actions, location, load, push };
}

for (const phase of ['standby', 'select']) {
  test('booth opens dice rules once from ' + phase + ' without issuing an intent', async t => {
    const { phases, actions, location, load } = await boot(t, {
      phase, url: '/?lang=zh&start=dice#play',
    });
    assert.equal(phases.at(-1), 'rules');
    assert.ok(!phases.includes('standby') && !phases.includes('select'));
    assert.deepEqual(actions.map(({ path, action, game }) => [path, action, game]),
      [['/api/session/actions', 'enter', 'dice']]);
    assert.equal(location.search + location.hash, '?lang=zh#play');
    await load();
    assert.equal(actions.length, 1, 'refresh must not start another round');
  });
}

test('ordinary game URLs keep the normal hall even with the same query', async t => {
  const { phases, actions, location } = await boot(t, { booth: false });
  assert.equal(phases.at(-1), 'standby');
  assert.equal(location.search, '?start=dice');
  assert.deepEqual(actions, []);
});

for (const url of ['/', '/?start=other', '/?start=dice&start=dice']) {
  test('booth ignores an absent or invalid start hint on ' + url, async t => {
    const { phases, actions } = await boot(t, { url });
    assert.equal(phases.at(-1), 'standby');
    assert.deepEqual(actions, []);
  });
}

test('existing shared game is attached without a new command', async t => {
  const readRound = t.mock.fn(() => { throw new Error('offline'); });
  const { phases, actions, push } = await boot(t, { existing: true, readRound });
  assert.equal(phases.at(-1), 'rules');
  assert.equal(readRound.mock.callCount(), 0);
  await push('ready');
  assert.equal(phases.at(-1), 'ready');
  assert.deepEqual(actions, []);
});

test('a failed fallback GET leaves round updates subscribed', async t => {
  const readRound = t.mock.fn(() => { throw new Error('offline'); });
  const { phases, actions, push } = await boot(t, { existing: true, omitRound: true, readRound });
  assert.equal(readRound.mock.callCount(), 1);
  await push('ready');
  assert.equal(phases.at(-1), 'ready');
  assert.deepEqual(actions, []);
});

test('a missing round and a silent stream recover through read-only polling', async t => {
  const pollRound = t.mock.fn(round => ({ ...round, state: 'ready', revision: 2 }));
  const { phases, actions } = await boot(t, {
    existing: true, omitRound: true, pollRound,
    readRound: () => { throw new Error('offline'); },
  });
  t.mock.timers.tick(1500);
  await new Promise(setImmediate);
  assert.equal(phases.at(-1), 'ready');
  t.mock.timers.tick(3000);
  assert.equal(pollRound.mock.callCount(), 1);
  assert.deepEqual(actions, []);
});

test('a late fallback GET cannot rewind the current or next round', async t => {
  let resolve;
  const pending = new Promise(done => { resolve = done; });
  const { phases, actions, push } = await boot(t, {
    existing: true, omitRound: true, readRound: () => pending,
  });
  await push('ready');
  assert.equal(phases.at(-1), 'ready');
  await push('game_start', 'next');
  assert.equal(phases.at(-1), 'game_start');
  resolve({ round_id: 'r', state: 'rules', revision: 1, events: [] });
  await new Promise(setImmediate);
  assert.equal(phases.at(-1), 'game_start');
  assert.deepEqual(actions, []);
});

test('disabled game cannot be entered by the shortcut', async t => {
  const { phases, actions } = await boot(t, { enabled: false });
  assert.equal(phases.at(-1), 'standby');
  assert.deepEqual(actions, []);
});

test('rejected entry restores the hall with no automatic retry', async t => {
  const diagnostic = t.mock.method(console, 'error', () => {});
  const { phases, actions } = await boot(t, { reject: true });
  assert.equal(phases.at(-1), 'standby');
  assert.deepEqual(actions.map(a => a.action), ['enter']);
  assert.equal(diagnostic.mock.calls[0].arguments[1].code, 'GAME_DISABLED');
});
