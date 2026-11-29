"""Immutable local copies of verified native run archives (stdlib only)."""
import hashlib
import io
import json
import mimetypes
import os
import re
import stat
import unicodedata
import uuid
import zipfile
from pathlib import Path

PREFIX = 'mnt/user-data/outputs/'
MAX_FILES = 50
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024

class ArtifactError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)

def _digest(data):
    return hashlib.sha256(data).hexdigest()

def _relative(value):
    if not isinstance(value, str): raise ArtifactError('invalid_path')
    parts = value.split('/')
    devices = {'con','prn','aux','nul'} | {f'{p}{n}' for p in ('com','lpt') for n in range(1,10)}
    if (len(value.encode('utf8')) > 1024 or any(p in ('','.','..') or p.endswith((' ','.'))
        or p.split('.')[0].rstrip().casefold() in devices
        or any(c in '<>:"|?*\\' or unicodedata.category(c).startswith('C') for c in p) for p in parts)):
        raise ArtifactError('invalid_path')
    return value

def _source(value):
    if not isinstance(value,str): raise ArtifactError('invalid_path')
    value=value.removeprefix('/')
    if not value.startswith(PREFIX): raise ArtifactError('invalid_path')
    return _relative(value[len(PREFIX):])

def _guard(path, directory=False):
    try:
        for p in [*reversed(path.parents), path]:
            st=p.lstat()
            if stat.S_ISLNK(st.st_mode) or getattr(st,'st_file_attributes',0) & 0x400:
                raise ArtifactError('unsafe_storage')
        st=path.lstat()
        if directory:
            if not stat.S_ISDIR(st.st_mode): raise ArtifactError('unsafe_storage')
        elif not stat.S_ISREG(st.st_mode) or st.st_nlink != 1: raise ArtifactError('unsafe_storage')
    except OSError:
        raise ArtifactError('artifact_unavailable') from None

def _read(path, limit):
    _guard(path)
    try:
        with path.open('rb') as f:
            before=os.fstat(f.fileno())
            if before.st_size>limit: raise ArtifactError('artifact_too_large')
            data=f.read(limit+1)
            after=os.fstat(f.fileno())
        _guard(path)
        current=path.stat()
        if ((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns)
            or (before.st_dev,before.st_ino)!=(current.st_dev,current.st_ino) or len(data)>limit):
            raise ArtifactError('artifact_changed')
        return data
    except OSError: raise ArtifactError('artifact_unavailable') from None

