// Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
// SPDX-License-Identifier: Apache-2.0
// Shared session transport. Browser input never creates a private game round.
export function createSessionClient({ requestJson, onSnapshot, onConnection = () => {} }) {
  let snapshot = null;
  let source = null;
  let streamTimer = null;
  let progressTimer = null;
  let watching = false;
  let retryMs = 1000;
  let pending = Promise.resolve();
  let localClient = false;
  const roundSubscribers = new Set();
  let nonce = 0;
  const clientId = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random()}`;

  function ingest(value) {
    if (!value || typeof value !== 'object' || !value.session_id) return;
    if (snapshot?.session_id === value.session_id && Number(value.revision) < Number(snapshot.revision)) return;
    if ('local_client' in value) localClient = value.local_client === true;
    snapshot = value;
    if (watching) watchProgress(Boolean(value.shared && value.round_id));
    onSnapshot(value);
    for (const listener of roundSubscribers) listener(value);
  }

  async function refresh() {
    ingest(await requestJson('/api/session'));
  }

  // A stream can go silent even after acknowledging the last intent. Only
  // check while waiting for the backend to advance, never while waiting for a player.
  function watchProgress(active) {
    watching = active;
    clearTimeout(progressTimer);
    if (!active) return;
    progressTimer = setTimeout(async () => {
      const previous = snapshot;
      try {
        const latest = await requestJson('/api/session', {
          cache: 'no-store', signal: AbortSignal.timeout(2500),
          // Only an attached game's progress check counts as fallback presence.
          headers: previous?.shared && previous.round_id
            ? { 'X-Dice-Session': previous.session_id, 'X-Dice-Round': previous.round_id }
            : {},
        });
        if (watching && previous === snapshot) ingest(latest);
      } catch {
        // A read failure must not resubmit the player's command.
      } finally {
        if (watching && previous === snapshot) watchProgress(true);
      }
    }, 1500);
  }

  function scheduleStream(delay) {
    clearTimeout(streamTimer);
    streamTimer = setTimeout(openStream, delay);
  }

  function openStream() {
    source?.close();
    const stream = new EventSource('/api/session/stream');
    source = stream;
    // Even an idle server sends a full heartbeat every 15 s. A silent connection
    // can still look OPEN after a network change, so replace it before the 45 s grace expires.
    scheduleStream(25000);
    const receive = (event) => {
      if (stream !== source) return;
      try {
        const value = JSON.parse(event.data);
        if (snapshot?.session_id === value.session_id && value.revision < snapshot.revision) return;
        retryMs = 1000;
        scheduleStream(25000);
        if (event.type !== 'heartbeat' || value.session_id !== snapshot?.session_id
            || value.revision !== snapshot.revision) ingest(value);
      } catch (error) { console.error('Session snapshot failed:', error); }
    };
    for (const type of ['snapshot', 'update', 'heartbeat']) stream.addEventListener(type, receive);
    stream.onopen = () => { if (stream === source) onConnection(true); };
    stream.onerror = () => {
      if (stream !== source) return;
      // A server restart can leave EventSource permanently CLOSED. Retry only
      // the read-only stream, never the player's previous action.
      stream.close();
      source = null;
      scheduleStream(retryMs);
      retryMs = Math.min(8000, retryMs * 2);
      onConnection(false);
    };
  }

  async function connect() {
    await refresh();
    openStream();
  }

  function action(name, data = {}) {
    const command = { action: name, ...data, session_id: snapshot?.session_id,
      request_id: `${clientId}:${++nonce}` };
    // Capture the state the user actually saw, not the state when a delayed
    // request reaches the head of the queue.
    if (name === 'intent' || name === 'exit') {
      command.round_id ??= snapshot?.round_id;
      command.state ??= snapshot?.round?.state;
      command.state_version ??= snapshot?.round?.state_version;
    }
    const send = async () => {
      let response;
      try {
        response = await requestJson('/api/session/actions', { method: 'POST', body: JSON.stringify(command) });
      } catch (error) {
        if (error.code === 'SESSION_STALE') await refresh();
        // One transport retry retains the request id. Business rejections are final.
        if (error.code) throw error;
        response = await requestJson('/api/session/actions', { method: 'POST', body: JSON.stringify(command) });
      }
      // An intent can still succeed while the stream is dead. Expect a matching
      // push soon, otherwise get the latest snapshot over a fresh connection.
      if (command.session_id !== snapshot?.session_id) return snapshot;
      if (source && name === 'intent' && response.revision > snapshot.revision) scheduleStream(2000);
      ingest(response);
      return response;
    };
    const result = pending.then(send);
    pending = result.catch(() => {});
    return result;
  }

  return { connect, action, refresh, watchProgress,
    subscribeRound(roundId, receive) {
      const listener = (value) => { if (value.round_id === roundId && value.round) receive(value.round); };
      roundSubscribers.add(listener);
      return () => roundSubscribers.delete(listener);
    },
    close() {
      watchProgress(false);
      clearTimeout(streamTimer);
      source?.close();
      source = null;
      roundSubscribers.clear();
    },
    get snapshot() { return snapshot; }, get shared() { return snapshot?.shared === true; },
    get localClient() { return localClient; }, get ready() { return source?.readyState === 1; } };
}
