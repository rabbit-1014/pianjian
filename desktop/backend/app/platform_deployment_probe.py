"""Prepared, read-only deployment inspection. Nothing runs until explicitly called.

No model, sandbox commands, upload, create, startup, credential discovery or cloud
control. Keys are handed to OpenSSH by filename; their contents are never read.
The caller supplies an authorized time window and a verified public host key.
"""
import base64
from datetime import datetime, timezone, timedelta
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
from uuid import UUID

try:
    from .deerflow_client import DeerFlowClient, ClientError
except ImportError:
    from deerflow_client import DeerFlowClient, ClientError


class ProbeError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


_IDENTITY = ('owner_id','model_name','policy_sha256','release_commit','deployment_id','host_key_fingerprint')
_CHECKS = {'ready_endpoint','owner_routes','tool_allowlist','sandbox_isolation'}
_FIELDS = {'schema_version','status','observed_at','checks','thread_identity'} | set(_IDENTITY)


def _clock(now):
    value = now() if now else datetime.now(timezone.utc)
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ProbeError('probe_clock_invalid')
    return value


def _parse(raw):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError
            out[key] = value
        return out
    if not isinstance(raw, bytes) or len(raw) > 65536:
        raise ValueError
    return json.loads(raw, object_pairs_hook=pairs)


