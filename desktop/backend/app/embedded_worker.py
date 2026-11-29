"""One native embedded turn in an owned process; no HTTP run emulation."""
from collections.abc import Mapping
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import zipfile

from platform_artifacts import MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES, PREFIX, _source, _read

MODEL_FAILURE_CODES = {401: 'model_auth_failed', 402: 'model_balance_insufficient', 429: 'model_rate_limited'}


class EmbeddedModelFailure(ValueError):
    pass


def _model_failure_code(metadata):
    detail = str(metadata.get('error_detail', ''))
    match = re.search(r'\b(?:Error code:|HTTP)\s*([0-9]{3})\b', detail)
    if match and int(match[1]) in MODEL_FAILURE_CODES:
        return MODEL_FAILURE_CODES[int(match[1])]
    return {'auth': 'model_auth_failed', 'quota': 'model_balance_insufficient',
            'burst_rate': 'model_rate_limited'}.get(metadata.get('error_reason'), 'embedded_execution_failed')

VIDEO_METHODS = {
    'extract-instructions': ('system.md', '用户要把教程、演示或口述方法整理成可操作的步骤。按实际操作顺序写清准备、动作、关键参数和完成时应看到的结果。'),
    'explain-concept': ('SKILL.md', '用户要理解概念、术语、原理或容易混淆的区别。先回答用户的具体疑问，用材料里的例子讲清原理和容易混淆的点。'),
    'key-assumptions-check': ('SKILL.md', '用户要判断视频里的结论为何成立，或它依赖哪些假设和条件。说明支撑结论的证据、关键条件，以及条件变化会如何改变结论。'),
}


def stage_video_methods(uploads):
    """Expose the shipped originals through this task's existing read_file tool."""
    originals = Path(__file__).with_name('video_methods')
    target = uploads / 'video-methods'
    target.mkdir()
    paths = {}
    for name, (filename, description) in VIDEO_METHODS.items():
        (target / (name + '.md')).write_bytes((originals / name / filename).read_bytes())
        paths[f'/mnt/user-data/uploads/video-methods/{name}.md'] = description
    return paths


def video_method_guidance(paths):
    methods = '\n'.join(f'- {path}  {description}' for path, description in paths.items())
    return ('\n遇到匹配的任务，先用 read_file 读取适用方法的完整正文，再按方法处理。简单事实和短答直接回答。'
            '从用户要的结果写起，标题用具体主题和成果用途。保留视频里的关键顺序、参数和条件。结合了专业推断时，在相应结论处说明推断依据。'
            '需要回看关键步骤或依据时，用视频原分集和材料中的真实起始时间链接到对应位置。'
            '遇到确实影响操作的缺失，就在该步骤说明。'
            '文件类任务把成品写在 /mnt/user-data/outputs，再用 present_files 交付。'
            '在答复里简洁说明交付内容。\n' + methods)


def _atomic(path, value):
    temporary = path.with_suffix('.pending')
    with temporary.open('w', encoding='utf8') as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _usage_details(messages, totals):
    """Observe reconciled provider usage; absent or conflicting detail stays unknown."""
    unknown = dict(cache_read_tokens=None, reasoning_tokens=None, reported_model_rounds=None)
    def count(value):
        return type(value) is int and value >= 0

    if not all(count(totals.get(key)) for key in ('input_tokens', 'output_tokens', 'total_tokens')):
        return unknown
    if totals['input_tokens'] + totals['output_tokens'] != totals['total_tokens']:
        return unknown
    seen = {}
    detail_values = {'cache_read_tokens': {}, 'reasoning_tokens': {}}
    detail_valid = dict.fromkeys(detail_values, True)
    for message in messages:
        if message.get('type') != 'ai':
            continue
        identity = message.get('id')
        usage = message.get('usage_metadata')
        if not isinstance(identity, str) or not identity or not isinstance(usage, Mapping):
            return unknown
        pair = (usage.get('input_tokens'), usage.get('output_tokens'))
        if not all(count(value) for value in pair):
            return unknown
        if identity in seen and seen[identity] != pair:
            return unknown
        seen[identity] = pair
        for key, group, field, limit in (
                ('cache_read_tokens', 'input_token_details', 'cache_read', pair[0]),
                ('reasoning_tokens', 'output_token_details', 'reasoning', pair[1])):
            details = usage.get(group)
            value = details.get(field) if isinstance(details, Mapping) else None
            previous = detail_values[key]
            if (not count(value) or value > limit
                    or (identity in previous and previous[identity] != value)):
                detail_valid[key] = False
            else:
                previous[identity] = value
    if (not seen or sum(pair[0] for pair in seen.values()) != totals['input_tokens']
            or sum(pair[1] for pair in seen.values()) != totals['output_tokens']):
        return unknown
    return {**{key: sum(values.values()) if detail_valid[key] else None
               for key, values in detail_values.items()},
            'reported_model_rounds': len(seen)}


