"""Durable transport/result journal; publication remains the product ledger's job.

A known run may be observed after a crash, but submission is never replayed.
Native success means result availability only, not semantic/user acceptance.
"""
import hashlib
import json
import math
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import UUID, uuid4

try:
    from .deerflow_client import ClientError, RunHandle
except ImportError:
    from deerflow_client import ClientError, RunHandle


class PlatformExecutionError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _uuid(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError):
        raise PlatformExecutionError('invalid_input') from None
    return value


def _hash(value):
    if not isinstance(value, str) or re.fullmatch('[0-9a-f]{64}', value) is None:
        raise PlatformExecutionError('invalid_input')
    return value


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or '\x00' in value or len(value.encode('utf-8')) > limit:
        raise PlatformExecutionError('invalid_input')
    return value


class PlatformExecutor:
    MAX_RESULT_BYTES = 2 * 1024 * 1024
    MAX_PAGES = 40

    def __init__(self, journal_path, client, *, owner_id, model_name,
                 policy_sha256, timeout_seconds=600, poll_seconds=0.5,
                 sleep=None, clock=None):
        self.owner_id = _text(owner_id, 256)
        self.model_name = _text(model_name, 256)
        self.policy_sha256 = _hash(policy_sha256)
        for value in (timeout_seconds, poll_seconds):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                raise PlatformExecutionError('invalid_input')
        self._client = client
        self._check_owner()
        self._path = str(journal_path)
        self._timeout = timeout_seconds
        self._poll = poll_seconds
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self.last_call_metrics = {'model': self.model_name}
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS platform_requests (
                request_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                canonical_binding_sha256 TEXT NOT NULL, thread_id TEXT NOT NULL,
                run_id TEXT, state TEXT NOT NULL, result TEXT, reason TEXT,
                metrics TEXT NOT NULL DEFAULT '{}')''')
            columns = {row[1] for row in db.execute('PRAGMA table_info(platform_requests)')}
            for name, definition in (('artifacts', "TEXT NOT NULL DEFAULT '{}'"),
                                     ('cancel_state', 'TEXT')):
                if name not in columns:
                    db.execute('ALTER TABLE platform_requests ADD COLUMN ' + name + ' ' + definition)
        self.artifact_store = None  # Loaded lazily; callers may bind their native local root.

    def _check_owner(self):
        if getattr(self._client, '_owner', self.owner_id) != self.owner_id:
            raise PlatformExecutionError('owner_mismatch')

    def _connect(self):
        db = sqlite3.connect(self._path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _row(self, db, request_id):
        self._check_owner()
        row = db.execute('SELECT * FROM platform_requests WHERE request_id=?', (request_id,)).fetchone()
        if row is not None and row['owner_id'] != self.owner_id:
            raise PlatformExecutionError('owner_mismatch')
        return row

    def snapshot(self, request_id):
        _uuid(request_id)
        with closing(self._connect()) as db:
            row = self._row(db, request_id)
        if row is None:
            return None
        value = dict(row)
        value['metrics'] = json.loads(value['metrics'])
        value['artifacts'] = json.loads(value['artifacts'])
        return value

    def _update(self, request_id, *, invalidate_own_success=False, **fields):
        allowed = {'run_id', 'state', 'result', 'reason', 'metrics', 'artifacts'}
        if not fields.keys() <= allowed:
            raise PlatformExecutionError('invalid_input')
        with closing(self._connect()) as db, db:
            if self._row(db, request_id) is None:
                raise PlatformExecutionError('outcome_unknown')
            assignments = ', '.join(key + '=?' for key in fields)
            changed = db.execute('UPDATE platform_requests SET ' + assignments +
                                 " WHERE request_id=? AND owner_id=? AND state <> 'cancelled'" +
                                 ('' if invalidate_own_success else " AND state <> 'success'"),
                                 (*fields.values(), request_id, self.owner_id)).rowcount
            if not changed and fields.get('run_id') is not None:
                # A reply may identify an already-cancelled in-flight run. Keep
                # that identity for cancellation, never revive its state/result.
                db.execute('UPDATE platform_requests SET run_id=? WHERE request_id=? AND owner_id=? AND run_id IS NULL',
                           (fields['run_id'], request_id, self.owner_id))
        # Raise AFTER commit so the late remote identity remains recoverable.
        if not changed and self.snapshot(request_id)['state'] == 'success':
            return False  # Another observer published; no late status or metrics may replace it.
        if not changed and fields.get('state') != 'cancelled':
            raise PlatformExecutionError('not_current')
        return True

    def _cancel_status(self, request_id, status):
        with closing(self._connect()) as db, db:
            self._row(db, request_id)
            db.execute("UPDATE platform_requests SET cancel_state=? WHERE request_id=? AND owner_id=? AND (cancel_state IS NULL OR cancel_state <> 'confirmed')",
                       (status, request_id, self.owner_id))

    def _handle(self, row):
        if not row or not row['run_id']:
            return None
        try:
            return RunHandle(_uuid(row['thread_id']), _uuid(row['run_id']), _uuid(row['request_id']))
        except PlatformExecutionError:
            return None

    def cancel(self, request_id):
        _uuid(request_id)
        with closing(self._connect()) as db, db:
            row = self._row(db, request_id)
            if row is None:
                raise PlatformExecutionError('outcome_unknown')
            db.execute("UPDATE platform_requests SET state='cancelled', result=NULL, artifacts='{}', reason='not_current', cancel_state=CASE WHEN cancel_state='confirmed' THEN cancel_state ELSE 'unknown' END WHERE request_id=? AND owner_id=?",
                       (request_id, self.owner_id))
        self._cancel(request_id, self._handle(row))
        return self.snapshot(request_id)

    def reconcile_cancel(self, request_id):
        row = self.snapshot(request_id)
        if row is None or row['state'] != 'cancelled':
            raise PlatformExecutionError('invalid_input')
        handle = self._handle(row)
        if handle is not None:
            try:
                self._check_owner()
                value = self._client.get_run(handle)
                if value.get('status') in ('success', 'error', 'timeout', 'interrupted'):
                    self._cancel_status(request_id, 'confirmed')
            except Exception:  # noqa: BLE001 - Best-effort observation cannot erase local cancellation.
                return self.snapshot(request_id)
        return self.snapshot(request_id)

    def _cancel(self, request_id, handle):
        if handle is not None:
            try:
                self._check_owner()
                self._client.cancel_run(handle)
                self._cancel_status(request_id, 'requested')
            except Exception:
                # A cancel request is best effort; it does not prove remote termination.
                self._cancel_status(request_id, 'unknown')

    def _current(self, current, request_id, handle=None):
        try:
            valid = current() is True
        except Exception:
            valid = False
        if not valid or self.snapshot(request_id)['state'] == 'cancelled':
            self.cancel(request_id)
            raise PlatformExecutionError('not_current')

    def _deadline(self, deadline):
        if self._clock() >= deadline:
            raise PlatformExecutionError('outcome_unknown')

    def _metrics(self, snapshot):
        value = {'model': self.model_name}
        for key in ('total_input_tokens', 'total_output_tokens', 'total_tokens', 'llm_call_count', 'message_count'):
            number = snapshot.get(key)
            if type(number) is int and 0 <= number <= 10**12:
                value[key] = number
        reason = snapshot.get('stop_reason')
        if reason is None or isinstance(reason, str) and re.fullmatch('[a-z_]{1,80}', reason):
            value['stop_reason'] = reason
        self.last_call_metrics = value
        return value

    def _store(self):
        if self.artifact_store is None:
            try:
                from .platform_artifacts import PlatformArtifactStore
            except ImportError:
                from platform_artifacts import PlatformArtifactStore
            self.artifact_store = PlatformArtifactStore(Path(self._path).parent / 'platform-artifacts')
        return self.artifact_store

    def _restore_artifacts(self, cached, checkpoint):
        manifest = json.loads(cached['artifacts'])
        if manifest:
            if (manifest.get('request_id') != cached['request_id'] or manifest.get('owner_id') != self.owner_id
                    or manifest.get('thread_id') != cached['thread_id'] or manifest.get('run_id') != cached['run_id']):
                raise PlatformExecutionError('artifact_unavailable')
            store = self._store()
            checkpoint()
            if store.manifest(cached['request_id'], self.owner_id) != manifest:
                raise PlatformExecutionError('artifact_unavailable')
            for file in manifest['files']:
                checkpoint()
                store.read(cached['request_id'], self.owner_id, file['file_id'])
                checkpoint()
        elif not isinstance(cached['result'], str) or not cached['result'].strip():
            raise PlatformExecutionError('artifact_unavailable')
        return manifest

    def _saved_result(self, request_id, current, deadline):
        with closing(self._connect()) as db:
            cached = dict(self._row(db, request_id))
        handle = self._handle(cached)
        def checkpoint():
            self._current(current, request_id, handle)
            self._deadline(deadline)
        checkpoint()
        if cached['state'] != 'success':
            raise PlatformExecutionError('outcome_unknown')
        try:
            self._restore_artifacts(cached, checkpoint)
            checkpoint()
        except PlatformExecutionError:
            raise
        except Exception:  # noqa: BLE001 - Local store corruption must fail closed with a stable code.
            raise PlatformExecutionError('artifact_unavailable') from None
        self.last_call_metrics = json.loads(cached['metrics']) or {'model': self.model_name}
        return cached['result']

    def complete(self, *, request_id, source_sha256, binding_sha256, system, prompt, current, observe_only=False):
        if type(observe_only) is not bool:
            raise PlatformExecutionError('invalid_input')
        _uuid(request_id)
        _hash(source_sha256)
        _hash(binding_sha256)
        _text(system, 512 * 1024)
        _text(prompt, 4 * 1024 * 1024)
        self._check_owner()
        bound = dict(request_id=request_id, owner_id=self.owner_id, model_name=self.model_name,
                     policy_sha256=self.policy_sha256, source_sha256=source_sha256,
                     binding_sha256=binding_sha256,
                     system_sha256=hashlib.sha256(system.encode('utf-8')).hexdigest(),
                     prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest())
        digest = hashlib.sha256(json.dumps(bound, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')).hexdigest()
        # BEGIN IMMEDIATE is a cross-process admission fence. Commit BEFORE I/O.
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = self._row(db, request_id)
            if row is not None:
                if row['canonical_binding_sha256'] != digest:
                    raise PlatformExecutionError('request_conflict')
                if observe_only and self._handle(row) is None:
                    raise PlatformExecutionError('outcome_unknown')
                cached = dict(row)
            else:
                if observe_only:
                    raise PlatformExecutionError('outcome_unknown')
                cached = None
                thread_id = str(uuid4())
                db.execute('INSERT INTO platform_requests (request_id, owner_id, canonical_binding_sha256, thread_id, state) VALUES (?,?,?,?,?)',
                           (request_id, self.owner_id, digest, thread_id, 'submitting'))
        self.last_call_metrics = {'model': self.model_name}
        if cached is not None:
            cached_handle = self._handle(cached)
            self._current(current, request_id, cached_handle)
            self.last_call_metrics = json.loads(cached['metrics']) or {'model': self.model_name}
            if cached['state'] == 'success':
                return self._saved_result(request_id, current, self._clock() + self._timeout)
            if cached['state'] not in ('submitting', 'running', 'unknown'):
                raise PlatformExecutionError(cached['reason'] or 'run_failed')
            if cached_handle is None:
                raise PlatformExecutionError('outcome_unknown')
        handle = cached_handle if cached is not None else None
        deadline = self._clock() + self._timeout
        published_here = False
        try:
            self._current(current, request_id)
            self._deadline(deadline)
            if cached is None:
                self._client.create_thread(thread_id)
                self._deadline(deadline)
                self._current(current, request_id)
                # The gateway accepts one user input; preserve both instruction strings.
                wire_prompt = json.dumps({'system_instructions': system, 'user_request': prompt}, ensure_ascii=False)
                self._deadline(deadline)
                handle = self._client.submit_run(thread_id, request_id, wire_prompt, self.model_name)
                self._update(request_id, run_id=handle.run_id, state='running')
            self._deadline(deadline)
            self._current(current, request_id, handle)
            while True:
                self._current(current, request_id, handle)
                if self._clock() >= deadline:
                    if not self._update(request_id, state='unknown', reason='timeout'):
                        return self._saved_result(request_id, current, deadline)
                    self._cancel(request_id, handle)
                    raise PlatformExecutionError('outcome_unknown')
                snapshot = self._client.get_run(handle)
                self._current(current, request_id, handle)
                self._deadline(deadline)
                metrics = self._metrics(snapshot)
                if not self._update(request_id, metrics=json.dumps(metrics)):
                    return self._saved_result(request_id, current, deadline)
                status = snapshot.get('status')
                if status == 'success':
                    if snapshot.get('stop_reason') is not None:
                        raise PlatformExecutionError('incomplete_result')
                    # GET run may expose staged success before native delivery
                    # and the final run row are persisted. Only this executor's
                    # new private thread + one submit permits the aggregate gate.
                    completion = self._completion_snapshot(handle, current, request_id, deadline)
                    if completion is None:
                        self._sleep(self._poll)
                        continue
                    fresh, delivery = completion
                    metrics = self._metrics(fresh)
                    if not self._update(request_id, metrics=json.dumps(metrics)):
                        return self._saved_result(request_id, current, deadline)
                    if fresh.get('status') in ('error', 'timeout', 'interrupted'):
                        raise PlatformExecutionError('run_failed')
                    if fresh.get('status') != 'success':
                        raise PlatformExecutionError('outcome_unknown')
                    if fresh.get('stop_reason') is not None:
                        raise PlatformExecutionError('incomplete_result')
                    def checkpoint():
                        self._current(current, request_id, handle)
                        self._deadline(deadline)
                    checkpoint()
                    artifacts = self._store().capture(request_id, self.owner_id, handle,
                                                     delivery, self._client, checkpoint)
                    checkpoint()
                    result = self._result(handle, current, request_id, deadline,
                                          has_files=bool(artifacts['files']))
                    self._current(current, request_id, handle)
                    self._deadline(deadline)
                    published_here = self._update(request_id, state='success', result=result, reason=None,
                                                  artifacts=json.dumps(artifacts))
                    if not published_here:
                        return self._saved_result(request_id, current, deadline)
                    self._current(current, request_id, handle)
                    self._deadline(deadline)
                    return result
                if status in ('error', 'timeout', 'interrupted'):
                    raise PlatformExecutionError('run_failed')
                if status not in ('pending', 'running'):
                    raise PlatformExecutionError('outcome_unknown')
                self._sleep(self._poll)
        except PlatformExecutionError as exc:
            if exc.code == 'not_current':
                self._cancel(request_id, handle)
            else:
                uncertain = exc.code == 'outcome_unknown'
                if not self._update(request_id, invalidate_own_success=published_here,
                                    state='unknown' if uncertain else 'failed', reason=exc.code, result=None, artifacts='{}'):
                    return self._saved_result(request_id, current, deadline)
                if uncertain:
                    self._cancel(request_id, handle)
            raise
        except Exception as exc:
            if self.snapshot(request_id)['state'] == 'cancelled':
                self._cancel(request_id, handle)
                raise PlatformExecutionError('not_current') from None
            definitive = isinstance(exc, ClientError) and re.fullmatch(r'http_4\d\d', exc.code or '')
            code = 'request_rejected' if definitive else 'outcome_unknown'
            if not self._update(request_id, invalidate_own_success=published_here,
                                state='failed' if definitive else 'unknown', reason=code, result=None, artifacts='{}'):
                return self._saved_result(request_id, current, deadline)
            if not definitive:
                self._cancel(request_id, handle)
            raise PlatformExecutionError(code) from None

    def _completion_snapshot(self, handle, current, request_id, deadline):
        # Fence each slow native read independently. Count zero only waits;
        # malformed or ambiguous evidence fails closed and never resubmits.
        reads = (self._client.get_unique_run, self._client.get_persisted_terminal_count,
                 self._client.get_run_delivery, self._client.get_run)
        for index, read in enumerate(reads):
            self._current(current, request_id, handle)
            self._deadline(deadline)
            value = read(handle)
            self._current(current, request_id, handle)
            self._deadline(deadline)
            if index == 1 and value == 0:
                return None
            if index == 2:
                delivery = value
        return value, delivery

    def _result(self, handle, current, request_id, deadline, *, has_files=False):
        cursor = None
        seen = set()
        rows = []
        size = 0
        for _ in range(self.MAX_PAGES):
            self._current(current, request_id, handle)
            if self._clock() >= deadline:
                raise PlatformExecutionError('outcome_unknown')
            page = self._client.get_run_messages(handle, before_seq=cursor, limit=50)
            self._current(current, request_id, handle)
            self._deadline(deadline)
            size += len(json.dumps(page, ensure_ascii=False).encode('utf-8'))
            if size > self.MAX_RESULT_BYTES:
                raise PlatformExecutionError('invalid_result')
            seqs = []
            for row in page['data']:
                if not isinstance(row, dict):
                    raise PlatformExecutionError('invalid_result')
                seq = row.get('seq')
                if (type(seq) is not int or seq < 1 or seq in seen or cursor is not None and seq >= cursor
                        or row.get('thread_id') != handle.thread_id or row.get('run_id') != handle.run_id
                        or row.get('category') != 'message'):
                    raise PlatformExecutionError('invalid_result')
                seqs.append(seq)
                seen.add(seq)
                rows.append(row)
            if seqs != sorted(seqs):
                raise PlatformExecutionError('invalid_result')
            if not page['has_more']:
                break
            if not seqs:
                raise PlatformExecutionError('invalid_result')
            cursor = min(seqs)
        else:
            raise PlatformExecutionError('invalid_result')
        for row in sorted(rows, key=lambda row: row['seq'], reverse=True):
            metadata = row.get('metadata')
            message = row.get('content')
            if not isinstance(metadata, dict) or not isinstance(message, dict):
                raise PlatformExecutionError('invalid_result')
            if metadata.get('caller') != 'lead_agent' or row.get('event_type') != 'llm.ai.response' or message.get('type') != 'ai':
                continue
            extra = message.get('additional_kwargs', {})
            if not isinstance(extra, dict):
                raise PlatformExecutionError('invalid_result')
            if extra.get('hide_from_ui') is True or message.get('name') == 'summary':
                continue
            response_meta = message.get('response_metadata', {})
            calls = message.get('tool_calls')
            tool_event = bool(has_files and isinstance(calls, list) and calls and all(
                isinstance(call, dict) and isinstance(call.get('name'), str) and call['name']
                and isinstance(call.get('args'), dict) for call in calls))
            if (not isinstance(response_meta, dict) or calls and not tool_event or message.get('invalid_tool_calls')
                    or extra.get('tool_calls') and not tool_event or extra.get('phase') not in (None, 'final')
                    or message.get('phase') not in (None, 'final')
                    or response_meta.get('finish_reason') not in ((None, 'stop', 'end_turn', 'tool_calls')
                                                                if tool_event else (None, 'stop', 'end_turn'))
                    or response_meta.get('stop_reason') not in (None, 'end_turn')):
                raise PlatformExecutionError('invalid_result')
            content = message.get('content')
            if isinstance(content, str):
                result = content
            elif isinstance(content, list):
                parts = []
                for block in content:
                    if isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str) and block.get('phase') in (None, 'final'):
                        parts.append(block['text'])
                    elif isinstance(block, dict) and block.get('type') in ('reasoning', 'thinking', 'redacted_thinking'):
                        continue
                    else:
                        raise PlatformExecutionError('invalid_result')
                result = ''.join(parts)
            else:
                raise PlatformExecutionError('invalid_result')
            if '\x00' in result or len(result.encode('utf-8')) > self.MAX_RESULT_BYTES:
                raise PlatformExecutionError('invalid_result')
            if tool_event:
                continue  # Captured bytes prove file delivery; tool-invocation prose is not final prose.
            if not result.strip() or re.fullmatch(r'\s*\[[^\]]*\]\([^\n]+\)\s*', result):
                if has_files:
                    return ''  # The actual manifest supplies the full file set, without a primary guess.
                raise PlatformExecutionError('invalid_result')
            return result
        if has_files:
            return ''
        raise PlatformExecutionError('invalid_result')