class OwnedSshRunner:
    """Dedicated OpenSSH runner; accepts only a prepared Python stdin script.

    Does not reuse arbitrary SSH configuration or user-wide ProxyCommand. Explicit
    host/port/key/known_hosts are required. `run` is subprocess.run-compatible for
    offline tests. Public known_hosts is read, private IdentityFile is not read.
    """
    def __init__(self, *, ssh_executable, host, user, port, identity_file,
                 known_hosts_file, host_key_fingerprint, authorized_until,
                 run=subprocess.run, now=None):
        self.executable = Path(ssh_executable)
        self.host, self.user, self.port = host, user, port
        self.identity, self.hosts = Path(identity_file), Path(known_hosts_file)
        self.fingerprint, self.until = host_key_fingerprint, authorized_until
        self._run, self._now = run, now
        self._validate()

    def _validate(self):
        try:
            # Explicit literal IP or hostname, never SSH options/shell fragments.
            if (not isinstance(self.host,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}',self.host)
                    or not isinstance(self.user,str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_-]{0,63}',self.user)
                    or type(self.port) is not int or not 1 <= self.port <= 65535
                    or not self.executable.is_absolute() or not self.identity.is_absolute()
                    or not self.hosts.is_absolute() or not self.identity.is_file()
                    or not self.hosts.is_file() or self.until.tzinfo is None
                    or not _clock(self._now) < self.until):
                raise ValueError
            raw = self.hosts.read_bytes()
            if len(raw) > 65536:
                raise ValueError
            target = self.host if self.port == 22 else '['+self.host+']:'+str(self.port)
            matches=[]
            for line in raw.decode('utf-8').splitlines():
                fields=line.split()
                if not fields or fields[0].startswith('#'):
                    continue
                if (len(fields)<3 or fields[0].startswith('@') or any(c in fields[0] for c in '*?!|')):
                    raise ValueError
                if target in fields[0].split(','):
                    digest=hashlib.sha256(base64.b64decode(fields[2],validate=True)).digest()
                    matches.append('SHA256:'+base64.b64encode(digest).decode().rstrip('='))
            # One exact pinned public key only; hashed/wildcard/trust-new entries
            # are deliberately unsupported rather than silently broadening trust.
            if matches != [self.fingerprint]:
                raise ValueError
        except ProbeError:
            raise
        except Exception:
            raise ProbeError('probe_ssh_identity_invalid') from None

    def __call__(self, script):
        self._validate()  # recheck key pin and authorized window for each call
        if not isinstance(script,bytes) or len(script)>131072:
            raise ProbeError('probe_script_invalid')
        options=['-F','none','-T','-o','StrictHostKeyChecking=yes','-o','BatchMode=yes',
            '-o','IdentitiesOnly=yes','-o','IdentityAgent=none','-o','PasswordAuthentication=no',
            '-o','KbdInteractiveAuthentication=no','-o','ClearAllForwardings=yes',
            '-o','ConnectTimeout=5','-o','ConnectionAttempts=1',
            '-o','GlobalKnownHostsFile=NUL' if os.name=='nt' else 'GlobalKnownHostsFile=/dev/null',
            '-o','UserKnownHostsFile='+str(self.hosts),'-i',str(self.identity),'-p',str(self.port)]
        args=[str(self.executable),*options,self.user+'@'+self.host,'python3','-']
        try:
            remaining=(self.until-_clock(self._now)).total_seconds()
            timeout=min(25,remaining)
            if timeout<=0:
                raise ValueError
            result=self._run(args,input=script,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                timeout=timeout,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if result.returncode != 0 or len(result.stdout)>65536:
                raise ValueError
            return _parse(result.stdout)
        except Exception:
            raise ProbeError('probe_ssh_unavailable') from None


class SshDeploymentProbe:
    """Runtime v2 trusted callback; runner and HTTP transport are injectable.

    Existing accepted owner/thread/sandbox handles are required. A stopped
    retained sandbox supplies configuration evidence only, never tool liveness.
    No missing resource is created. New deployment acceptance must first establish them.
    """
    def __init__(self, runner, *, owned_thread_id, sandbox_id,
                 remote_base_url='http://127.0.0.1:8862', transport=None, now=None):
        try:
            if str(UUID(owned_thread_id))!=owned_thread_id or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}',sandbox_id):
                raise ValueError
            # Same strict loopback validation as the native runtime config.
            from urllib.parse import urlsplit
            u=urlsplit(remote_base_url)
            if (u.scheme!='http' or not ipaddress.ip_address(u.hostname).is_loopback or u.path not in ('','/')
                    or u.username or u.password or u.query or u.fragment or not u.port):
                raise ValueError
        except Exception:
            raise ProbeError('probe_target_invalid') from None
        self.runner,self.thread,self.sandbox=runner,owned_thread_id,sandbox_id
        self.remote_base=remote_base_url.rstrip('/')
        self.transport,self._now=transport,now

    def __call__(self, *, base_url, owner_id, internal_token, expected_deployment):
        try:
            if set(expected_deployment)!=set(_IDENTITY) or expected_deployment['owner_id']!=owner_id:
                raise ValueError
            if self.runner.fingerprint!=expected_deployment['host_key_fingerprint']:
                raise ValueError
            payload=dict(owner_id=owner_id,model_name=expected_deployment['model_name'],
                thread_id=self.thread,sandbox_id=self.sandbox,base_url=self.remote_base,
                internal_token=internal_token)
            observed=self.runner(build_remote_script(payload))
            if type(observed) is not dict or set(observed)!=_FIELDS:
                raise ValueError
            if type(observed['schema_version']) is not int or observed['schema_version']!=1 or observed['status']!='ready':
                raise ValueError
            # Host fingerprint is proved locally by strict OpenSSH pin validation,
            # never asserted by the remote host itself.
            observed['host_key_fingerprint']=self.runner.fingerprint
            if any(observed[k]!=expected_deployment[k] for k in _IDENTITY):
                raise ValueError
            timestamp=datetime.fromisoformat(observed['observed_at'])
            if timestamp.tzinfo is None or not timedelta(0)<=_clock(self._now)-timestamp<=timedelta(seconds=30):
                raise ValueError
            if (type(observed['checks']) is not dict or set(observed['checks'])!=_CHECKS
                    or any(v is not True for v in observed['checks'].values())):
                raise ValueError
            client=DeerFlowClient(base_url,internal_token,owner_id,transport=self.transport,timeout=3)
            if client._request('GET','/health/ready').get('status')!='ready':
                raise ValueError
            path='/api/threads/'+self.thread
            thread=client._request('GET',path)
            local={k:thread.get(k) for k in ('thread_id','created_at')}
            if local!=observed['thread_identity'] or local['thread_id']!=self.thread:
                raise ValueError
            for token,owner,denials in ((internal_token,owner_id+'_daily_other',(403,404)),
                                        ('invalid-daily-readiness-token',owner_id,(401,403))):
                other=DeerFlowClient(base_url,token,owner,transport=self.transport,timeout=3)
                try:
                    other._request('GET',path)
                except ClientError as exc:
                    if exc.code not in {'http_'+str(status) for status in denials}:
                        raise ValueError
                else:
                    raise ValueError
            self.runner._validate()
            if not timedelta(0)<=_clock(self._now)-timestamp<=timedelta(seconds=30):
                raise ValueError
            return {k:v for k,v in observed.items() if k!='thread_identity'}
        except Exception:
            raise ProbeError('probe_evidence_unavailable') from None


