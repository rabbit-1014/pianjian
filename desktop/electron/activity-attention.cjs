'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

const ACTIVE = new Set(['pending', 'queued', 'extracting', 'building', 'running', 'cancel_requested']);
const NEEDS_INPUT = new Set(['unknown', 'needs_clarification', 'unsupported']);
const STATES = new Set([...ACTIVE, ...NEEDS_INPUT, 'idle', 'available', 'partial', 'failed', 'canceled', 'rejected', 'interrupted']);
const validId = (id) => typeof id === 'string' && /^[a-zA-Z0-9_-]{1,128}$/.test(id);
const validMarker = (marker) => typeof marker === 'string'
  && /:[01]:[01]$/.test(marker) && STATES.has(marker.slice(0, -4));

class ActivityAttention {
  constructor(statePath) {
    this.statePath = statePath;
    this.record = null;
    this.persistenceError = false;
    try {
      if (fs.statSync(statePath).size > 4096) throw new Error('invalid_attention_file');
      const raw = JSON.parse(fs.readFileSync(statePath, 'utf8'));
      if (raw?.schema_version !== 1 || !validId(raw.request_id) || !validMarker(raw.marker)
          || typeof raw.unread !== 'boolean') throw new Error('invalid_attention_file');
      this.record = { schema_version: 1, request_id: raw.request_id, marker: raw.marker, unread: raw.unread };
    } catch (error) {
      // Lost cosmetic history never changes the controller's task or unknown state.
      this.persistenceError = error.code !== 'ENOENT';
    }
  }

  observe(snapshot) { return this._update(snapshot, false); }
  markSeen(snapshot) { return this._update(snapshot, true); }

  _update(snapshot = {}, seen) {
    const id = snapshot.task?.request_id;
    const hasTask = validId(id);
    const state = STATES.has(snapshot.status?.state) ? snapshot.status.state : 'unknown';
    const partial = snapshot.status?.partial === true;
    const uncertain = snapshot.submission_unknown === true;
    if (hasTask) {
      const marker = `${state}:${Number(partial)}:${Number(uncertain)}`;
      const previous = this.record;
      // A first terminal observation is history. Only a known task's change alerts.
      let unread = previous?.request_id === id ? previous.unread : false;
      if (previous?.request_id === id && previous.marker !== marker) {
        unread = !ACTIVE.has(state) && state !== 'idle' || uncertain;
      }
      if (seen) unread = false;
      if (!previous || previous.request_id !== id || previous.marker !== marker || previous.unread !== unread) {
        this.record = { schema_version: 1, request_id: id, marker, unread };
        this._persist();
      }
    }

    const unread = hasTask && this.record.unread;
    const needsInput = hasTask && (uncertain || NEEDS_INPUT.has(state));
    let activity = 'idle';
    if (needsInput) activity = 'needs_input';
    else if (snapshot.error || snapshot.connected === false && snapshot.connecting !== true) activity = 'blocked';
    else if (hasTask) {
      if (partial || ['partial', 'failed', 'rejected', 'interrupted'].includes(state)) activity = 'blocked';
      else if (ACTIVE.has(state)) activity = 'running';
      else if (state === 'available' && unread) activity = 'ready';
    }
    return { unread, needsInput, activity, ...(this.persistenceError ? { persistenceError: true } : {}) };
  }

  _persist() {
    let temporary, fd;
    try {
      fs.mkdirSync(path.dirname(this.statePath), { recursive: true });
      temporary = `${this.statePath}.${process.pid}.${randomUUID()}.tmp`;
      fd = fs.openSync(temporary, 'wx', 0o600);
      fs.writeFileSync(fd, JSON.stringify(this.record) + '\n', 'utf8');
      fs.fsyncSync(fd);
      fs.closeSync(fd);
      fd = undefined;
      fs.renameSync(temporary, this.statePath);
      this.persistenceError = false;
    } catch {
      // Keep the in-memory acknowledgement; attention IO must not break the bridge.
      this.persistenceError = true;
    } finally {
      if (fd !== undefined) { try { fs.closeSync(fd); } catch {} }
      if (temporary) { try { fs.unlinkSync(temporary); } catch {} }
    }
  }
}

module.exports = { ActivityAttention };
