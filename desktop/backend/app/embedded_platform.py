"""Durable, single-dispatch local executor over the pinned embedded SDK."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

from platform_artifacts import PlatformArtifactStore, _read, MAX_TOTAL_BYTES
from platform_executor import PlatformExecutionError, _uuid, _hash, _text


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode('utf8')).hexdigest()


class EmbeddedPlatform:
    def __init__(self, data_dir, *, owner_id, python_executable=None, worker=None,
                 model_name='deepseek-v4-pro', base_url='https://api.deepseek.com',
                 credential=None, timeout_seconds=600):
        self.root = Path(data_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.owner_id = _text(owner_id, 128)
        self.model_name = _text(model_name, 256)
        self.base_url = _text(base_url, 2048)
        if timeout_seconds <= 0:
            raise ValueError('invalid_timeout')
        self.policy_sha256 = _digest({'release':'345f08be00c8a9495079b732a39b46aa9af1584e',
            'mode':'embedded-process', 'model':model_name, 'base_url':base_url,
            'tools':['ls','read_file','write_file','present_files'], 'boundary_schema':1})
        self.python = str(python_executable or sys.executable)
        self.worker = str(worker or Path(__file__).with_name('embedded_worker.py'))
        self.credential = credential or (lambda: os.environ.get('DEEPSEEK_API_KEY', ''))
        self.timeout = timeout_seconds
        self._children = {}
        self._lock = threading.Lock()
        self.last_call_metrics = {'model':model_name}
        self.artifact_store = None
        with closing(self._connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS embedded_requests (
                request_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, binding TEXT NOT NULL,
                thread_id TEXT NOT NULL, run_id TEXT NOT NULL, state TEXT NOT NULL,
                result TEXT, reason TEXT, directory TEXT NOT NULL, artifacts TEXT NOT NULL DEFAULT '{}',
                metrics TEXT NOT NULL DEFAULT '{}', cancel_state TEXT)''')

    def _connect(self):
        db = sqlite3.connect(self.root/'requests.sqlite3', timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def snapshot(self, request_id):
        _uuid(request_id)
        with closing(self._connect()) as db:
            row = db.execute('SELECT * FROM embedded_requests WHERE request_id=? AND owner_id=?',
                             (request_id,self.owner_id)).fetchone()
        if row is None:
            return None
        row = dict(row)
        for name in ('artifacts','metrics'):
            row[name] = json.loads(row[name])
        return row

    def scope_current(self):
        return True  # The product separately checks request authorization/current revision.

    def readiness(self):
        return Path(self.python).is_file() and Path(self.worker).is_file()

    def _update(self, request_id, **fields):
        with closing(self._connect()) as db, db:
            changed = db.execute('UPDATE embedded_requests SET '+', '.join(k+'=?' for k in fields)+
                " WHERE request_id=? AND owner_id=? AND state NOT IN ('success','cancelled')",
                (*fields.values(),request_id,self.owner_id)).rowcount
        return bool(changed)

    def _stop(self, request_id):
        with self._lock:
            process = self._children.get(request_id)
        if process is not None:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
            return True
        # A different process's PID is never guessed or killed.
        return False

    def cancel(self, request_id):
        _uuid(request_id)
        with closing(self._connect()) as db, db:
            changed = db.execute("UPDATE embedded_requests SET state='cancelled',result=NULL,artifacts='{}',reason='not_current',cancel_state='unknown' WHERE request_id=? AND owner_id=?",
                (request_id,self.owner_id)).rowcount
        if not changed:
            raise PlatformExecutionError('outcome_unknown')
        if self._stop(request_id):
            with closing(self._connect()) as db, db:
                db.execute("UPDATE embedded_requests SET cancel_state='confirmed' WHERE request_id=? AND owner_id=?", (request_id,self.owner_id))
        return self.snapshot(request_id)

    def reconcile_cancel(self, request_id):
        row = self.snapshot(request_id)
        if row is None or row['state'] != 'cancelled':
            raise PlatformExecutionError('invalid_input')
        if row['cancel_state'] != 'confirmed':
            self.cancel(request_id)
        return self.snapshot(request_id)

    def _current(self, request_id, current):
        if current() is not True or self.snapshot(request_id)['state'] == 'cancelled':
            self.cancel(request_id)
            raise PlatformExecutionError('not_current')

    def _restore(self, row, current):
        self._current(row['request_id'], current)
        if row['state'] != 'success':
            raise PlatformExecutionError(row.get('reason') or 'outcome_unknown')
        self.last_call_metrics = row['metrics']
        if row['artifacts']:
            store = self.artifact_store or PlatformArtifactStore(self.root/'artifacts')
            if store.manifest(row['request_id'],self.owner_id) != row['artifacts']:
                raise PlatformExecutionError('invalid_result')
            for f in row['artifacts']['files']:
                store.read(row['request_id'],self.owner_id,f['file_id'])
        self._current(row['request_id'], current)
        return row['result']

    def complete(self, *, request_id, source_sha256, binding_sha256, system, prompt,
                 current, observe_only=False):
        _uuid(request_id); _hash(source_sha256); _hash(binding_sha256)
        _text(system,512*1024); _text(prompt,4*1024*1024)
        binding = _digest(dict(owner=self.owner_id, policy=self.policy_sha256,
            source=source_sha256,binding=binding_sha256,system=system,prompt=prompt))
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            cached = db.execute('SELECT * FROM embedded_requests WHERE request_id=?', (request_id,)).fetchone()
            if cached:
                if cached['binding'] != binding or cached['owner_id'] != self.owner_id:
                    raise PlatformExecutionError('request_conflict')
            elif observe_only:
                raise PlatformExecutionError('outcome_unknown')
            else:
                thread_id, run_id = str(uuid4()), str(uuid4())
                directory = self.root/'executions'/request_id
                db.execute('INSERT INTO embedded_requests (request_id,owner_id,binding,thread_id,run_id,state,directory) VALUES (?,?,?,?,?,?,?)',
                    (request_id,self.owner_id,binding,thread_id,run_id,'submitting',str(directory)))
        row = self.snapshot(request_id)
        if cached and row['state'] in {'success','failed','cancelled'}:
            return self._restore(row,current)
        process = None
        directory = Path(row['directory'])
        deadline = time.monotonic()+self.timeout
        try:
            self._current(request_id,current)
            if not cached:
                key = self.credential()
                if not isinstance(key,str) or not key.strip():
                    self._update(request_id,state='failed',reason='model_key_missing')
                    raise PlatformExecutionError('model_key_missing')
                directory.mkdir(parents=True,exist_ok=False)
                packet = dict(binding=binding, owner_id=self.owner_id, thread_id=row['thread_id'],
                    execution_id=row['run_id'],model_name=self.model_name,base_url=self.base_url,
                    system=system,prompt=prompt)
                packet_path = directory/'input.json'
                packet_path.write_text(json.dumps(packet,ensure_ascii=False),encoding='utf8')
                self._current(request_id,current)
                env = {**os.environ,'VAA_EMBEDDED_API_KEY':key,'PYTHONIOENCODING':'utf-8'}
                # Reserve child registration under the same lock cancel uses.
                with self._lock:
                    if self.snapshot(request_id)['state'] == 'cancelled':
                        raise PlatformExecutionError('not_current')
                    process = subprocess.Popen([self.python,'-X','utf8',self.worker,str(packet_path)],
                        stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                        env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    self._children[request_id] = process
                self._update(request_id,state='running')
            while True:
                self._current(request_id,current)
                receipt_path = directory/'completion.json'
                if receipt_path.exists():
                    receipt = json.loads(_read(receipt_path,3*1024*1024))
                    if (receipt.get('schema_version') != 1 or receipt.get('binding') != binding
                            or receipt.get('thread_id') != row['thread_id']
                            or receipt.get('execution_id') != row['run_id']):
                        raise PlatformExecutionError('invalid_result')
                    if process is not None:
                        process.wait(timeout=3)
                        if process.returncode != 0:
                            raise PlatformExecutionError('outcome_unknown')
                    if receipt.get('state') != 'success':
                        code = receipt.get('reason')
                        if code not in {'model_auth_failed','model_balance_insufficient','model_rate_limited',
                                        'embedded_execution_failed','embedded_component_missing'}:
                            code = 'embedded_execution_failed'
                        self._update(request_id,state='failed',reason=code)
                        raise PlatformExecutionError(code)
                    text = receipt.get('result')
                    if not isinstance(text,str) or len(text.encode('utf8'))>2*1024*1024 or '\0' in text or not receipt.get('checkpoint_id'):
                        raise PlatformExecutionError('invalid_result')
                    presented = receipt.get('presented')
                    if not isinstance(presented,list) or not (text.strip() or presented):
                        raise PlatformExecutionError('invalid_result')
                    raw = _read(directory/'artifacts.zip',MAX_TOTAL_BYTES+1024*1024) if presented else b''
                    if presented and hashlib.sha256(raw).hexdigest() != receipt.get('archive_sha256'):
                        raise PlatformExecutionError('invalid_result')
                    handle = SimpleNamespace(request_id=request_id,thread_id=row['thread_id'],run_id=row['run_id'])
                    archive = SimpleNamespace(download_run_artifacts=lambda _:raw)
                    store = self.artifact_store or PlatformArtifactStore(self.root/'artifacts')
                    manifest = store.capture(request_id,self.owner_id,handle,
                        {'by_tool':{'present_files':presented},'produced_paths':presented,'matched_paths':presented},
                        archive,lambda:self._current(request_id,current))
                    metrics = {**receipt.get('metrics',{}),'model':self.model_name,'execution_platform':'deerflow_embedded'}
                    self._current(request_id,current)
                    self._update(request_id,state='success',result=text,reason=None,
                                 artifacts=json.dumps(manifest),metrics=json.dumps(metrics))
                    return self._restore(self.snapshot(request_id),current)
                if (process is not None and process.poll() is not None) or (cached and row['state'] == 'unknown'):
                    raise PlatformExecutionError('outcome_unknown')
                if time.monotonic()>=deadline:
                    raise PlatformExecutionError('outcome_unknown')
                time.sleep(.05)
        except PlatformExecutionError as exc:
            if exc.code == 'not_current':
                self.cancel(request_id)
            else:
                self._update(request_id,state='unknown' if exc.code == 'outcome_unknown' else 'failed',reason=exc.code)
            raise
        except Exception:
            self._update(request_id,state='unknown',reason='outcome_unknown')
            raise PlatformExecutionError('outcome_unknown') from None
        finally:
            if process is not None:
                self._stop(request_id)
                with self._lock:
                    self._children.pop(request_id,None)

    def close(self):
        with self._lock:
            identities = list(self._children)
        for identity in identities:
            self._stop(identity)
