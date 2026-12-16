// Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
// SPDX-License-Identifier: Apache-2.0
import assert from 'node:assert/strict';
import test from 'node:test';
import { register } from '../game/web/games/dice.js';

test('the current phase owns the progress row across preflight, placement and reconnect', async t => {
  const nodes = new Map();
  const $ = id => {
    if (!nodes.has(id)) nodes.set(id, {
      style: {}, classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
      addEventListener() {}, removeEventListener() {},
    });
    return nodes.get(id);
  };
  const previous = globalThis.document;
  globalThis.document = { querySelector: () => null };
  t.after(() => { globalThis.document = previous; });
  let handlers;
  const game = register({
    $, state: {}, setPhase() {}, setIdleReturn() {}, setActiveRound() {}, stopSpeech() {},
    createRoundClient(id, callbacks) {
      handlers = callbacks;
      return { roundId: 'r', start() {}, cancel() {} };
    },
  });
  await game.enter({ id: 'dice', participants: { player: 'LEFT', agent: 'RIGHT' } });
  t.after(() => game.teardown());
  handlers.onSyncState({ state: 'arm_check' });
  assert.match($('gameStartText').textContent, /检查/);
  handlers.onStateChange('game_start', {});
  assert.match($('gameStartText').textContent, /骰盅/);
  handlers.onEvent({ event: 'robot', phase: 'grip', progress: 0 });
  assert.match($('armGameStartText').textContent, /握紧/);
  handlers.onEvent({ event: 'robot', state_version: 1, zh: '上局进度' }, { state_version: 2 });
  assert.match($('armGameStartText').textContent, /握紧/);
  handlers.onSyncState({ state: 'shake_countdown' });
  assert.match($('armCountdownText').textContent, /一起摇/);
  handlers.onSyncState({ state: 'stop_call' });
  assert.match($('armShakingText').textContent, /放回/);
  handlers.onSyncState({ state: 'rehome_failed' });
  assert.equal($('armRetry').textContent, '重试归位');
  handlers.onSyncState({ state: 'arm_locked' });
  assert.match($('armFailedStatus').textContent, /绿色按钮/);
});
