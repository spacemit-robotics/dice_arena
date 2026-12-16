// Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
// SPDX-License-Identifier: Apache-2.0
// Run with node --test tests/test_shared_session.mjs
import assert from 'node:assert/strict';
import test from 'node:test';
import { createSessionClient } from '../game/web/shared-session.js';

function snapshot(revision, state, session_id = 'a') {
  return { session_id, revision, shared: true, round_id: 'r', round: { state, revision } };
}

async function setup(t, fetchState = () => snapshot(1, 'ready')) {
  const streams = [], actions = [], states = [];
  const original = globalThis.EventSource;
  t.mock.timers.enable({ apis: ['setTimeout'] });
  globalThis.EventSource = class extends EventTarget {
    constructor(url) {
      super();
      assert.equal(url, '/api/session/stream');
      streams.push(this);
    }
    send(type, value) {
      this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify(value) }));
    }
    close() { this.closed = true; }
  };
  const client = createSessionClient({
    onSnapshot() {},
    async requestJson(url, options) {
      if (url === '/api/session') return fetchState(options);
      assert.equal(url, '/api/session/actions');
      actions.push(JSON.parse(options.body).intent);
      return snapshot(2, 'arm_check');
    },
  });
  t.after(() => {
    client.close();
    globalThis.EventSource = original;
  });
  await client.connect();
  client.subscribeRound('r', round => states.push(round.state));
  streams[0].send('snapshot', snapshot(1, 'ready'));
  return { client, streams, actions, states };
}

test('a failed stream reconnects after a restart without replaying a start intent', async t => {
  const { client, streams, actions, states } = await setup(t);
  await client.action('intent', { intent: 'start_shake' });
  streams[0].onerror();
  t.mock.timers.tick(1000);
  assert.equal(streams.length, 2);
  assert.ok(streams[0].closed);
  streams[1].send('snapshot', snapshot(1, 'game_start', 'b'));
  streams[0].send('update', snapshot(8, 'arm_check'));
  assert.equal(states.at(-1), 'game_start');
  assert.deepEqual(actions, ['start_shake']);
  streams[1].onerror();
  client.close();
  t.mock.timers.tick(60000);
  assert.equal(streams.length, 2);
});

test('only progress polling identifies the attached round, never replays commands', async t => {
  const reads = [];
  const { client, streams, actions } = await setup(t, options => {
    reads.push(options?.headers);
    return snapshot(3, 'shaking');
  });
  assert.equal(reads[0], undefined);
  streams[0].onerror();
  client.watchProgress(true);
  for (let i = 0; i < 32; i++) {
    t.mock.timers.tick(1500);
    await new Promise(setImmediate);
    assert.deepEqual(reads[i + 1], { 'X-Dice-Session': 'a', 'X-Dice-Round': 'r' });
  }
  assert.deepEqual(actions, []);
  client.watchProgress(false);
  await client.refresh();
  assert.equal(reads.at(-1), undefined);
});

test('an unacknowledged HTTP state cannot strand the page on arm_check', async t => {
  const { client, streams, actions, states } = await setup(t);
  await client.action('intent', { intent: 'start_shake' });
  assert.equal(states.at(-1), 'arm_check');
  t.mock.timers.tick(2000);
  assert.equal(streams.length, 2);
  streams[1].send('snapshot', snapshot(5, 'shaking'));
  streams[1].send('update', snapshot(2, 'arm_check'));
  assert.equal(states.at(-1), 'shaking');
  assert.deepEqual(actions, ['start_shake']);
});

test('live updates and heartbeats keep a single subscription, silent streams expire', async t => {
  const { client, streams, states } = await setup(t);
  await client.action('intent', { intent: 'start_shake' });
  streams[0].send('update', snapshot(3, 'game_start'));
  for (let i = 0; i < 3; ++i) {
    t.mock.timers.tick(15000);
    streams[0].send('heartbeat', snapshot(3, 'game_start'));
  }
  assert.equal(streams.length, 1);
  assert.equal(states.at(-1), 'game_start');
  t.mock.timers.tick(30000);
  assert.equal(streams.length, 2);
});

test('a silent push after arm_check still reaches results without sending any action', async t => {
  let reads = 0;
  const { client, streams, states, actions } = await setup(t, () => {
    reads += 1;
    if (reads === 2) throw new Error('offline');
    return reads === 1 ? snapshot(1, 'ready') : snapshot(10, 'result');
  });
  t.mock.timers.tick(3000);
  assert.equal(reads, 1);
  streams[0].send('update', snapshot(2, 'arm_check'));
  client.watchProgress(true);
  t.mock.timers.tick(1500);
  await new Promise(setImmediate);
  t.mock.timers.tick(1500);
  await new Promise(setImmediate);
  assert.equal(states.at(-1), 'result');
  client.watchProgress(false);
  t.mock.timers.tick(5000);
  assert.equal(reads, 3);
  assert.deepEqual(actions, []);
});

test('a late status read cannot replace a newer push from a restarted service', async t => {
  let reply;
  const { client, streams, states } = await setup(t, () => {
    if (!reply) {
      reply = true;
      return snapshot(1, 'ready');
    }
    return new Promise(resolve => { reply = resolve; });
  });
  client.watchProgress(true);
  streams[0].send('update', snapshot(3, 'shaking'));
  t.mock.timers.tick(1500);
  streams[0].send('snapshot', snapshot(1, 'result', 'b'));
  reply(snapshot(4, 'analysis'));
  await new Promise(setImmediate);
  assert.equal(states.at(-1), 'result');
  assert.equal(client.snapshot.session_id, 'b');
});
