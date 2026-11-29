"""Explicit bounded foreground native AIO lease; never part of read-only probes."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import re
from uuid import UUID
try:
    from .platform_deployment_probe import ProbeError, _clock, _IDENTITY
except ImportError:
    from platform_deployment_probe import ProbeError, _clock, _IDENTITY

@contextmanager
def native_workspace_admission(provider_factory, *, owner_id, thread_id,
        expected_identity, verified_identity, authorized_until, now=None):
    """Explicit bounded lifecycle, separate from every read-only probe.

    Must run in a dedicated foreground operator scope after the caller verifies
    current deployment, policy/profile and owner authorization. Factory supplies
    the ordinary native provider, e.g. get_sandbox_provider in that dedicated
    process. Never pass a shared live Gateway singleton: finally shuts down the
    owned provider. No cleanup hooks are disabled; no daemon is created.

    The returned native id remains usable only while this context/provider lives.
    Subsequent checks and product operations must occur inside that lifetime.
    The caller bounds its whole foreground operation by authorized_until; this
    context checks it before/after acquire and before normal exit, but cannot
    interrupt arbitrary caller code. Root's SSH/process timeout is still needed.
    """
    try:
        if (set(expected_identity)!=set(_IDENTITY) or set(verified_identity)!=set(_IDENTITY)
                or dict(expected_identity)!=dict(verified_identity)
                or owner_id!=expected_identity['owner_id']
                or str(UUID(thread_id))!=thread_id
                or expected_identity['model_name']!='deepseek-v4-pro'
                or expected_identity['release_commit']!='345f08be00c8a9495079b732a39b46aa9af1584e'
                or not re.fullmatch('[0-9a-f]{64}',expected_identity['policy_sha256'])
                or authorized_until.tzinfo is None or not _clock(now)<authorized_until):
            raise ValueError
        for value in expected_identity.values():
            if not isinstance(value,str) or not value.strip() or any(ord(c)<32 for c in value):
                raise ValueError
    except Exception:
        raise ProbeError('workspace_admission_identity_invalid') from None
    provider=None
    try:
        try:
            provider=provider_factory()
            sid=provider.acquire(thread_id,user_id=owner_id)
            if (not isinstance(sid,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',sid)
                    or not _clock(now)<authorized_until):
                raise ValueError
        except Exception:
            raise ProbeError('workspace_admission_failed') from None
        yield sid
        if not _clock(now)<authorized_until:
            raise ProbeError('workspace_admission_window_expired')
    finally:
        if provider is not None:
            try:
                provider.shutdown()
            except Exception:
                # Cleanup failure is material: never claim the owned resource is
                # stopped or the lifecycle completed when native shutdown fails.
                raise ProbeError('workspace_admission_cleanup_failed') from None

def _validate_scope(kwargs):
    """Exercise exactly the admission guard without initializing any provider."""
    class GuardPassed(Exception): pass
    def sentinel(): raise GuardPassed
    try:
        with native_workspace_admission(sentinel,**kwargs): pass
    except ProbeError as exc:
        if exc.code!='workspace_admission_failed': raise


def build_native_workspace_script(*,owner_id,thread_id,expected_identity,
        verified_identity,authorized_until,now=None):
    """Native Gateway interpreter source, held by an existing foreground job.

    No adapter package install is needed remotely. Caller invokes python -u -B -c
    with these source bytes and keeps stdin open; stop newline or EOF cleans up.
    """
    import inspect
    kwargs=dict(owner_id=owner_id,thread_id=thread_id,expected_identity=expected_identity,
        verified_identity=verified_identity,authorized_until=authorized_until,now=now)
    _validate_scope(kwargs)
    payload={k:v for k,v in kwargs.items() if k not in ('now','authorized_until')}
    payload['authorized_until']=authorized_until.astimezone(timezone.utc).isoformat()
    prefix='''from contextlib import contextmanager
from datetime import datetime,timezone
import contextlib,hashlib,io,json,logging,os,re,select,signal,subprocess,sys,time
from uuid import UUID
logging.disable(logging.CRITICAL)
class ProbeError(Exception):
    def __init__(self,code):self.code=code;super().__init__(code)
def _clock(now):return now() if now else datetime.now(timezone.utc)
'''
    source=prefix+'\n_IDENTITY='+repr(_IDENTITY)+'\n'+inspect.getsource(native_workspace_admission)
    source+='\np=json.loads('+repr(json.dumps(payload,allow_nan=False))+')\n'
    source+=r'''
p['authorized_until']=datetime.fromisoformat(p['authorized_until'])
sid=None
cleaned=False
def finish_signal(signum,frame):raise SystemExit(0)
def signals():
    for sig in (signal.SIGTERM,signal.SIGHUP,signal.SIGINT,signal.SIGALRM):signal.signal(sig,finish_signal)
signals()
# Absolute authorization also interrupts initialization/acquire before stdin can
# be read. The native Provider does not replace SIGALRM. Cleanup stays native.
remaining=(p['authorized_until']-_clock(None)).total_seconds()
if remaining<=0:raise SystemExit(1)
signal.setitimer(signal.ITIMER_REAL,remaining)
def factory():
    with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
        from deerflow.config import get_app_config
        from deerflow.sandbox.sandbox_provider import get_sandbox_provider
        cfg=get_app_config()
        if hashlib.sha256(type(cfg).resolve_config_path().read_bytes()).hexdigest()!=p['expected_identity']['policy_sha256']:
            raise ValueError('installed policy changed')
        if p['expected_identity']['model_name'] not in [m.name for m in cfg.models]:
            raise ValueError('configured model missing')
        provider=get_sandbox_provider()
        # Provider installs native handlers in its constructor. Restore the
        # foreground context's finally-based termination after initialization.
        signals()
        if (type(provider).__module__!='deerflow.community.aio_sandbox.aio_sandbox_provider'
            or type(provider).__name__!='AioSandboxProvider'
            or provider._config['network']['mode']!='isolated'
            or provider._config.get('provisioner_url')):
            provider.shutdown()
            raise ValueError('expected native isolated AIO provider')
        return provider
try:
    # Silence SDK acquisition logs; only two structured handshake lines escape.
    with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
        lease=native_workspace_admission(factory,**p)
        sid=lease.__enter__()
    try:
        print(json.dumps(dict(schema_version=1,status='workspace_ready',owner_id=p['owner_id'],thread_id=p['thread_id'],
            sandbox_id=sid,process_id=os.getpid(),authorized_until=p['authorized_until'].isoformat())),flush=True)
        while _clock(None)<p['authorized_until']:
            readable,_,_=select.select([sys.stdin],[],[],min(1,max(0,(p['authorized_until']-_clock(None)).total_seconds())))
            if readable:
                line=sys.stdin.readline()
                if line=='' or line.strip()=='stop':break
    finally:
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            try:lease.__exit__(None,None,None)
            except ProbeError as exc:
                if exc.code!='workspace_admission_window_expired':raise
        # Native shutdown catches individual destroy failures and can return
        # normally with a still-running resource. Observe this exact owned id
        # independently before signing a closed receipt (includes its proxy).
        final=subprocess.run(['docker','ps','-q','--filter','label=deerflow.sandbox_id='+sid],
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=10,check=False)
        if final.returncode or len(final.stdout)>65536 or final.stdout.strip():
            raise ValueError('owned native workspace terminal state unverified')
        cleaned=True
except SystemExit:
    if not cleaned:print(json.dumps(dict(status='workspace_failed')),flush=True)
except BaseException:
    print(json.dumps(dict(status='workspace_failed')),flush=True)
finally:
    signal.setitimer(signal.ITIMER_REAL,0)
    if cleaned:
        print(json.dumps(dict(status='workspace_closed',sandbox_id=sid)),flush=True)
'''
    return source.encode('utf-8')


class OwnedNativeWorkspaceLease:
    """Owns one explicitly authorized foreground job, with native cleanup.

    start_job(script_bytes)->job; job.read_ready(timeout)->dict,
    job.stop() sends stop/EOF, job.wait(timeout)->workspace_closed dict.
    No SSH/process command is executed by this class except via that owned seam.
    """
    def __init__(self,start_job,*,owner_id,thread_id,expected_identity,verified_identity,authorized_until,now=None):
        self._kwargs=dict(owner_id=owner_id,thread_id=thread_id,expected_identity=dict(expected_identity),
            verified_identity=dict(verified_identity),authorized_until=authorized_until,now=now)
        _validate_scope(self._kwargs)
        self._start_job=start_job
        self._job=None
        self.sandbox_id=None
        self.status='new'

    def start(self):
        if self.status=='ready':
            alive=getattr(self._job,'is_alive',None)
            if not _clock(self._kwargs['now'])<self._kwargs['authorized_until'] or callable(alive) and not alive():
                self.close()
                raise ProbeError('workspace_lease_window_or_process_ended')
            return self.sandbox_id
        if self.status!='new':raise ProbeError('workspace_lease_closed')
        try:
            script=build_native_workspace_script(**self._kwargs)
            self._job=self._start_job(script)
            timeout=min(120,(self._kwargs['authorized_until']-_clock(self._kwargs['now'])).total_seconds())
            if timeout<=0:raise ValueError
            ready=self._job.read_ready(timeout=timeout)
            expected={'schema_version','status','owner_id','thread_id','sandbox_id','process_id','authorized_until'}
            if (type(ready) is not dict or set(ready)!=expected or type(ready['schema_version']) is not int
                or ready['schema_version']!=1 or ready['status']!='workspace_ready'
                or ready['owner_id']!=self._kwargs['owner_id'] or ready['thread_id']!=self._kwargs['thread_id']
                or not isinstance(ready['sandbox_id'],str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',ready['sandbox_id'])
                or type(ready['process_id']) is not int or ready['process_id']<=0
                or ready['authorized_until']!=self._kwargs['authorized_until'].astimezone(timezone.utc).isoformat()
                or not _clock(self._kwargs['now'])<self._kwargs['authorized_until']):raise ValueError
            self.sandbox_id=ready['sandbox_id']
            self.status='ready'
            return self.sandbox_id
        except Exception:
            self.close()
            raise ProbeError('workspace_lease_start_failed') from None

    def close(self):
        if self.status=='closed':return
        try:
            if self._job is not None:
                self._job.stop()
                closed=self._job.wait(timeout=30)
                if (type(closed) is not dict or set(closed)!={'status','sandbox_id'}
                    or closed['status']!='workspace_closed'
                    or self.sandbox_id is not None and closed['sandbox_id']!=self.sandbox_id):raise ValueError
            self.status='closed'
        except Exception:
            self.status='cleanup_unknown'
            raise ProbeError('workspace_lease_cleanup_unknown') from None

    def __enter__(self):self.start();return self
    def __exit__(self,*args):self.close()
