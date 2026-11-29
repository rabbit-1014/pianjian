"""Explicit, copy-once migration of validated saved sources/platform results.

Destination must be absent or completely empty, before business initialization.
Never enumerate/copy databases, credentials, sessions, agent state or queues.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from uuid import UUID, uuid4

APP = Path(__file__).resolve().parent / 'app'
OWNER = 'local-developer'
MAX_FILE = 50 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
MAX_SELECTION = 128
SECRET_KEYS = {'api_key','private_key','secret_key','access_token','password','authorization','ssh_private_key'}


class ImportError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _uuid(value):
    try:
        result = str(UUID(value))
        if result != value: raise ValueError()
        return result
    except (ValueError, TypeError, AttributeError):
        raise ImportError('invalid_selection') from None


def _guard(path, *, exists=True):
    path = Path(path)
    if not path.is_absolute() or str(path).startswith(('\\\\','//')) or path == Path(path.anchor):
        raise ImportError('invalid_local_directory')
    for part in [*reversed(path.parents),path]:
        try: info = part.lstat()
        except FileNotFoundError:
            if exists: raise ImportError('saved_data_missing') from None
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0) & 0x400:
            raise ImportError('linked_storage')
    return path


def _read(root, relative, limit=MAX_FILE):
    path = _guard(root / relative)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ImportError('unsafe_or_oversize_file')
    try:raw = path.read_bytes()
    except OSError:raise ImportError('saved_file_unavailable') from None
    if len(raw) > limit: raise ImportError('unsafe_or_oversize_file')
    _guard(path)
    if any(marker in raw for marker in (b'-----BEGIN PRIVATE KEY-----',b'-----BEGIN RSA PRIVATE KEY-----',b'-----BEGIN OPENSSH PRIVATE KEY-----')):
        raise ImportError('credential_file_refused')
    return raw


def _json(raw):
    try:
        value = json.loads(raw, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        def check(item):
            if isinstance(item,dict):
                if any(k.lower() in SECRET_KEYS for k in item): raise ImportError('credential_metadata_refused')
                for child in item.values(): check(child)
            elif isinstance(item,list):
                for child in item: check(child)
        check(value)
        return value
    except (ValueError, TypeError, RecursionError):
        raise ImportError('invalid_saved_data') from None


def _digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def _selected(values):
    if not isinstance(values,(list,tuple)) or len(values)>MAX_SELECTION: raise ImportError('invalid_selection')
    return sorted({_uuid(value) for value in values})


def _binding(root, identity, owner):
    binding = _json(_read(root,f'outputs/.purposes/{identity}.json',8*1024*1024))
    row = _json(_read(root,f'native-engine/notes/.native-jobs/{identity}.json',8*1024*1024))
    if binding.get('owner')!=owner or row.get('owner')!=owner or binding.get('request_id')!=identity or row.get('request_id')!=identity:
        raise ImportError('owner_or_identity_mismatch')
    if row.get('state')!='available': raise ImportError('not_available')
    if (binding.get('engine')!='native' or 'platform_policy' not in binding or 'goal_policy' in binding
            or binding.get('material_mode')!='audio_only' or binding.get('visual_material') is not None
            or binding.get('allow_model_images')):
        raise ImportError('unsupported_import_kind')
    return binding,row


def _collect(source_root, source_ids=(), output_ids=(), owner=OWNER):
    if owner!=OWNER: raise ImportError('owner_migration_not_supported')
    root = _guard(Path(source_root))
    if not root.is_dir(): raise ImportError('invalid_local_directory')
    sources=set(_selected(source_ids)); requested=_selected(output_ids)
    if not sources and not requested: raise ImportError('empty_selection')
    bindings={}; rows={}; visiting=set()
    def visit(identity):
        if identity in visiting: raise ImportError('parent_cycle')
        if identity in bindings: return
        if len(bindings)>=MAX_SELECTION: raise ImportError('selection_limit')
        visiting.add(identity)
        binding,row=_binding(root,identity,owner)
        bindings[identity]=binding;rows[identity]=row
        source=_uuid(binding['source_id']);sources.add(source)
        if row.get('master_id')!=source: raise ImportError('source_mismatch')
        parents=[]
        for key in ('revision_request','followup_context'):
            if binding.get(key): parents.append(_uuid(binding[key]['parent_job_id']))
        parents += [_uuid(turn['job_id']) for turn in binding.get('followup_context',{}).get('turns',[])]
        lineage=binding.get('native_lineage') or {}
        if lineage.get('root_job_id') and lineage['root_job_id']!=identity: parents.append(_uuid(lineage['root_job_id']))
        for parent in set(parents):
            visit(parent)
            if bindings[parent]['source_id']!=source: raise ImportError('parent_source_mismatch')
        visiting.remove(identity)
    try:
        for identity in requested:visit(identity)
        payload={}; source_views=[]
        def add(relative,limit=MAX_FILE):
            raw=_read(root,relative,limit)
            if relative.endswith('.json'): _json(raw)
            payload[relative]=raw
            if len(payload)>5000 or sum(map(len,payload.values()))>MAX_TOTAL: raise ImportError('selection_size_limit')
        sys.path.insert(0,str(APP)) if str(APP) not in sys.path else None
        from video_action_agent.source_capture import SourceCapture
        source_reader=SourceCapture(owner,root/'sources',capture_fn=lambda *_a,**_k: (_ for _ in ()).throw(AssertionError('Import never acquires')))
        for identity in sorted(sources):
            _uuid(identity)
            add(f'sources/.jobs/{identity}.json',1024*1024)
            record=_json(payload[f'sources/.jobs/{identity}.json'])
            if record.get('owner')!=owner or record.get('view',{}).get('state')!='available': raise ImportError('source_not_available')
            for name in ('candidate.json','manifest.json','transcript.md','transcript.srt'):
                add(f'sources/{identity}/{name}',8*1024*1024)
            bundle=source_reader.bundle(identity)
            proof=bundle['source_envelope']['source_evidence']
            source_views.append({'source_id':identity,'state':'available','label':str(proof['part_title'])[:200]})
        for identity,binding in bindings.items():
            for relative in (f'outputs/.purposes/{identity}.json',f'native-engine/notes/.native-jobs/{identity}.json',
                             f'native-engine/notes/native/{identity}.json',f'native-engine/notes/native/{identity}.platform-execution.json'):
                add(relative,8*1024*1024)
            receipt=_json(payload[f'native-engine/notes/native/{identity}.platform-execution.json'])
            manifest=receipt.get('execution',{}).get('artifacts')
            if manifest:
                directory='native-engine/notes/native/platform-artifacts/'+hashlib.sha256(identity.encode()).hexdigest()
                add(directory+'/manifest.json',128*1024)
                for item in manifest['files']:
                    file_id=item['file_id'];name=item['name']
                    if not isinstance(file_id,str) or not re.fullmatch('[0-9a-f]{64}',file_id): raise ImportError('invalid_artifact')
                    if any(part.casefold() in {'.env','id_rsa','id_ed25519','credentials','ui-session.json'} or part.lower().endswith(('.pem','.key','.p12','.pfx')) for part in name.split('/')):
                        raise ImportError('credential_file_refused')
                    add(directory+'/'+file_id)
            for suffix in ('.md','.platform-input.json'):
                relative=f'native-engine/notes/native/{identity}{suffix}'
                if (root/relative).exists(): add(relative,8*1024*1024)
        files=[{'path':name,'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()} for name,raw in sorted(payload.items())]
        result={'schema_version':1,'sources':source_views,
                'outputs':[{'job_id':i,'state':'available','source_id':b['source_id'],
                            'label':str(b['user_request'])[:200],
                            'parent_job_id':(b.get('revision_request') or b.get('followup_context') or {}).get('parent_job_id')}
                           for i,b in sorted(bindings.items())],
                'included_source_ids':sorted(sources),'included_output_ids':sorted(bindings),'files':files,'can_import':True}
        result['selection_sha256']=_digest({'source_root':str(root),'owner':owner,'source_ids':_selected(source_ids),'output_ids':requested,'files':files})
        return result,payload
    except ImportError: raise
    except Exception: raise ImportError('saved_validation_failed') from None


def _write_payload(root,payload):
    for relative,raw in payload.items():
        path=root/relative;path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('xb') as stream:stream.write(raw)


def _validate_payload(preview,payload):
    with tempfile.TemporaryDirectory(prefix='vaa-import-validate-') as tmp:
        _guard(Path(tmp))
        stage=Path(tmp)/'data';stage.mkdir();_write_payload(stage,payload)
        if not preview['included_output_ids']:
            from video_action_agent.source_capture import SourceCapture
            reader=SourceCapture(OWNER,stage/'sources',capture_fn=lambda *_a,**_k:None)
            for identity in preview['included_source_ids']:reader.bundle(identity)
            return
        spec=Path(tmp)/'selection.json';spec.write_text(json.dumps({'sources':preview['included_source_ids'],'outputs':preview['included_output_ids']}),encoding='utf-8')
        env=dict(os.environ,VAA_DATA_DIR=str(stage),PYTHONPATH='',PYTHONHOME='',PYTHONDONTWRITEBYTECODE='1')
        try:
            run=subprocess.run([sys.executable,'-I','-B','-X','utf8',str(Path(__file__).resolve()),'--validate-stage',str(stage),str(spec)],
                               cwd=stage,env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=90)
        except (OSError,subprocess.TimeoutExpired):raise ImportError('validation_unavailable') from None
        if run.returncode!=0:raise ImportError('saved_validation_failed')


def inspect_import(source_root,source_ids=(),output_ids=(),owner=OWNER):
    """Freeze selected available records and required source/parent/file closure."""
    preview,payload=_collect(source_root,source_ids,output_ids,owner)
    _validate_payload(preview,payload)
    return preview


def scan(source_root,owner=OWNER):
    """Structural inventory; full candidate validation belongs to combined preview."""
    root=_guard(Path(source_root));result={'schema_version':1,'sources':[],'outputs':[],'rejected_counts':{},'automatic_replay':False,
        'validation':'structural_inventory',
        'limits':{'max_selected_sources':MAX_SELECTION,'max_selected_outputs':MAX_SELECTION,'max_total_bytes':MAX_TOTAL},
        'destination_requirement':'absent_or_completely_empty_before_business_initialization'}
    for directory,key,id_key,kwargs in (('sources/.jobs','sources','source_id','source_ids'),('outputs/.purposes','outputs','job_id','output_ids')):
        folder=root/directory
        if not folder.exists():continue
        _guard(folder)
        paths=list(folder.glob('*.json'))
        if len(paths)>500:raise ImportError('inventory_limit')
        for path in sorted(paths):
            try:
                identity=_uuid(path.stem)
                if key=='outputs':_binding(root,identity,owner)
                preview,_=_collect(root,owner=owner,**{kwargs:[identity]})
                result[key].append(next(row for row in preview[key] if row[id_key]==identity))
            except ImportError as exc:
                result['rejected_counts'][exc.code]=result['rejected_counts'].get(exc.code,0)+1
    return result


def commit_import(source_root,destination_root,source_ids=(),output_ids=(),expected_selection_sha256=None,owner=OWNER):
    """Copy once into an absent/empty personal root, never a running data root."""
    source=_guard(Path(source_root));destination=_guard(Path(destination_root),exists=False)
    if source==destination or source in destination.parents or destination in source.parents:raise ImportError('overlapping_directories')
    if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):raise ImportError('destination_not_empty')
    preview,payload=_collect(source,source_ids,output_ids,owner)
    if not isinstance(expected_selection_sha256,str) or preview['selection_sha256']!=expected_selection_sha256:raise ImportError('preview_changed')
    _validate_payload(preview,payload)
    _guard(destination.parent)
    with tempfile.TemporaryDirectory(prefix='.vaa-import-',dir=destination.parent) as tmp:
        _guard(Path(tmp))
        staged=Path(tmp)/'data';staged.mkdir();_write_payload(staged,payload)
        _guard(destination,exists=False)
        if destination.exists():
            if not destination.is_dir() or any(destination.iterdir()):raise ImportError('destination_not_empty')
            destination.rmdir()
        try:staged.rename(destination)
        except OSError:raise ImportError('destination_not_empty') from None
    return {'schema_version':1,'import_id':str(uuid4()),'imported_source_ids':preview['included_source_ids'],
            'imported_output_ids':preview['included_output_ids'],'bytes':sum(map(len,payload.values())),'automatic_replay':False}


def _validate_stage(root,spec):
    import socket
    def deny(*_a,**_k):raise AssertionError('Migration cannot execute or use network')
    socket.socket.connect=deny;socket.create_connection=deny
    sys.path.insert(0,str(APP))
    from purpose_app import build_app
    selection=json.loads(Path(spec).read_bytes())
    application=build_app(runtime=Path(root),provider_factory=deny)
    outputs=application.state.outputs
    try:
        for identity in selection['sources']:application.state.sources.bundle(identity)
        candidates={identity:outputs.candidate(identity) for identity in selection['outputs']}
        for identity,candidate in candidates.items():
            if candidate['state']!='available':raise ValueError()
            binding=outputs.binding(identity);follow=binding.get('followup_context')
            if follow:
                if candidates[follow['parent_job_id']]['revision']['record_fingerprint']!=follow['expected_parent_fingerprint']:raise ValueError()
                for turn in follow['turns']:
                    parent=candidates[turn['job_id']]
                    if (turn['user_request'],turn['markdown'])!=(parent['user_request'],parent['result']['markdown']):raise ValueError()
    finally:
        outputs.close();application.state.sources.close()


if __name__=='__main__':
    if len(sys.argv)==4 and sys.argv[1]=='--validate-stage':
        try:_validate_stage(sys.argv[2],sys.argv[3])
        except Exception:sys.exit(1)
    else:sys.exit(2)
