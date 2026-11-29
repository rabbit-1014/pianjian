"""Two bounded material tools over the existing writer and immutable source.

This is not a second job system. The normal native client still dispatches every
model call; the existing ledger must explicitly admit each post-read continuation.
"""
import copy
import hashlib
import json
import logging
import math
import time

from bridge_contract import BridgeError, atomic, digest
from goal_strategy import prompt
from task_source_access import SourceAccess

MAX_MATERIAL_READS = 4


def validate_read_evidence(solution, receipt):
    """A tool cannot cite a segment the writer never received."""
    included = set(receipt['coverage']['included_indexes'])
    def check(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == 'evidence' and isinstance(child, list) and set(child) - included:
                    raise BridgeError('task_evidence_not_read')
                check(child)
        elif isinstance(value, list):
            for child in value:
                check(child)
    check(solution['tool_calls'])


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BridgeError('task_read_duplicate_key')
        result[key] = value
    return result


def read_request(raw):
    try:
        value = json.loads(raw, object_pairs_hook=_unique,
            parse_constant=lambda _: (_ for _ in ()).throw(BridgeError('task_read_invalid_number')))
    except (ValueError, TypeError) as exc:
        raise BridgeError('task_read_invalid_reply') from exc
    if not isinstance(value, dict) or 'action' not in value:
        return None
    if set(value) != {'action', 'arguments'} or not isinstance(value['arguments'], dict):
        raise BridgeError('task_read_request_invalid')
    args = value['arguments']
    if value['action'] == 'read_source':
        if (not args or set(args) - {'full', 'queries', 'indexes'}
                or type(args.get('full', False)) is not bool
                or not isinstance(args.get('queries', []), list) or len(args.get('queries', [])) > 8
                or any(not isinstance(q, str) or not q.strip() or len(q) > 300 for q in args.get('queries', []))
                or not isinstance(args.get('indexes', []), list) or len(args.get('indexes', [])) > 80
                or any(type(i) is not int or i < 1 for i in args.get('indexes', []))
                or not (args.get('full') or args.get('queries') or args.get('indexes'))):
            raise BridgeError('task_read_request_invalid')
    elif value['action'] == 'inspect_frames':
        if (set(args) != {'times', 'question'} or not isinstance(args['times'], list)
                or not 1 <= len(args['times']) <= 3
                or any(type(t) not in (int, float) or not math.isfinite(t) or t < 0 for t in args['times'])
                or not isinstance(args['question'], str) or not args['question'].strip()
                or len(args['question']) > 1000):
            raise BridgeError('task_read_request_invalid')
    else:
        raise BridgeError('task_read_action_unavailable')
    return value


def execute_task(identity, material, request, binding, ledger, client, directory,
                 *, frame_access=None, on_frame_result=None, extras_override=None):
    access = SourceAccess(material)
    selected = access.initial(request)
    catalog = access.overview()
    source = copy.deepcopy(material)
    if extras_override:
        source['supplementary_context_untrusted'] = extras_override
    policy = binding['goal_policy']
    base = json.loads(prompt(request, binding['source_sha256'], source,
        tools=tuple(policy['tools']), tool_descriptors=policy['tools'], response_version=3, request_last=True))
    included = {segment['evidence_index']: segment for segment in selected['segments']}
    reads, seen, frame_result = [], set(), None
    model_seconds, started = 0.0, time.monotonic()
    directory.mkdir(parents=True, exist_ok=True)

    def checkpoint():
        ledger.material(identity)
        if ledger.get(identity)['state'] == 'cancelled':
            raise BridgeError('cancelled')
        if frame_result and frame_result.get('state') == 'available':
            frame_access.validate(identity)

    for turn in range(MAX_MATERIAL_READS + 1):
        checkpoint()
        payload = copy.deepcopy(base)
        payload['source_material_untrusted']['transcription']['segments'] = [included[i] for i in sorted(included)]
        coverage = {'kind': 'full' if len(included) == catalog['segment_count'] else 'partial',
                    'total_segments': catalog['segment_count'], 'included_indexes': sorted(included),
                    'absence_is_not_evidence': True}
        can_inspect = frame_access is not None
        scope_reader = getattr(frame_access, 'binding', None)
        if callable(scope_reader):
            scope = scope_reader(identity)
            can_inspect = scope.get('allow_local_video_read') is True and scope.get('allow_model_images') is True
        payload['material_access'] = {
            'coverage': coverage, 'initial_selection': selected.get('selection'),
            'catalog_columns': ['evidence_index', 'start', 'end', 'preview'],
            'catalog': ([] if coverage['kind'] == 'full' else [[s['evidence_index'], s['start'], s['end'], s['preview'][:18]]
                         for s in catalog['segments']]),
            'completed_reads': [{**read, 'result': ({'state': read['result'].get('state'),
                'observation_in': 'frame_observations_untrusted'} if read['action'] == 'inspect_frames'
                else read['result'])} for read in reads], 'reads_remaining': MAX_MATERIAL_READS - turn,
            'frame_observations_untrusted': frame_result,
            'read_tools': {
                'read_source': {'full': 'true取全部原文', 'queries': '原文检索词数组', 'indexes': '原绝对段号数组'},
                'inspect_frames': {'available': can_inspect and frame_result is None,
                    'times': '与问题相关的秒数，最多3个，不作三等分采样', 'question': '需看清的具体内容'}},
            'read_reply': {'action': 'read_source 或 inspect_frames', 'arguments': '仅对应参数'},
            'rules': ('直接可答就返回原response_schema，不为调用而调用。需要更多材料才单独返回read_reply，'
                      '本轮不要同时写成品。partial只是已读部分；没检索到不表示原视频没有。'
                      '整篇要求、跨段限定或排他结论需要足够覆盖，必要时read_source full=true。'
                      '原段号是完整母版的位置，不按当前子集重编号。画面观察未核实，不等于自己看过原片。'
                      '工具evidence只能引用included_indexes内已取得的原段，目录预览不算已读，需先扩读。'
                      '看帧仅可一次批量，不能把离散帧说成连续过程；需展示取得的原帧时可用[[FRAME:frame_id]]。'
                      '读取预算为0时交付能确认的部分并保留必要缺口，不补造完成。')}
        if not reads and coverage['kind'] == 'full' and not can_inspect:
            # Every source segment is present and no other material is authorized.
            # Reuse the established direct prompt instead of offering no-op reads.
            payload.pop('material_access')
        payload['user_request'] = payload.pop('user_request')
        atomic(directory / f'task-request-{turn + 1}.json', payload)
        before = time.monotonic()
        reply = client.chat.completions.create(model=policy['generation_provider']['model'],
            messages=[{'role': 'user', 'content': json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(',', ':'))}])
        model_seconds += time.monotonic() - before
        checkpoint()
        raw = reply.choices[0].message.content
        if not isinstance(raw, str) or len(raw) > 240_000:
            raise BridgeError('task_read_invalid_reply')
        (directory / f'task-reply-{turn + 1}.json').write_text(raw, encoding='utf-8')
        reply_hash = hashlib.sha256(raw.encode()).hexdigest()
        ledger.update(identity, task_last_reply_sha256=reply_hash, task_generation_turns=turn + 1,
                      task_generation_seconds=model_seconds)
        action = read_request(raw)
        if action is None:
            receipt = {'version': 1, 'coverage': coverage, 'reads': reads, 'frame_result': frame_result,
                       'generation_turns': turn + 1, 'generation_seconds': model_seconds,
                       'elapsed_seconds': time.monotonic() - started, 'initial_selection': selected.get('selection')}
            atomic(directory / 'task-access.json', receipt)
            ledger.update(identity, task_access_sha256=digest(receipt), model_seconds=model_seconds)
            return raw, receipt
        if turn == MAX_MATERIAL_READS or digest(action) in seen:
            raise BridgeError('task_material_read_limit_or_duplicate')
        seen.add(digest(action))
        checkpoint()
        if action['action'] == 'read_source':
            result = access.read(**action['arguments'])
            included.update({s['evidence_index']: s for s in result['segments']})
            public_result = {k: v for k, v in result.items() if k not in {'segments', 'transcription', 'source_evidence'}}
        else:
            if frame_result is not None:
                raise BridgeError('task_frame_request_already_completed')
            try:
                result = ({'state': 'permission_missing', 'error_code': 'task_frame_permission_missing'}
                          if frame_access is None else frame_access.inspect(identity, material, **action['arguments']))
            finally:
                metrics = getattr(frame_access, 'metrics', None)
                if callable(metrics):
                    try:
                        measured = metrics(identity)
                        ledger.update(identity, task_frame_metrics=measured, vision_model_calls=measured['calls'])
                    except Exception:  # noqa: BLE001 -- diagnostics cannot replay or mask an external outcome
                        logging.getLogger(__name__).warning('Task frame accounting unavailable')
            frame_result, public_result = result, result
            if result.get('state') == 'available' and on_frame_result is not None:
                on_frame_result(identity, material, result)
        checkpoint()
        read = {'action': action['action'], 'arguments': action['arguments'], 'result': public_result}
        atomic(directory / f'task-read-{turn + 1}.json', read)
        reads.append(read)
        ledger.prepare_material_continuation(identity, {'request_id': identity, 'owner': binding['owner'],
            'source_sha256': binding['source_sha256'], 'previous_reply_sha256': reply_hash,
            'action': action['action'], 'result_sha256': digest(read)})
    raise BridgeError('task_material_read_limit_or_duplicate')
