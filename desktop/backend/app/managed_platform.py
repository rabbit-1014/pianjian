"""Lazy, pinned owned-platform connection; cold reads never require the cloud.

Privileged profile/config/acceptance are operator inputs. This component cannot
issue acceptance, extend permission, start cloud machines or redeploy services.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import socket
import sqlite3
import re
import shlex
from queue import Queue, Empty
import subprocess
from threading import RLock, Timer, Thread
import time
from uuid import UUID

try:
    from . import platform_runtime as runtime
    from .platform_deployment_probe import OwnedSshRunner, SshDeploymentProbe
    from .platform_executor import PlatformExecutionError
    from .platform_executor import PlatformExecutor
    from .deerflow_client import DeerFlowClient
except ImportError:
    import platform_runtime as runtime
    from platform_deployment_probe import OwnedSshRunner, SshDeploymentProbe
    from platform_executor import PlatformExecutionError
    from platform_executor import PlatformExecutor
    from deerflow_client import DeerFlowClient

_ENV_LOCK = RLock()
_PROFILE_FIELDS = frozenset(('schema_version','ssh_executable','host','user','port',
    'identity_file','known_hosts_file','host_key_fingerprint','authorized_until',
    'owned_thread_id','sandbox_id','platform_config','remote_base_url'))
# Fixed existing private deployment file, inherited from run-normal-t1 operator.
_TOKEN_SCRIPT = b'''import json, pathlib, stat
p=pathlib.Path('/srv/video-action-agent/state/private/.internal-auth-token')
s=p.lstat()
assert stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and not s.st_mode & 0o077
with p.open('rb') as f:
    raw=f.read(8193)
assert 0 < len(raw) <= 8192
token=raw.decode('utf-8').strip()
assert token and not any(ord(c)<33 or ord(c)==127 for c in token)
print(json.dumps({'token':token}))
'''

# Adapted from server/linux_ops.py ownership checks. Do not import that module:
# its top-level source_overrides loader is unnecessary for this narrow action.
# No shell, compose, create/up/build, config write, model, sandbox or cloud action.
_OWNED_SERVICES_SCRIPT = r'''
import datetime, hashlib, json, pathlib, re, subprocess
expected=EXPECTED
root=pathlib.Path('/srv/video-action-agent')
project='vaa-server-session'
services={'redis','frontend','gateway','nginx'}
fields={'id','name','project','service','deployment_id'}
def clock():
    return datetime.datetime.now(datetime.timezone.utc).timestamp()
def window():
    remaining=expected['authorized_until']-clock()
    if remaining<=0: raise ValueError('authorization expired')
    return remaining
def pairs(items):
    value={}
    for k,v in items:
        if k in value: raise ValueError('duplicate field')
        value[k]=v
    return value
def read(relative,limit=65536):
    raw=(root/relative).read_bytes()
    if len(raw)>limit: raise ValueError('oversize input')
    return raw
def parse(raw):
    return json.loads(raw,object_pairs_hook=pairs)
def static():
    window()
    if read('.vaa-owned').decode().strip()!=expected['release_commit']: raise ValueError('release drift')
    if hashlib.sha256(read('state/private/config.yaml',1048576)).hexdigest()!=expected['policy_sha256']: raise ValueError('policy drift')
    manifest=parse(read('ops/session-manifest.json'))
    if (type(manifest) is not dict or manifest.get('upstream_commit')!=expected['release_commit']
        or manifest.get('image_metadata_frozen') is not True): raise ValueError('manifest drift')
    if read('state/private/deployment-id').decode().strip()!=expected['deployment_id']: raise ValueError('deployment drift')
    record=parse(read('state/private/deployment-owner.json'))
    required={'project','deployment_id','attempt_started','containers','daemon_reconciliation_required'}
    if (type(record) is not dict or not required<=set(record)
        or set(record)-required-{'ownership_reconciliation_required'}
        or record['project']!=project or record['deployment_id']!=expected['deployment_id']
        or record['attempt_started'] is not True or record['daemon_reconciliation_required'] is not False
        or record.get('ownership_reconciliation_required',False) is not False): raise ValueError('ownership unavailable')
    rows=record['containers']
    if type(rows) is not list or len(rows)!=4: raise ValueError('incomplete record')
    for row in rows:
        if (type(row) is not dict or set(row)!=fields or row['project']!=project
            or row['deployment_id']!=expected['deployment_id'] or row['service'] not in services
            or not isinstance(row['id'],str) or re.fullmatch('[a-f0-9]{64}',row['id']) is None
            or not isinstance(row['name'],str) or re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,254}',row['name']) is None): raise ValueError('invalid identity')
    if (len({r['id'] for r in rows})!=4 or len({r['name'] for r in rows})!=4
        or {r['service'] for r in rows}!=services): raise ValueError('duplicate identity')
    return {r['id']:r for r in rows}
def command(args):
    result=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=min(5,window()),check=False)
    window()
    if result.returncode!=0 or len(result.stdout)>65536: raise ValueError('command unavailable')
    return result.stdout
fmt='{"id":{{json .Id}},"name":{{json .Name}},"labels":{{json .Config.Labels}},"running":{{json .State.Running}},"status":{{json .State.Status}}}'
def current(recorded):
    ids=command(['docker','ps','-aq','--no-trunc','--filter','label=com.docker.compose.project='+project]).decode().split()
    if len(ids)!=4 or len(set(ids))!=4 or set(ids)!=set(recorded): raise ValueError('project set drift')
    stopped=[]
    for identity in ids:
        value=parse(command(['docker','inspect','--format',fmt,identity]))
        if type(value) is not dict or set(value)!={'id','name','labels','running','status'}: raise ValueError('inspect malformed')
        labels=value['labels']
        if type(labels) is not dict or not isinstance(value['name'],str): raise ValueError('labels malformed')
        row=dict(id=value['id'],name=value['name'].lstrip('/'),project=labels.get('com.docker.compose.project'),
            service=labels.get('com.docker.compose.service'),deployment_id=labels.get('io.videoactionagent.deployment'))
        if row!=recorded[identity]: raise ValueError('identity drift')
        if value['running'] is True and value['status']=='running': pass
        elif value['running'] is False and value['status']=='exited': stopped.append(identity)
        else: raise ValueError('container state unavailable')
    return stopped
recorded=static()
stopped=current(recorded) # validate EVERY current identity before FIRST mutation
for service in ('redis','frontend','gateway','nginx'):
    identity=next(k for k,v in recorded.items() if v['service']==service)
    if identity not in stopped: continue
    if static()!=recorded: raise ValueError('ownership changed')
    remaining=current(recorded)
    if identity in remaining: command(['docker','start',identity])
if static()!=recorded or current(recorded): raise ValueError('not running')
print(json.dumps(dict(status='owned_services_running',container_ids=sorted(recorded))))
'''


def build_owned_services_script(expected_deployment, authorized_until):
    """Fixed bounded operator program; returns bytes only, never executes them."""
    value={k:expected_deployment[k] for k in ('release_commit','policy_sha256','deployment_id')}
    value['authorized_until']=runtime._timestamp(authorized_until.isoformat()).timestamp()
    return _OWNED_SERVICES_SCRIPT.replace('expected=EXPECTED',
        'expected=json.loads('+repr(json.dumps(value,allow_nan=False))+')',1).encode('utf-8')


class _WorkspaceJob:
    """One foreground SSH/docker-exec pipe; never signals the shared gateway."""
    def __init__(self, process):
        self.process=process
        self._lines=Queue(maxsize=3)
        def read():
            try:
                for _ in range(3):
                    raw=process.stdout.readline(65537)
                    if not raw: break
                    if len(raw)>65536: raise ValueError
                    self._lines.put(json.loads(raw,object_pairs_hook=runtime._pairs))
            except Exception:
                self._lines.put(None)
        # This only drains a local child pipe; the remote SDK stays foreground.
        self._reader=Thread(target=read,daemon=True); self._reader.start()

    def read_ready(self, timeout):
        try: return self._lines.get(timeout=max(.001,timeout))
        except Empty: raise runtime.PlatformRuntimeError('platform_workspace_unavailable') from None

    def is_alive(self):
        return self.process.poll() is None

    def stop(self):
        try:
            self.process.stdin.write(b'stop\n'); self.process.stdin.flush()
        except (OSError,ValueError): pass
        finally:
            try: self.process.stdin.close()
            except (OSError,ValueError): pass

    def wait(self, timeout):
        deadline=time.monotonic()+timeout
        self.process.wait(timeout=timeout)
        while time.monotonic()<deadline:
            value=self.read_ready(max(.001,deadline-time.monotonic()))
            if type(value) is dict and value.get('status')=='workspace_closed':
                return value
            if type(value) is not dict or value.get('status')!='workspace_ready':
                break
        raise runtime.PlatformRuntimeError('platform_workspace_cleanup_unavailable')


class _OfflineCancelClient:
    """No transport capability: only lets native cancel persist its local fence."""
    def __init__(self, owner):
        self._owner = owner

    def cancel_run(self, handle):
        raise PlatformExecutionError('platform_connection_unavailable')


class ManagedPlatform:
    """Executor-compatible facade with explicit static metadata and lazy I/O.

    Construct and status/snapshot are offline. readiness is a fresh admission
    check; complete also checks it, so callers cannot accidentally bypass it.
    Existing observe_only operations retain PlatformExecutor's no-replay rule.
    run/popen/connect/now/transport exist for local injection tests only.
    """
    def __init__(self, config_path, connection_profile_path, *, expected_owner,
                 journal_path, run=None, popen=None, connect=None, now=None,
                 transport=None, workspace_lease_factory=None):
        self.owner_id = runtime._text(expected_owner)
        self.model_name = 'deepseek-v4-pro'
        self.policy_sha256 = None
        self._config_path, self._profile_path = Path(config_path), Path(connection_profile_path)
        self._journal = Path(journal_path)
        self._run, self._popen = run or subprocess.run, popen or subprocess.Popen
        self._connect = connect or socket.create_connection
        self._now, self._transport = now, transport
        self._lock = RLock()
        self._process = self._timer = self._executor = None
        self._workspace=self._workspace_job=self._workspace_id=self._workspace_gateway=None
        self._workspace_lease_factory=workspace_lease_factory
        self._store = None
        self._metrics = {'model': self.model_name}
        self._ready, self._error = False, 'platform_not_checked'
        self._profile = self._value = None
        try:
            self._validate()
        except Exception as exc:
            self._error = self._code(exc)

    def _clock(self):
        return runtime._clock(self._now)

    def _validate(self):
        try:
            value = runtime._config(self._config_path, self.owner_id)
            if value['schema_version'] != 2 or value['readiness_cache_seconds'] != 0 or value['base_url'] != 'http://127.0.0.1:8862':
                raise ValueError
            accepted = runtime._acceptance(value, self._now)
        except Exception:
            raise runtime.PlatformRuntimeError('platform_config_invalid') from None
        # Static metadata survives unavailable connection profile, for cold use.
        self.policy_sha256 = value['policy_sha256']
        try:
            profile = runtime._json(runtime._read(self._profile_path), _PROFILE_FIELDS)
            target = runtime._text(profile['platform_config'],4096)
            if not Path(target).is_absolute() or Path(target).resolve() != self._config_path.resolve():
                raise ValueError
            if profile['host_key_fingerprint'] != accepted['host_key_fingerprint']:
                raise ValueError
            until = runtime._timestamp(profile['authorized_until'])
            if not self._clock() < until:
                raise runtime.PlatformRuntimeError('platform_authorization_expired')
            runner = OwnedSshRunner(**{k:profile[k] for k in ('ssh_executable','host','user','port','identity_file','known_hosts_file','host_key_fingerprint')},
                authorized_until=until,run=self._run,now=self._now)
            SshDeploymentProbe(runner,owned_thread_id=profile['owned_thread_id'],sandbox_id=profile['sandbox_id'],remote_base_url=profile['remote_base_url'],now=self._now)
            # Remote native service is deliberately fixed to a loopback endpoint.
            if profile['remote_base_url'] != 'http://127.0.0.1:8862':
                raise ValueError
        except runtime.PlatformRuntimeError:
            raise
        except Exception:
            raise runtime.PlatformRuntimeError('platform_connection_profile_invalid') from None
        if self._profile is not None and (profile != self._profile or value != self._value):
            # Configuration mutation requires a new local service instance.
            raise runtime.PlatformRuntimeError('platform_configuration_changed')
        self._profile, self._value, self._runner = profile, value, runner

    @staticmethod
    def _code(exc):
        # Never expose subprocess stderr, argv, scripts, credentials or raw error.
        if isinstance(exc,runtime.PlatformRuntimeError):
            return exc.code
        return 'platform_connection_unavailable'

    @property
    def artifact_store(self):
        return self._store

    @artifact_store.setter
    def artifact_store(self, value):
        self._store = value
        if self._executor is not None:
            self._executor.artifact_store = value

    @property
    def last_call_metrics(self):
        return self._executor.last_call_metrics if self._executor is not None else self._metrics

    def status(self):
        # No profile I/O, SSH or network. A cached ready flag never grants work.
        if self._profile and self._clock() >= runtime._timestamp(self._profile['authorized_until']):
            return dict(configured=True,ready=False,error_code='platform_authorization_expired')
        return dict(configured=True,ready=self._ready,error_code=self._error)

    def scope_current(self):
        """Cheap local scope gate for publication/poll fences, never an SSH check.

        Reuses strict bounded file/pin/deadline validation without the network
        mutex. It cannot set readiness true or replace a fresh dispatch proof.
        """
        try:
            self._validate()
            if self._workspace_job is not None and self._workspace_job.process.poll() is not None:
                raise runtime.PlatformRuntimeError('platform_workspace_unavailable')
            return True
        except Exception as exc:
            self._ready,self._error=False,self._code(exc)
            return False

    def snapshot(self, request_id):
        try:
            if str(UUID(request_id)) != request_id:
                raise ValueError
        except (ValueError,TypeError,AttributeError):
            raise PlatformExecutionError('invalid_input') from None
        if not self._journal.is_file():
            return None
        # URI read-only mode cannot create/migrate the journal during a GET.
        with closing(sqlite3.connect(self._journal.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)) as db:
            db.row_factory=sqlite3.Row
            row=db.execute('SELECT * FROM platform_requests WHERE request_id=?',(request_id,)).fetchone()
        if row is None:
            return None
        if row['owner_id'] != self.owner_id:
            raise PlatformExecutionError('owner_mismatch')
        result=dict(row)
        result['metrics']=json.loads(result.get('metrics') or '{}')
        result['artifacts']=json.loads(result.get('artifacts') or '{}')
        return result

    def _tunnel(self):
        if self._process is not None:
            if self._process.poll() is None:
                return
            self._stop()
        p=self._profile
        # The fixed remote lifetime command also closes the forwarding session
        # after parent-process loss. It uses a numeric UTC cutoff, no user shell
        # text; local timer enforces the local clock while this process is alive.
        cutoff=int(runtime._timestamp(p['authorized_until']).timestamp())
        lifetime="'import time; time.sleep(max(0,"+str(cutoff)+"-time.time()))'"
        args=[p['ssh_executable'],'-F','none','-T','-o','StrictHostKeyChecking=yes',
            '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','IdentityAgent=none',
            '-o','PasswordAuthentication=no','-o','KbdInteractiveAuthentication=no',
            '-o','ExitOnForwardFailure=yes','-o','ConnectTimeout=5','-o','ConnectionAttempts=1',
            '-o','ServerAliveInterval=5','-o','ServerAliveCountMax=2',
            '-o','GlobalKnownHostsFile=NUL' if os.name=='nt' else 'GlobalKnownHostsFile=/dev/null',
            '-o','UserKnownHostsFile='+p['known_hosts_file'],'-i',p['identity_file'],'-p',str(p['port']),
            '-L','127.0.0.1:8862:127.0.0.1:8862',p['user']+'@'+p['host'],'python3','-c',lifetime]
        self._process=self._popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        remaining=(runtime._timestamp(p['authorized_until'])-self._clock()).total_seconds()
        self._timer=Timer(max(0,remaining),self._expire); self._timer.daemon=True; self._timer.start()
        deadline=time.monotonic()+min(5,remaining)
        while time.monotonic()<deadline:
            if self._process.poll() is not None:
                raise runtime.PlatformRuntimeError('platform_tunnel_unavailable')
            try:
                connection=self._connect(('127.0.0.1',8862),timeout=.2)
                connection.close()
                return
            except OSError:
                time.sleep(.05)
        raise runtime.PlatformRuntimeError('platform_tunnel_unavailable')

    @contextmanager
    def _token_env(self, token):
        # Runtime consumes an env var; scope it to this private local process,
        # restore prior state even on failure, and serialize runtime env access.
        name=self._value['internal_token_env']
        with _ENV_LOCK:
            old=os.environ.get(name)
            os.environ[name]=token
            try:
                yield
            finally:
                if old is None: os.environ.pop(name,None)
                else: os.environ[name]=old

    def readiness(self):
        return self._connection(require_ready=True)

    def _ensure_owned_services(self):
        # Authorization/pin were checked before this point and runner rechecks
        # both before network I/O. Only new-dispatch readiness starts services;
        # reads, cancellation and known-run observation do not start them.
        accepted=runtime._acceptance(self._value,self._now)
        result=self._runner(build_owned_services_script(accepted,
            runtime._timestamp(self._profile['authorized_until'])))
        if (type(result) is not dict or set(result)!={'status','container_ids'}
            or result['status']!='owned_services_running' or type(result['container_ids']) is not list
            or len(result['container_ids'])!=4
            or any(not isinstance(i,str) or re.fullmatch('[a-f0-9]{64}',i) is None for i in result['container_ids'])
            or len(set(result['container_ids']))!=4):
            raise runtime.PlatformRuntimeError('platform_owned_services_unavailable')
        self._runner._validate()

    def _discover_workspace(self):
        accepted=runtime._acceptance(self._value,self._now)
        payload=dict(owner_id=self.owner_id,thread_id=self._profile['owned_thread_id'],
            deployment_id=accepted['deployment_id'],release_commit=accepted['release_commit'],
            policy_sha256=accepted['policy_sha256'])
        source=r'''
import json,pathlib,subprocess
p=PAYLOAD
def command(args):
    r=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5,check=False)
    if r.returncode!=0 or len(r.stdout)>65536:raise ValueError('inspection unavailable')
    return r.stdout
root=pathlib.Path('/srv/video-action-agent')
import hashlib
if (root/'.vaa-owned').read_text().strip()!=p['release_commit']:raise ValueError('release drift')
if hashlib.sha256((root/'state/private/config.yaml').read_bytes()).hexdigest()!=p['policy_sha256']:raise ValueError('policy drift')
owner=json.loads((root/'state/private/deployment-owner.json').read_bytes())
ids=command(['docker','ps','-q','--no-trunc','--filter','label=com.docker.compose.project=vaa-server-session','--filter','label=com.docker.compose.service=gateway','--filter','label=io.videoactionagent.deployment='+p['deployment_id']]).decode().split()
if len(ids)!=1:raise ValueError('unique owned gateway required')
gateway=ids[0]
recorded=[r for r in owner['containers'] if r['id']==gateway and r['service']=='gateway' and r['project']=='vaa-server-session' and r['deployment_id']==p['deployment_id']]
if len(recorded)!=1:raise ValueError('gateway identity drift')
ids=command(['docker','ps','-aq','--no-trunc','--filter','label=deerflow.role=sandbox']).decode().split()
if len(ids)>32:raise ValueError('ambiguous inventory')
matches=[]
fmt='{"labels":{{json .Config.Labels}},"mounts":{{json .Mounts}},"running":{{json .State.Running}}}'
for identity in ids:
    value=json.loads(command(['docker','inspect','--format',fmt,identity]))
    mounts=value['mounts']
    scoped=[m for m in mounts if (m['Destination']=='/mnt/user-data' or m['Destination'].startswith('/mnt/user-data/')) and p['owner_id'] in m['Source'].split('/') and p['thread_id'] in m['Source'].split('/')]
    if not scoped:continue
    labels=value['labels']
    if labels.get('deerflow.role')!='sandbox' or not labels.get('deerflow.sandbox_id') or value['running'] is not True:raise ValueError('same-scope resource unavailable')
    matches.append(labels['deerflow.sandbox_id'])
if len(matches)>1:raise ValueError('ambiguous same-scope resource')
print(json.dumps(dict(gateway_id=gateway,sandbox_id=matches[0] if matches else None)))
'''
        script=source.replace('p=PAYLOAD','p=json.loads('+repr(json.dumps(payload))+')',1).encode()
        result=self._runner(script)
        if (type(result) is not dict or set(result)!={'gateway_id','sandbox_id'}
            or not isinstance(result['gateway_id'],str) or re.fullmatch('[a-f0-9]{64}',result['gateway_id']) is None
            or result['sandbox_id'] is not None and (not isinstance(result['sandbox_id'],str) or re.fullmatch('[A-Za-z0-9_-]{1,128}',result['sandbox_id']) is None)):
            raise runtime.PlatformRuntimeError('platform_workspace_unavailable')
        return result

    def _start_workspace_job(self, script):
        self._runner._validate()
        found=self._discover_workspace()
        if found['sandbox_id'] is not None:
            raise runtime.PlatformRuntimeError('platform_workspace_scope_occupied')
        gateway=found['gateway_id']
        p=self._profile
        remote=['docker','exec','-i','-w','/app/backend',gateway,
            '/app/backend/.venv/bin/python','-u','-B','-c',script.decode('utf-8')]
        args=[p['ssh_executable'],'-F','none','-T','-o','StrictHostKeyChecking=yes',
            '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','IdentityAgent=none',
            '-o','PasswordAuthentication=no','-o','KbdInteractiveAuthentication=no',
            '-o','ClearAllForwardings=yes','-o','ConnectTimeout=5','-o','ConnectionAttempts=1',
            '-o','ServerAliveInterval=5','-o','ServerAliveCountMax=2',
            '-o','GlobalKnownHostsFile=NUL' if os.name=='nt' else 'GlobalKnownHostsFile=/dev/null',
            '-o','UserKnownHostsFile='+p['known_hosts_file'],'-i',p['identity_file'],'-p',str(p['port']),
            p['user']+'@'+p['host'],' '.join(shlex.quote(arg) for arg in remote)]
        process=self._popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self._workspace_job=_WorkspaceJob(process)
        return self._workspace_job

    def _ensure_workspace(self):
        if self._workspace is not None:
            if self._workspace_job is not None and self._workspace_job.process.poll() is not None:
                raise runtime.PlatformRuntimeError('platform_workspace_unavailable')
            # Native lease's idempotent start rechecks cutoff/process/status;
            # a closed or cleanup-unknown lease must never revive cached ready.
            self._workspace_id=self._workspace.start()
            return self._workspace_id
        found=self._discover_workspace()
        if found['sandbox_id'] is not None:
            # Borrow current same-scope evidence only; never adopt/shutdown a
            # native resource held by Root or another foreground SDK process.
            return found['sandbox_id']
        factory=self._workspace_lease_factory
        if factory is None:
            try: from .native_workspace import OwnedNativeWorkspaceLease
            except ImportError: from native_workspace import OwnedNativeWorkspaceLease
            factory=OwnedNativeWorkspaceLease
        accepted=runtime._acceptance(self._value,self._now)
        names=('owner_id','model_name','policy_sha256','release_commit','deployment_id','host_key_fingerprint')
        expected={name:accepted[name] for name in names}
        verified={name:self._value[name] for name in names[:4]}
        verified.update(deployment_id=accepted['deployment_id'],host_key_fingerprint=self._profile['host_key_fingerprint'])
        self._workspace=factory(self._start_workspace_job,owner_id=self.owner_id,
            thread_id=self._profile['owned_thread_id'],expected_identity=expected,
            verified_identity=verified,authorized_until=runtime._timestamp(self._profile['authorized_until']),now=self._now)
        self._workspace_id=self._workspace.start()
        return self._workspace_id

    def _connection(self, *, require_ready):
        with self._lock:
            try:
                self._validate()
                if require_ready:
                    try:
                        self._ensure_owned_services()
                    except Exception:
                        raise runtime.PlatformRuntimeError('platform_owned_services_unavailable') from None
                self._tunnel()
                captured=self._runner(_TOKEN_SCRIPT)
                if type(captured) is not dict or set(captured)!={'token'}:
                    raise ValueError
                token=runtime._text(captured['token'],8192)
                sandbox_id=self._profile['sandbox_id']
                if require_ready:
                    try: sandbox_id=self._ensure_workspace()
                    except Exception:
                        raise runtime.PlatformRuntimeError('platform_workspace_unavailable') from None
                probe=SshDeploymentProbe(self._runner,owned_thread_id=self._profile['owned_thread_id'],
                    sandbox_id=sandbox_id,remote_base_url=self._profile['remote_base_url'],
                    transport=self._transport,now=self._now)
                if require_ready:
                    with self._token_env(token):
                        executor,_ = runtime.load_platform_runtime(self._config_path,expected_owner=self.owner_id,
                            journal_path=self._journal,now=self._now,deployment_probe=probe)
                else:
                    client=DeerFlowClient(self._value['base_url'],token,self.owner_id,transport=self._transport)
                    executor=PlatformExecutor(self._journal,client,owner_id=self.owner_id,
                        model_name=self.model_name,policy_sha256=self.policy_sha256)
                self._runner._validate()
                executor.artifact_store=self._store
                self._executor=executor
                self._ready,self._error=require_ready,None if require_ready else 'platform_not_checked'
                return True
            except Exception as exc:
                self._ready,self._error=False,self._code(exc)
                self._stop()
                return False

    def complete(self, **kwargs):
        observe=kwargs.get('observe_only') is True
        if observe:
            row=self.snapshot(kwargs.get('request_id'))
            if row is None:
                raise PlatformExecutionError('request_not_found')
        with self._lock:
            if not (self._connection(require_ready=False) if observe else self.readiness()):
                raise PlatformExecutionError(self._error)
            executor=self._executor
        return executor.complete(**kwargs)

    def cancel(self, request_id):
        if self.snapshot(request_id) is None:
            raise PlatformExecutionError('request_not_found')
        # Persist the native sticky cancellation BEFORE waiting on the network
        # mutex or doing any SSH. The inert client guarantees zero external I/O.
        # Policy is irrelevant to cancel; an internal zero sentinel permits
        # revocation even when the current privileged config is unreadable. This
        # executor is never exposed/bound to the product or used for complete.
        local=PlatformExecutor(self._journal,_OfflineCancelClient(self.owner_id),
            owner_id=self.owner_id,model_name=self.model_name,
            policy_sha256=self.policy_sha256 or '0'*64)
        local.cancel(request_id)
        with self._lock:
            if not self._connection(require_ready=False):
                return self.snapshot(request_id)
            executor=self._executor
        return executor.cancel(request_id)

    def reconcile_cancel(self, request_id):
        row=self.snapshot(request_id)
        if row is None or row['state'] != 'cancelled':
            raise PlatformExecutionError('invalid_input')
        with self._lock:
            if not self._connection(require_ready=False):
                return self.snapshot(request_id)
            executor=self._executor
        executor.reconcile_cancel(request_id)
        # Return only the local sticky state, never remote terminal success.
        return self.snapshot(request_id)

    def _expire(self):
        # Permission cutoff must not wait for the dispatch/network lock.
        cleaned=self._stop()
        self._ready,self._error=False,'platform_authorization_expired' if cleaned else 'platform_workspace_cleanup_unavailable'

    def _stop(self):
        cleaned=True
        if self._workspace is not None:
            workspace=self._workspace
            try:
                workspace.close()
                self._workspace=self._workspace_id=self._workspace_job=None
            except Exception:
                cleaned=False
                self._ready,self._error=False,'platform_workspace_cleanup_unavailable'
        if self._timer is not None:
            self._timer.cancel(); self._timer=None
        process,self._process=self._process,None
        if process is not None:
            try:
                process.terminate(); process.wait(timeout=2)
            except Exception:
                try: process.kill(); process.wait(timeout=2)
                except Exception: pass
        return cleaned

    def close(self):
        with self._lock:
            cleaned=self._stop()
            self._ready,self._error=False,'platform_connection_closed' if cleaned else 'platform_workspace_cleanup_unavailable'