class PlatformArtifactStore:
    def __init__(self, root):
        self.root=Path(os.path.abspath(root))
        # Reject existing link components before creating any directory.
        for p in [*reversed(self.root.parents),self.root]:
            if p.exists() or p.is_symlink():
                st=p.lstat()
                if stat.S_ISLNK(st.st_mode) or getattr(st,'st_file_attributes',0)&0x400: raise ArtifactError('unsafe_storage')
        self.root.mkdir(parents=True,exist_ok=True)
        _guard(self.root,True)

    def _directory(self, request_id, owner_id):
        if not isinstance(request_id,str) or not request_id or not isinstance(owner_id,str) or not owner_id:
            raise ArtifactError('invalid_identity')
        _guard(self.root,True)
        return self.root / _digest(request_id.encode('utf8'))

    def _validate(self, m, request_id, owner_id):
        if (not isinstance(m,dict) or set(m)!={'schema_version','request_id','owner_id','thread_id','run_id','files'}
            or m.get('schema_version')!=1 or m.get('request_id')!=request_id or m.get('owner_id')!=owner_id):
            raise ArtifactError('identity_conflict')
        if not all(isinstance(m[k],str) and m[k] for k in ('thread_id','run_id')) or not isinstance(m['files'],list) or len(m['files'])>MAX_FILES:
            raise ArtifactError('invalid_manifest')
        seen=set(); total=0
        for f in m['files']:
            if not isinstance(f,dict) or set(f)!={'file_id','name','source_path','size','sha256','media_type'}: raise ArtifactError('invalid_manifest')
            rel=_source(f['source_path'])
            if (f['file_id']!=_digest(rel.encode('utf8')) or rel.casefold() in seen or f['name']!=rel
                or type(f['size']) is not int or not 0<=f['size']<=MAX_FILE_BYTES
                or not isinstance(f['sha256'],str) or not re.fullmatch('[0-9a-f]{64}',f['sha256'])
                or not isinstance(f['media_type'],str) or f['media_type'] != (mimetypes.guess_type(rel)[0] or 'application/octet-stream')):
                raise ArtifactError('invalid_manifest')
            seen.add(rel.casefold()); total+=f['size']
        if total>MAX_TOTAL_BYTES: raise ArtifactError('artifact_too_large')
        return m

    def manifest(self, request_id, owner_id):
        directory=self._directory(request_id,owner_id)
        _guard(directory,True)
        try: m=json.loads(_read(directory/'manifest.json',128*1024))
        except (ValueError,UnicodeError): raise ArtifactError('invalid_manifest') from None
        return self._validate(m,request_id,owner_id)

    def read(self, request_id, owner_id, file_id):
        m=self.manifest(request_id,owner_id)
        f=next((f for f in m['files'] if f['file_id']==file_id),None)
        if f is None: raise ArtifactError('artifact_unavailable')
        data=_read(self._directory(request_id,owner_id)/file_id,MAX_FILE_BYTES)
        if len(data)!=f['size'] or _digest(data)!=f['sha256']: raise ArtifactError('artifact_changed')
        return data,dict(f)

    def capture(self, request_id, owner_id, handle, delivery, client, checkpoint):
        original_checkpoint = checkpoint
        checkpoint_failure = None
        def checkpoint():
            nonlocal checkpoint_failure
            try:
                return original_checkpoint()
            except Exception as exc:
                checkpoint_failure = exc
                raise
        directory=self._directory(request_id,owner_id)
        if request_id!=handle.request_id: raise ArtifactError('identity_conflict')
        checkpoint()
        presented=delivery.get('by_tool',{}).get('present_files',[])
        produced=delivery.get('produced_paths',[])
        matched=delivery.get('matched_paths',[])
        if not all(isinstance(v,list) for v in (presented,produced,matched)): raise ArtifactError('invalid_delivery')
        expected={_source(p) for p in matched}
        allowed={_source(p) for p in presented}
        if any(p not in {_source(x) for x in produced} or not any(p==a or p.startswith(a+'/') for a in allowed) for p in expected):
            raise ArtifactError('invalid_delivery')
        contents={}
        if presented or produced:
            if not expected or not presented: raise ArtifactError('invalid_delivery')
            checkpoint(); raw=client.download_run_artifacts(handle); checkpoint()
            if not isinstance(raw,bytes) or len(raw)>MAX_TOTAL_BYTES+1024*1024: raise ArtifactError('artifact_too_large')
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    infos=z.infolist()
                    if len(infos)>MAX_FILES: raise ArtifactError('artifact_too_large')
                    total=0; seen=set()
                    for info in infos:
                        rel=_relative(info.filename); mode=info.external_attr>>16
                        if (info.is_dir() or stat.S_IFMT(mode) not in (0,stat.S_IFREG) or info.flag_bits&1
                            or rel.casefold() in seen or rel not in expected): raise ArtifactError('invalid_archive')
                        seen.add(rel.casefold()); total+=info.file_size
                        if info.file_size>MAX_FILE_BYTES or total>MAX_TOTAL_BYTES: raise ArtifactError('artifact_too_large')
                        checkpoint()
                        with z.open(info) as f: data=f.read(min(MAX_FILE_BYTES,info.file_size)+1)
                        checkpoint()
                        if len(data)!=info.file_size: raise ArtifactError('invalid_archive')
                        contents[rel]=data
                if set(contents)!=expected: raise ArtifactError('missing_artifact')
            except (zipfile.BadZipFile,RuntimeError,NotImplementedError,OSError,ValueError) as exc:
                if exc is checkpoint_failure: raise
                raise ArtifactError('invalid_archive') from None
        m={'schema_version':1,'request_id':request_id,'owner_id':owner_id,'thread_id':handle.thread_id,'run_id':handle.run_id,'files':[
            {'file_id':_digest(p.encode('utf8')),'name':p,'source_path':PREFIX+p,'size':len(data),'sha256':_digest(data),'media_type':mimetypes.guess_type(p)[0] or 'application/octet-stream'} for p,data in sorted(contents.items())]}
        self._validate(m,request_id,owner_id)
        checkpoint()
        directory.mkdir(exist_ok=True); _guard(directory,True)
        if (directory/'manifest.json').exists():
            if self.manifest(request_id,owner_id)!=m: raise ArtifactError('identity_conflict')
            for f in m['files']:
                checkpoint(); self.read(request_id,owner_id,f['file_id']); checkpoint()
            checkpoint(); return m
        for f in m['files']:
            path=directory/f['file_id']; data=contents[f['name']]
            if path.exists():
                checkpoint(); existing=_read(path,MAX_FILE_BYTES); checkpoint()
                if existing!=data: raise ArtifactError('identity_conflict')
            else:
                try:
                    with path.open('xb') as out: out.write(data); out.flush(); os.fsync(out.fileno())
                except FileExistsError: raise ArtifactError('identity_conflict') from None
        checkpoint()
        # Link publication is atomic and refuses an existing manifest on Windows and POSIX.
        temp=directory/('pending-'+uuid.uuid4().hex)
        try:
            with temp.open('xb') as out:
                out.write(json.dumps(m,ensure_ascii=True,sort_keys=True).encode('utf8')); out.flush(); os.fsync(out.fileno())
            checkpoint(); _guard(directory,True)
            try: os.link(temp,directory/'manifest.json')
            except FileExistsError:
                if self.manifest(request_id,owner_id)!=m: raise ArtifactError('identity_conflict') from None
        finally:
            if temp.exists(): temp.unlink()
        checkpoint()
        return m