# Inherits the existing prepared operator recipe's read-only config/guardrail and
# Docker inspection substeps. Does not include its canary/shell/file probes.
_NATIVE = r'''
import contextlib, hashlib, io, json, logging, sys
from types import SimpleNamespace
logging.disable(logging.CRITICAL)
p = json.loads(sys.stdin.readline())
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    # Daily inspection must never import/build an Agent or SandboxProvider.
    # Native lifecycle constructors reconcile/adopt resources and own cleanup.
    from deerflow.config import get_app_config
    from deerflow.guardrails.builtin import AllowlistProvider
    from deerflow.guardrails.provider import GuardrailRequest
    from deerflow.reflection import resolve_variable
    cfg = get_app_config()
    policy = hashlib.sha256(type(cfg).resolve_config_path().read_bytes()).hexdigest()
    models = [m.name for m in cfg.models]
    if p['model_name'] not in models: raise ValueError('model missing')
    symbols={'ls':'deerflow.sandbox.tools:ls_tool',
             'read_file':'deerflow.sandbox.tools:read_file_tool',
             'write_file':'deerflow.sandbox.tools:write_file_tool'}
    for name,use in symbols.items():
        selected=[tool for tool in cfg.tools if tool.name==name and tool.use==use]
        if len(selected)!=1 or resolve_variable(use).name!=name:
            raise ValueError('installed file tool differs')
    # present_files is an unconditional native builtin in tools/tools.py.
    if resolve_variable('deerflow.tools.builtins.present_file_tool:present_file_tool').name!='present_files':
        raise ValueError('native presentation builtin differs')
    rules=cfg.guardrails
    if not rules.enabled or not rules.provider or rules.provider.use!='deerflow.guardrails.builtin:AllowlistProvider':
        raise ValueError('native allowlist policy missing')
    guard=AllowlistProvider(**dict(rules.provider.config or {}))
    allowed={'ls','read_file','write_file','present_files'}
    valid=rules.fail_closed is True and set(guard.release_policy_parameters()['allowed_tools'] or [])==allowed
    def permits(name):
        return guard.evaluate(GuardrailRequest(tool_name=name,tool_input={},thread_id=p['thread_id'],user_id=p['owner_id'])).allow is True
    valid=valid and all(permits(name) for name in allowed)
    denied=({tool.name for tool in cfg.tools}|{'bash','web_search','web_fetch','task','task_status','batch_task','tool_search','invoke_acp_agent'})-allowed
    valid=valid and all(not permits(name) for name in denied)
    sandbox=cfg.sandbox
    isolated=(sandbox.use in ('deerflow.community.aio_sandbox:AioSandboxProvider',
        'deerflow.community.aio_sandbox.aio_sandbox_provider:AioSandboxProvider')
        and sandbox.network.mode=='isolated' and not getattr(sandbox,'provisioner_url',None))
    image=sandbox.image
    if not isinstance(image,str) or not image: raise ValueError('explicit accepted image missing')
print(json.dumps({'policy_sha256':policy,'model_name':next(m for m in models if m==p['model_name']),
    'tool_allowlist':bool(valid),'sandbox_config_isolated':bool(isolated),'sandbox_image':image}))
'''