def collect_completion(client, thread_id, events, directory, *, read_artifact=None, video_method_paths=()):
    """A consumed stream plus durable checkpoint and actual presented bytes."""
    ended = False
    metrics = {}
    for event in events:
        if ended:
            raise ValueError('native_stream_after_end')
        if event.type == 'end':
            ended = True
            metrics = dict(event.data.get('usage') or {})
    if not ended:
        raise ValueError('native_stream_incomplete')
    history = client.get_thread(thread_id)
    if history.get('thread_id') != thread_id or not history.get('checkpoints'):
        raise ValueError('native_checkpoint_missing')
    checkpoint = history['checkpoints'][-1]
    if not checkpoint.get('checkpoint_id') or any(
            w.get('channel') in {'__error__', '__interrupt__'} for w in checkpoint.get('pending_writes', [])):
        raise ValueError('native_checkpoint_incomplete')
    # get_thread serializes only UI fields and loses finish_reason and invalid
    # calls. Read the same persisted checkpoint losslessly, never infer success
    # from that lossy projection (a length-limited reply is not complete).
    snapshot = client._agent.get_state(client._get_runnable_config(thread_id))
    if (snapshot.next or any(getattr(t,'error',None) or getattr(t,'interrupts',()) for t in snapshot.tasks)
            or snapshot.config.get('configurable',{}).get('checkpoint_id') != checkpoint['checkpoint_id']):
        raise ValueError('native_checkpoint_incomplete')
    values = snapshot.values
    messages = [m.model_dump() if hasattr(m,'model_dump') else m for m in values.get('messages',[])]
    metrics.update(llm_call_count=sum(m.get('type')=='ai' for m in messages),
                   message_count=len(messages),
                   total_input_tokens=metrics.get('input_tokens',0),
                   total_output_tokens=metrics.get('output_tokens',0))
    metrics['usage_details'] = _usage_details(messages, metrics)
    if video_method_paths:
        acknowledged = {message.get('tool_call_id') for message in messages
                        if message.get('type') == 'tool' and message.get('status') == 'success'
                        and not str(message.get('content', '')).startswith('Error:')}
        methods_used = set()
        for message in messages:
            for call in message.get('tool_calls', []):
                if call.get('name') == 'read_file' and call.get('id') in acknowledged:
                    path = call.get('args', {}).get('path')
                    if isinstance(path, str) and path in video_method_paths:
                        methods_used.add(Path(path).stem)
        metrics['video_methods_used'] = sorted(methods_used)
    final = next((m for m in reversed(messages) if m.get('type') == 'ai'
                  and not m.get('additional_kwargs', {}).get('hide_from_ui')
                  and m.get('name') != 'summary'), None)
    if final is None or final.get('invalid_tool_calls'):
        raise ValueError('native_final_missing')
    meta = final.get('response_metadata') or {}
    extra = final.get('additional_kwargs') or {}
    if extra.get('deerflow_error_fallback') is True:
        raise EmbeddedModelFailure(_model_failure_code(extra))
    if (final.get('tool_calls') or extra.get('tool_calls')
            or meta.get('finish_reason') not in (None, 'stop', 'end_turn')
            or meta.get('stop_reason') not in (None, 'end_turn')
            or extra.get('phase') not in (None, 'final')):
        raise ValueError('native_final_incomplete')
    text = final.get('content', '')
    if isinstance(text, list):
        if any(not isinstance(b, dict) or b.get('type') not in
               {'text', 'reasoning', 'thinking', 'redacted_thinking'} for b in text):
            raise ValueError('invalid_native_content')
        text = ''.join(b.get('text', '') for b in text if b['type'] == 'text')
    if not isinstance(text, str) or '\0' in text or len(text.encode('utf8')) > 2*1024*1024:
        raise ValueError('invalid_native_content')
    paths = values.get('artifacts', [])
    if not isinstance(paths, list) or len(paths) > MAX_FILES:
        raise ValueError('invalid_native_artifacts')
    normalized = [PREFIX + _source(p) for p in paths]
    if len(set(p.casefold() for p in normalized)) != len(normalized):
        raise ValueError('invalid_native_artifacts')
    total = 0
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_STORED) as z:
        for path in normalized:
            data, _ = (read_artifact or client.get_artifact)(thread_id, path)
            total += len(data)
            if len(data) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                raise ValueError('native_artifact_too_large')
            z.writestr(_source(path), data)
    if not text.strip() and not normalized:
        raise ValueError('native_empty_result')
    raw = archive.getvalue()
    (directory/'artifacts.zip').write_bytes(raw)
    return {'result': text, 'metrics': metrics, 'presented': normalized,
            'checkpoint_id': checkpoint['checkpoint_id'],
            'archive_sha256': hashlib.sha256(raw).hexdigest()}


