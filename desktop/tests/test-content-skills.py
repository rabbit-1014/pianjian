import json
from pathlib import Path
import sys


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend' / 'app'))


def test_content_skills_are_optional_and_receive_verified_task_context():
    from task_skills import load_selection, selection_request

    material = {
        'source_evidence': {'collection_title': '录屏教程', 'page': 1},
        'transcription': {'segments': [{'text': '第一步运行程序'}]},
    }
    turns = [{'user_request': '模拟答辩', 'markdown': '我的第一个追问是……'}]
    system, message, allowed = selection_request(
        '这里我会先解释限制。', revision=False, allow_diagram=False,
        material=material, turns=turns,
    )
    data = json.loads(message)
    assert '系统侧' in system and '内容侧' in system
    assert data['request'] == '这里我会先解释限制。'
    assert data['source']['title'] == '录屏教程'
    assert '第一步运行程序' in data['source']['excerpt']
    assert data['recent_dialogue'] == turns
    assert 'visual-explainer' not in allowed
    assert load_selection('{"skill_ids":[]}', allowed) == ([], '')

    for name in ('human-writing', 'technical-documentation', 'humanizer-zh'):
        names, guidance = load_selection(json.dumps({'skill_ids': [name]}), allowed)
        assert names == [name]
        assert '内容侧' in guidance and f'{name}/SKILL.md' in guidance
        assert guidance.endswith('正文写入协议指定字段。')

    names, guidance = load_selection('{"skill_ids":["think-argument-mapping","research-synthesis","historian"]}', allowed)
    assert names == ['think-argument-mapping', 'research-synthesis', 'historian']
    assert '系统侧' in guidance and '内容侧' in guidance


def test_content_catalog_offers_methods_for_the_requested_deliverable():
    from task_skills import load_selection, selection_request

    system, _, allowed = selection_request(
        '用三句话总结这个访谈', revision=False, allow_diagram=False,
        material={
            'source_evidence': {'collection_title': '家庭经历和性格'},
            'transcription': {'segments': [{'text': '有人把早期的习惯归因于家庭。'}]},
        },
    )
    assert '同一份视频可以有不同用途' in system
    assert '看见某一题材本身不是选用理由' in system
    assert load_selection('{"skill_ids":[]}', allowed) == ([], '')
    for name in ('causal-inference', 'ljg-relationship', 'close-reading'):
        assert name in allowed
        selected, guidance = load_selection(json.dumps({'skill_ids': [name]}), allowed)
        assert selected == [name]
        assert f'内容侧专业 Skill\n' in guidance
        assert f'方法资料 {name}/SKILL.md' in guidance


def test_domain_methods_respect_available_source_and_task_shape():
    from task_skills import load_selection, selection_request

    _, _, allowed = selection_request('这句怎么写得这么有余味', revision=False, allow_diagram=False)
    _, causal = load_selection('{"skill_ids":["causal-inference"]}', allowed)
    assert '缺数据时，指出最能区分解释的一项比较' in causal
    assert '反事实' in causal
    assert '一次只改变要比较的因素' in causal
    assert '轶事可以说明存在一种可能' in causal
    _, relation = load_selection('{"skill_ids":["ljg-relationship"]}', allowed)
    assert '你提供的最核心的东西是什么' in relation
    assert '不据一段材料推断他人的心理成因' in relation
    assert 'Step 6' not in relation and '写入 Markdown 文件' not in relation
    _, close = load_selection('{"skill_ids":["close-reading"]}', allowed)
    assert '以用户提供的原句或可核对的转写为准' in close
    assert 'Syntactic Analysis' in close


def test_role_catalog_and_optional_references_are_discoverable_and_scoped():
    import pytest
    from task_skills import _SYSTEM_CATALOG, _CONTENT_CATALOG, load_selection, selection_request

    assert not (_SYSTEM_CATALOG.keys() & _CONTENT_CATALOG.keys())
    assert {"research-synthesis", "case-hardening"} <= _SYSTEM_CATALOG.keys()
    assert {"human-writing", "humanizer-zh", "historian", "sociologist",
            "economist", "geographer", "unit-economics", "market-sizing",
            "pricing-strategy", "negotiation", "marketing-psychology",
            "joke-engineering", "scientific-critical-thinking"} <= _CONTENT_CATALOG.keys()
    system, _, allowed = selection_request("说说你的看法", revision=False, allow_diagram=False)
    assert "用户不必点名专业方法" in system
    assert "references/vocabulary.md" in system
    for name in allowed:
        ids, guidance = load_selection(json.dumps({"skill_ids": [name]}), allowed)
        assert ids == [name]
        assert f"方法资料 {name}/SKILL.md" in guidance
        assert guidance.endswith("正文写入协议指定字段。")
    ids, guidance = load_selection(json.dumps({"skill_ids": ["historian", "sociologist", "human-writing"],
        "references": {"historian": ["references/vocabulary.md"]}}), allowed)
    assert ids == ["historian", "sociologist", "human-writing"]
    assert "方法资料 historian/references/vocabulary.md" in guidance
    assert "方法资料 sociologist/references/vocabulary.md" not in guidance
    for bad in ({"historian": ["../LICENSE"]}, {"sociologist": ["references/vocabulary.md"]}):
        with pytest.raises(ValueError):
            load_selection(json.dumps({"skill_ids": ["historian"], "references": bad}), allowed)