_REMOTE = r'''
import base64, datetime, hashlib, json, os, pathlib, subprocess, urllib.error, urllib.request
p=PAYLOAD
native=NATIVE

def command(args, data=None):
    result=subprocess.run(args,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15,check=False)
    if result.returncode or len(result.stdout)>1024*1024: raise ValueError('read-only command failed')
    return result.stdout

def inspect(cid, *, require_running=True):
    template='{{json .Id}}\n{{json .Image}}\n{{json .Config.Labels}}\n{{json .HostConfig}}\n{{json .Mounts}}\n{{json .NetworkSettings.Networks}}\n{{json .State.Running}}'
    values=[json.loads(x) for x in command(['docker','inspect','--format',template,cid]).splitlines()]
    if len(values)!=7 or type(values[-1]) is not bool: raise ValueError('container state invalid')
    if require_running and values[-1] is not True: raise ValueError('container not running')
    return dict(zip(('id','image','labels','host','mounts','networks','running'),values))

ids=command(['docker','ps','--filter','label=com.docker.compose.project=vaa-server-session',
    '--filter','label=com.docker.compose.service=gateway','--format','{{.ID}}']).decode().split()
if len(ids)!=1: raise ValueError('one owned gateway required')
gateway=inspect(ids[0])
from urllib.parse import urlsplit
endpoint=urlsplit(p['base_url'])
bindings=gateway['host'].get('PortBindings',{}).get('8001/tcp') or []
if bindings != [{'HostIp':endpoint.hostname,'HostPort':str(endpoint.port)}]:
    raise ValueError('owned gateway loopback publication differs')
root=pathlib.Path('/srv/video-action-agent')
release=(root/'.vaa-owned').read_text().strip()
policy=hashlib.sha256((root/'state/private/config.yaml').read_bytes()).hexdigest()
# -B prevents bytecode writes by this one-shot diagnostic process.
child='import sys\n'+native
child_input=(json.dumps({k:p[k] for k in ('owner_id','model_name','thread_id')})+'\n').encode()
# Native program code travels through argv, never through a file or shell.
raw=command(['docker','exec','-i','-w','/app/backend',ids[0],'/app/backend/.venv/bin/python','-B','-c',child],child_input)
config=json.loads(raw)
if policy!=config['policy_sha256']: raise ValueError('mounted policy differs')
sids=command(['docker','ps','-a','--filter','label=deerflow.role=sandbox',
    '--filter','label=deerflow.sandbox_id='+p['sandbox_id'],'--format','{{.ID}}']).decode().split()
if len(sids)!=1: raise ValueError('existing accepted sandbox missing')
# A retained stopped sandbox is configuration evidence, never live tool proof.
sandbox=inspect(sids[0],require_running=False)
if sandbox['labels'].get('deerflow.role')!='sandbox' or sandbox['labels'].get('deerflow.sandbox_id')!=p['sandbox_id']:
    raise ValueError('accepted sandbox identity differs')
expected_image=json.loads(command(['docker','image','inspect','--format','{{json .Id}}',config['sandbox_image']]))
if not expected_image or sandbox['image']!=expected_image:
    raise ValueError('accepted sandbox image differs from current configuration')
mounts=sandbox['mounts']
user_mounts=[m for m in mounts if m['Destination']=='/mnt/user-data' or m['Destination'].startswith('/mnt/user-data/')]
valid_mounts=bool(user_mounts) and all(p['owner_id'] in m['Source'].split('/') and p['thread_id'] in m['Source'].split('/') for m in user_mounts)
for m in mounts:
    src,dst=m['Source'],m['Destination']
    if ('docker.sock' in src or 'docker.sock' in dst or dst in ('/app','/app/backend','/root','/srv','/var/run','/run')
        or dst.endswith(('config.yaml','.env','secrets.json')) or '/threads/' in src and p['thread_id'] not in src.split('/')):
        valid_mounts=False
# Inspect names only: no secret values are read or returned by this probe.
env_names_observed=False
env_presence_verified=False
no_secrets=False
names=[]
nonempty={}
try:
    names=command(['docker','inspect','--format',r'{{range .Config.Env}}{{index (split . "=") 0}}{{"\n"}}{{end}}',sids[0]]).decode().splitlines()
    env_names_observed=True
    # Docker evaluates each value's emptiness locally and emits names/booleans only.
    # Compare the entire NAME=... string with NAME=, preserving embedded '=' values.
    flags=command(['docker','inspect','--format',r'{{range .Config.Env}}{{$name := index (split . "=") 0}}{{printf "%s\t%t\n" $name (ne . (printf "%s=" $name))}}{{end}}',sids[0]]).decode().splitlines()
    nonempty={}
    for line in flags:
        parts=line.split('\t')
        if len(parts)!=2 or not parts[0] or parts[0] in nonempty or parts[1] not in ('true','false'):
            raise ValueError('environment presence evidence invalid')
        nonempty[parts[0]]=parts[1]=='true'
    if len(names)!=len(set(names)) or set(nonempty)!=set(names):
        raise ValueError('environment presence evidence incomplete')
    no_secrets=not any(nonempty[name] and any(term in name.upper() for term in ('TOKEN','SECRET','PASSWORD','API_KEY','CREDENTIAL')) for name in names)
    env_presence_verified=True
except Exception:
    # Missing/invalid presence evidence never grants credential admission.
    no_secrets=False

network_ok=bool(sandbox['networks'])
for name in sandbox['networks']:
    record=json.loads(command(['docker','network','inspect',name]))[0]
    network_ok=network_ok and record.get('Internal') is True
isolated=(config['sandbox_config_isolated'] and sandbox['labels'].get('deerflow.network_mode')=='isolated'
    and sandbox['host'].get('Privileged') is False and sandbox['host'].get('NetworkMode') not in ('host','none')
    and not sandbox['host'].get('PidMode') and valid_mounts and no_secrets and network_ok)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
def get(path,owner,token):
    req=urllib.request.Request(p['base_url']+path,headers={'X-DeerFlow-Owner-User-Id':owner,'X-DeerFlow-Internal-Token':token},method='GET')
    try: response=opener.open(req,timeout=3)
    except urllib.error.HTTPError as exc: response=exc
    with response:
        # Match DeerFlowClient's bounded native JSON response limit. Existing
        # thread history can exceed 64 KiB; only its small identity is emitted.
        limit=2*1024*1024
        raw=response.read(limit+1)
        if len(raw)>limit: raise ValueError('response too large')
        return response.code,json.loads(raw)
health,body=get('/health/ready',p['owner_id'],p['internal_token'])
path='/api/threads/'+p['thread_id']
status,thread=get(path,p['owner_id'],p['internal_token'])
other,_=get(path,p['owner_id']+'_daily_other',p['internal_token'])
wrong,_=get(path,p['owner_id'],'invalid-daily-readiness-token')
owner_ok=status==200 and thread.get('thread_id')==p['thread_id'] and other in (403,404) and wrong in (401,403)
result=dict(schema_version=1,status='ready',owner_id=p['owner_id'],model_name=config['model_name'],policy_sha256=policy,
    release_commit=release,deployment_id=gateway['labels'].get('io.videoactionagent.deployment'),host_key_fingerprint='',
    observed_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
    checks=dict(ready_endpoint=health==200 and body.get('status')=='ready',owner_routes=owner_ok,
                tool_allowlist=config['tool_allowlist'] is True,sandbox_isolation=bool(isolated)),
    thread_identity={k:thread.get(k) for k in ('thread_id','created_at')})
print(json.dumps(result))
'''