def main():
    packet_path = Path(sys.argv[1]).resolve(strict=True)
    packet = json.loads(packet_path.read_text(encoding='utf8'))
    out = packet_path.parent/'completion.json'
    value = {k: packet[k] for k in ('binding', 'thread_id', 'execution_id')}
    value['schema_version'] = 1
    stage = 'runtime_loading'
    try:
        from deerflow.config.paths import get_paths
        from embedded_runtime import open_embedded_runtime
        with open_embedded_runtime(data_dir=packet_path.parent/'native', owner_id=packet['owner_id'],
                thread_id=packet['thread_id'], model_name=packet['model_name'],
                api_key=os.environ.get('VAA_EMBEDDED_API_KEY', ''), base_url=packet['base_url']) as client:
            stage = 'native_execution'
            uploads = get_paths().sandbox_uploads_dir(packet['thread_id'], user_id=packet['owner_id'])
            methods = stage_video_methods(uploads)
            message = json.dumps({'system_instructions':packet['system'] + video_method_guidance(methods),
                                  'user_request':packet['prompt']}, ensure_ascii=False)
            events = client.stream(message, thread_id=packet['thread_id'],
                                   user_id=packet['owner_id'], user_role='user')
            def read_artifact(thread_id, path):
                if thread_id != packet['thread_id']:
                    raise ValueError('artifact_scope_changed')
                _source(path)
                actual = get_paths().resolve_virtual_path(thread_id,path,user_id=packet['owner_id'])
                # SDK get_artifact uses unbounded read_bytes and follows links.
                # Reuse native path mapping, then the existing bounded stable reader.
                return _read(actual,MAX_FILE_BYTES), 'application/octet-stream'
            value.update(collect_completion(client, packet['thread_id'], events, packet_path.parent,
                                            read_artifact=read_artifact, video_method_paths=methods))
        # Closing SQLite and native lease is part of completion, before receipt.
        value['state'] = 'success'
    except Exception as exc:
        status = getattr(exc, 'status_code', None)
        code = (str(exc) if isinstance(exc, EmbeddedModelFailure)
                else MODEL_FAILURE_CODES.get(status, 'embedded_execution_failed'))
        if isinstance(exc, (ImportError, ModuleNotFoundError)):
            code = 'embedded_component_missing'
        # Provider exception text can contain URLs, prompts or credentials.
        value.update(state='failed', reason=code, failure_stage=stage,
                     failure_type=type(exc).__name__)
    _atomic(out, value)


if __name__ == '__main__':
    main()