def build_remote_script(payload):
    """Returns fixed script bytes for SSH stdin; never executes or saves it.

    Token travels inside encrypted stdin only, never SSH argv or temporary files.
    Payload is JSON encoded into a Python string literal to prevent code injection.
    """
    source=_REMOTE.replace('p=PAYLOAD','p=json.loads('+repr(json.dumps(payload,allow_nan=False))+')',1)
    source=source.replace('native=NATIVE','native='+repr(_NATIVE),1)
    return source.encode('utf-8')



_ISOLATION_DIAGNOSTIC = r'''
diagnostic=dict(schema_version=1,status='isolation_diagnostic',
    gateway_container_id=gateway['id'],sandbox_container_id=sandbox['id'],sandbox_id=p['sandbox_id'],
    facts=dict(native_config_isolated=config['sandbox_config_isolated'] is True,
        sandbox_role_matches=sandbox['labels'].get('deerflow.role')=='sandbox',
        sandbox_id_matches=sandbox['labels'].get('deerflow.sandbox_id')==p['sandbox_id'],
        image_matches_config=sandbox['image']==expected_image,
        network_mode_label_isolated=sandbox['labels'].get('deerflow.network_mode')=='isolated',
        unprivileged=sandbox['host'].get('Privileged') is False,
        network_namespace_safe=sandbox['host'].get('NetworkMode') not in ('host','none'),
        private_pid_namespace=not bool(sandbox['host'].get('PidMode')),
        owner_thread_mounts=bool(valid_mounts),
        environment_names_observed=bool(env_names_observed),
        environment_presence_verified=bool(env_presence_verified),
        sensitive_names_present=any(any(term in name.upper() for term in ('TOKEN','SECRET','PASSWORD','API_KEY','CREDENTIAL')) for name in names),
        sensitive_nonempty_present=env_presence_verified and any(nonempty[name] and any(term in name.upper() for term in ('TOKEN','SECRET','PASSWORD','API_KEY','CREDENTIAL')) for name in names),
        no_nonempty_sensitive_variables=bool(no_secrets),
        has_sandbox_networks=bool(sandbox['networks']),
        all_sandbox_networks_internal=bool(network_ok),isolation_pass=bool(isolated)))
print(json.dumps(diagnostic))
'''


def build_isolation_diagnostic_script(payload):
    """Explicit operator-only diagnostic, never a business readiness grant.

    Reuses every actual computation and replaces only the terminal projection.
    Returns container identities/booleans only; no Env values/config/token/history.
    Same bounded runner applies. Precondition/transport errors still fail closed.
    """
    source=build_remote_script(payload).decode('utf-8')
    marker='print(json.dumps(result))'
    if source.count(marker)!=1:
        raise ProbeError('probe_diagnostic_projection_invalid')
    return source.replace(marker,_ISOLATION_DIAGNOSTIC,1).encode('utf-8')
