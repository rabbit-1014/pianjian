import importlib.util
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx

BACKEND=Path(__file__).resolve().parents[1]/'backend'
sys.path.insert(0,str(BACKEND))


class Settings:
    def __init__(self): self.key=''
    def configured(self): return bool(self.key)
    def read_key(self): return self.key
    def save_key(self,key): self.key=key


def test_production_note_followup_and_saved_edit_use_desktop_key(tmp_path, monkeypatch):
    from desktop_service import production_factory

    monkeypatch.setenv('VAA_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('VAA_RESOURCE_DIR', str(BACKEND.parent))
    monkeypatch.setenv('TEMP', str(tmp_path))
    monkeypatch.setenv('TMP', str(tmp_path))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'unrelated-environment-key')
    monkeypatch.syspath_prepend(str(BACKEND / 'app'))

    import deepseek_native_provider
    from video_action_agent import content_intake
    from video_action_agent.local_transcriber import MODELS, PARAMETERS, SOFTWARE
    from video_action_agent.source_candidate_bundle import save_bundle

    bvid = 'BV1Test12345'
    proof = {
        'bvid': bvid, 'page': 1, 'cid': 7238905,
        'part_title': '任务规划示例', 'collection_title': '任务规划示例',
        'duration_seconds': 20.0, 'stream_duration_seconds': 20.0,
        'observed_at': '2026-09-27T05:52:17+00:00', 'access_mode': 'anonymous_public_client',
        'identity_evidence': 'view.pages + exact page_index/cid request + CDN path CID',
        'browser_session_ref': None,
    }
    transcription = {
        'kind': 'audio_transcription', 'audio_sha256': 'a'*64, 'asr_input_sha256': 'b'*64,
        'asr_input_encoding': 'pcm_f32le_16000_mono', 'asr_input_hash_basis': 'actual_worker_array',
        'duration': 20.0, 'models': MODELS, 'software': SOFTWARE,
        'timestamp_kind': 'vad_segment', 'parameters': PARAMETERS,
        'chunk_manifest': [{'index': 0, 'start_sample': 0, 'end_sample': 320000,
            'start': 0.0, 'end': 20.0, 'asr_input_sha256': 'b'*64,
            'status': 'speech_recognized', 'segment_count': 1, 'asr_seconds': 0.1,
            'diagnostic_file': 'controlled-fixture'}],
        'chunk_coverage': {'kind': 'all_input_samples_processed', 'total_sample_count': 320000,
                           'chunk_count': 1, 'empty_chunk_count': 0},
        'time_origin': 'local_audio_first_decoded_sample', 'automatically_verified_truth': False,
        'segments': [{'start': 1.0, 'end': 3.0, 'text': '先列出任务目标，四十分钟后复盘。'}],
    }

    def fixture_capture(source, output, **options):
        assert bvid in source and options['allow_local_audio_read']
        return save_bundle({'schema_version': 1, 'state': 'unverified_source_candidate',
            'acquisition': 'live_anonymous_audio', 'formal_task': False, 'completed': False,
            'source_envelope': {'schema_version': 1, 'source_evidence': proof,
                                'transcription': transcription}}, output)

    note = '# 任务规划\n\n先列出任务目标，四十分钟后复盘。'
    after_save = '# 我的任务规划\n\n先列出任务目标，四十分钟后复盘。'
    answer = '# 何时复盘\n\n四十分钟后。'
    calls = []
    selections = []

    class Transport:
        def open(self, request):
            assert str(request.url) == deepseek_native_provider.ENDPOINT
            assert request.headers['Authorization'] == 'Bearer saved-desktop-fixture-key'
            data = json.loads(request.content)
            assert data['model'] == deepseek_native_provider.MODEL
            assert data['response_format'] == {'type': 'json_object'}
            system, user = [message['content'] for message in data['messages']]
            if data['thinking'] == {'type': 'disabled'}:
                assert data['max_tokens'] == 384 and 'reasoning_effort' not in data
                context = json.loads(user)
                if len(selections) < 2:
                    assert context['source']['title'] == '任务规划示例'
                    assert '四十分钟后' in context['source']['excerpt']
                    if len(selections) == 1:
                        assert context['recent_dialogue'][0]['markdown'] == after_save
                else:
                    assert set(context) == {'task', 'request'}
                assert 'think-woop' in system and 'brief-to-script' in system
                assert '系统侧' in system and '内容侧' in system and 'case-hardening' in system
                assert 'Describe the obstacle' not in system and '## 编辑约束与优先级' not in system
                selection = (['think-woop'], [], ['humanizer-zh'])[len(selections)]
                selections.append(user)
                content = {'skill_ids': selection}
                raw = {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(content)}}]}
                return httpx.Response(200, json=raw)
            calls.append(user)
            if len(calls) <= 2:
                assert '先列出任务目标' in user
                assert all(name in system for name in ('explain-concept', 'extract-instructions', 'key-assumptions-check'))
                if len(calls) == 1:
                    assert 'WOOP (Mental Contrasting with Implementation Intentions)' in system
                    assert 'WOOP Card' in system
                    assert '# Brief to Script' not in system
                else:
                    assert '我的任务规划' in user
                    assert 'WOOP (Mental Contrasting with Implementation Intentions)' not in system
                content = {'goal': '处理任务规划内容', 'success_criteria': ['准确引用原意'],
                           'proposed_deliverable': 'Markdown', 'status': 'ready', 'gaps': [],
                           'markdown': note if len(calls) == 1 else answer, 'tool_calls': []}
            else:
                assert '我的任务规划' in user
                assert '## 编辑约束与优先级' in system
                assert 'visual-explainer' not in system
                content = {'edits': [{'line_id': 'L0001', 'after': '# 改好的任务规划'}]}
            raw = {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(content)}}]}
            return httpx.Response(200, json=raw)

    monkeypatch.setattr(content_intake, 'capture', fixture_capture)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(deepseek_native_provider, 'AsyncClient',
        lambda **kwargs: real_client(transport=httpx.MockTransport(Transport().open), **kwargs))
    settings = Settings()
    settings.save_key('saved-desktop-fixture-key')
    origin = 'http://127.0.0.1:19551'
    app, close = production_factory(tmp_path, origin, settings)

    def wait(read, state):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            value = read()
            if value and value['state'] in {state, 'failed', 'interrupted', 'canceled'}:
                assert value['state'] == state, value
                return value
            time.sleep(.02)
        raise AssertionError('desktop fixture timed out')

    try:
        with TestClient(app, base_url=origin) as client:
            assert client.post('/api/bridge/session', json={'token': app.state.local_session}).status_code == 200
            assert client.get('/api/bridge/state').json()['platform_runtime']['ready'] is True
            assert app.state.outputs._platform_policy is None
            body = {'request_id': str(uuid4()), 'source': f'https://www.bilibili.com/video/{bvid}',
                    'user_request': '按照视频做一张应对拖延的 WOOP 练习卡。', 'allow_local_audio_read': True,
                    'allow_model_text': True}
            result = client.post('/api/bridge/flows', json=body)
            assert result.status_code == 200, result.text
            flow_id = result.json()['flow_id']
            flow = wait(lambda: next(row for row in client.get('/api/bridge/state').json()['flows']
                                     if row['flow_id'] == flow_id), 'available')
            job = flow['notes_job_id']

            def read(identity):
                r = client.get('/api/bridge/outputs/' + identity)
                assert r.status_code == 200, r.text
                return r.json()

            def wait_output(identity):
                wait(lambda: next((row for row in client.get('/api/bridge/state').json()['jobs']
                                   if row['job_id'] == identity), None), 'available')
                return read(identity)

            def skill_receipt(identity):
                ledger_path = tmp_path / 'native-engine' / 'notes' / '.native-jobs' / (identity + '.json')
                return json.loads(ledger_path.read_bytes())['task_skill_selection']

            initial = read(job)
            assert initial['result']['markdown'] == note
            assert initial['generation_model'] == deepseek_native_provider.MODEL
            assert initial['model_calls'] == 2
            assert skill_receipt(job) == {'status': 'selected', 'skill_ids': ['think-woop'], 'calls': 1}
            saved = client.post('/api/bridge/documents', json={'job_id': job, 'request_id': str(uuid4()),
                'expected_parent_fingerprint': initial['revision']['record_fingerprint'], 'markdown': after_save})
            assert saved.status_code == 200, saved.text
            assert read(job)['result']['markdown'] == after_save
            fingerprint = saved.json()['revision']['record_fingerprint']
            assert len(calls) == len(selections) == 1
            child = str(uuid4())
            submitted = client.post('/api/bridge/outputs', json={'request_id': child, 'source_id': flow['source_job_id'],
                'user_request': '什么时候复盘？', 'output_kind': 'source_answer', 'allow_model_text': True,
                'followup': {'parent_job_id': job, 'expected_parent_fingerprint': fingerprint}})
            assert submitted.status_code == 200, submitted.text
            followup = wait_output(child)
            assert followup['result']['markdown'] == answer
            overview = app.state.outputs.overview()['jobs']
            assert next(row for row in overview if row['job_id'] == child)['followup'] == {
                'parent_job_id': job, 'expected_parent_fingerprint': fingerprint}
            assert skill_receipt(child) == {'status': 'none', 'skill_ids': [], 'calls': 1}
            revised_id = str(uuid4())
            revised = client.post('/api/bridge/revisions', json={'parent_job_id': job, 'request_id': revised_id,
                'expected_parent_fingerprint': fingerprint, 'instruction': '只润色标题，改成改好的任务规划。',
                'allow_model_text': True})
            assert revised.status_code == 200, revised.text
            result = wait_output(revised_id)
            assert result['result']['markdown'] == after_save.replace('我的任务规划', '改好的任务规划')
            overview = next(row for row in app.state.outputs.overview()['jobs'] if row['job_id'] == revised_id)
            assert overview['revision_instruction'] == '只润色标题，改成改好的任务规划。'
            assert 'followup' not in overview
            assert skill_receipt(revised_id) == {'status': 'selected', 'skill_ids': ['humanizer-zh'], 'calls': 1}
            assert '只润色标题' in selections[-1] and 'WOOP' not in selections[-1]
            downloaded = client.get(f'/api/bridge/notes/{revised_id}/download')
            assert downloaded.status_code == 200 and downloaded.content.decode() == result['result']['markdown']
            assert read(job)['result']['markdown'] == after_save
            assert len(calls) == len(selections) == 3 and not (tmp_path / 'local-agent').exists()
    finally:
        close()


def service(tmp_path):
    from desktop_service import create_service
    reader=tmp_path/'reader'; reader.mkdir()
    (reader/'index.html').write_text('<html>real compiled reader placeholder</html>')
    calls=[]
    def factory(data_dir,origin,settings):
        calls.append((data_dir,origin))
        app=FastAPI(); app.state.local_session='owned-product-session'
        @app.get('/api/bridge/state')
        def state(): return {'sources':[], 'jobs':[]}
        return app,lambda:None
    settings=Settings()
    return create_service(tmp_path/'data',reader,origin='http://127.0.0.1:19551',
        factory=factory,settings=settings),settings,calls


def test_first_run_no_model_call_and_same_origin_config(tmp_path):
    app,settings,calls=service(tmp_path)
    with TestClient(app,base_url='http://127.0.0.1:19551') as client:
        response=client.get('/')
        assert response.status_code==200 and 'DeepSeek' in response.text
        assert calls==[]
        assert client.post('/desktop/settings',json={'api_key':'fixture'},
            headers={'Origin':'https://outside.invalid'}).status_code==403
        assert client.post('/desktop/settings',json={'api_key':'fixture'},
            headers={'Origin':'http://127.0.0.1:19551'}).status_code==200
        assert settings.read_key()=='fixture'
        assert 'fixture' not in client.get('/desktop/settings').text
        assert calls==[]


class SettingsMarkup(HTMLParser):
    def __init__(self, content):
        super().__init__()
        self.elements={}
        self.details=[]
        self.feed(content)

    def handle_starttag(self, tag, attrs):
        attrs=dict(attrs)
        if 'id' in attrs:
            self.elements[attrs['id']]={'tag':tag, **attrs}
        if tag=='details':
            self.details.append(attrs)


def test_first_run_focuses_on_connecting_without_old_data_maintenance(tmp_path):
    app,settings,calls=service(tmp_path)
    with TestClient(app,base_url='http://127.0.0.1:19551') as client:
        response=client.get('/')
        html=response.text
        markup=SettingsMarkup(html)
        assert '<h1>连接 DeepSeek</h1>' in html
        assert '保存并开始' in html
        assert '数据与费用' not in html
        assert 'href="https://platform.deepseek.com/api_keys"' in html
        assert markup.elements['key']['type']=='password'
        assert 'value' not in markup.elements['key']
        assert markup.elements['key-toggle']['type']=='button'
        assert markup.elements['save-status']['aria-live']=='polite'
        assert markup.elements['key']['aria-describedby']=='key-help save-status'
        assert markup.details==[]
        assert 'choose' not in markup.elements
        assert '/desktop/import/preview' not in html
        assert response.headers['cache-control']=='no-store'
        assert calls==[] and not settings.configured()


def test_saved_settings_offer_key_update_without_maintenance(tmp_path):
    app,settings,calls=service(tmp_path)
    settings.key='do-not-echo-stored-secret'
    with TestClient(app,base_url='http://127.0.0.1:19551') as client:
        client.get('/')
        response=client.get('/desktop/settings')
        html=response.text
        markup=SettingsMarkup(html)
        assert '<h1>设置</h1>' in html
        assert '保存修改' in html and markup.elements['settings-close']['href']=='/'
        assert '已保存 DeepSeek 密钥' in html
        assert 'do-not-echo-stored-secret' not in html
        assert 'value' not in markup.elements['key']
        assert markup.details==[]
        assert 'choose' not in markup.elements
        assert '/desktop/import/' not in html


def test_unreadable_key_stays_recoverable_on_entry_and_settings(tmp_path):
    from desktop_config import SettingsError
    app,settings,calls=service(tmp_path)
    def unreadable():
        raise SettingsError('model_key_unreadable')
    settings.configured=unreadable
    with TestClient(app,base_url='http://127.0.0.1:19551') as client:
        for path in ('/','/desktop/settings'):
            response=client.get(path)
            assert response.status_code==200
            assert '原密钥无法读取，请重新填写。已保存内容仍保留。' in response.text
            assert 'choose' not in SettingsMarkup(response.text).elements
        assert calls==[]


def test_settings_script_handles_visibility_busy_success_and_save_errors(tmp_path):
    app,settings,calls=service(tmp_path)
    with TestClient(app,base_url='http://127.0.0.1:19551') as client:
        first_html=client.get('/').text
        settings.key='synthetic-stored-placeholder'
        saved_html=client.get('/desktop/settings').text
    # Execute the actual emitted script without a browser, provider, or real key.
    harness=r'''
const assert=require('node:assert/strict');
const vm=require('node:vm');
const input=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
(async()=>{
for(const outcome of ['ok','http','network']){
  const elements=Object.fromEntries(Object.entries(input.elements).map(([id,attrs])=>[id,{
    ...attrs,type:attrs.type,value:'synthetic-placeholder',disabled:false,textContent:'',
    setAttribute(name,value){this[name]=value;},removeAttribute(name){delete this[name];},focus(){}
  }]));
  elements.save.textContent=input.save_label;
  let finish,requests=0;
  const pending=new Promise((resolve,reject)=>{finish=()=>outcome==='network'?reject(new Error('private failure')):resolve({ok:outcome==='ok'});});
  const location={href:''};
  const handlers={};
  const context={document:{querySelector:selector=>elements[selector.slice(1)]||null,
    addEventListener:(name,handler)=>{handlers[name]=handler;}},location,
    fetch:async(url,options)=>{
      requests++;
      assert.equal(url,'/desktop/settings');
      assert.equal(options.method,'POST');
      assert.deepEqual(JSON.parse(options.body),{api_key:'synthetic-placeholder'});
      return pending;
    }};
  vm.runInNewContext(input.script,context);
  assert.equal(requests,0);
  if(elements['settings-close']){
    for(const event of [{key:'Escape'}, {key:'ArrowLeft',altKey:true}]){
      let prevented=false;
      handlers.keydown({...event,preventDefault(){prevented=true;}});
      assert.equal(prevented,true);
      assert.equal(location.href,'/');
      location.href='';
    }
    handlers.click({target:{closest:()=>true}});
    assert.equal(location.href,'');
    handlers.click({target:{closest:()=>null}});
    assert.equal(location.href,'/');
    location.href='';
    assert.equal(requests,0);
  }else{
    assert.equal(handlers.keydown,undefined);
    assert.equal(handlers.click,undefined);
  }
  elements['key-toggle'].onclick();
  assert.equal(elements.key.type,'text');
  assert.equal(elements['key-toggle']['aria-pressed'],'true');
  elements['key-toggle'].onclick();
  assert.equal(elements.key.type,'password');
  assert.equal(elements['key-toggle']['aria-pressed'],'false');
  const saving=elements.form.onsubmit({preventDefault(){}});
  assert.equal(requests,1);
  assert.equal(elements.save.disabled,true);
  assert.equal(elements.key.disabled,true);
  assert.equal(elements.save.textContent,'正在保存…');
  assert.equal(elements.form['aria-busy'],'true');
  await elements.form.onsubmit({preventDefault(){}});
  assert.equal(requests,1);
  finish();
  await saving;
  if(outcome==='ok'){
    assert.equal(location.href,'/');
    assert.equal(elements.key.value,'');
    assert.equal(elements.key.type,'password');
  }else{
    assert.equal(location.href,'');
    assert.match(elements['save-status'].textContent,/未能保存/);
    assert.equal(elements.key.value,'synthetic-placeholder');
    assert.equal(elements.key.disabled,false);
    assert.equal(elements.save.disabled,false);
    assert.equal(elements.save.textContent,input.save_label);
    assert.equal(elements.form['aria-busy'],'false');
    assert.equal(elements['save-status']['data-state'],'error');
  }
}
})().catch(error=>{console.error(error);process.exitCode=1;});
'''
    for html,label in ((first_html,'保存并开始'),(saved_html,'保存修改')):
        script='\n'.join(re.findall(r'<script>(.*?)</script>',html,re.S))
        result=subprocess.run(['node','-e',harness],input=json.dumps({
            'script':script,'elements':SettingsMarkup(html).elements,'save_label':label}),
            text=True,capture_output=True,timeout=15)
        assert result.returncode==0, result.stdout+result.stderr
    assert calls==[]


def test_actual_reader_bootstraps_owned_product_after_settings(tmp_path):
    app,settings,calls=service(tmp_path); settings.key='placeholder'
    with TestClient(app,base_url='http://127.0.0.1:19551') as client:
        for _ in range(100):
            response=client.get('/')
            if 'real compiled reader' in response.text: break
            time.sleep(.01)
        assert 'real compiled reader' in response.text
        assert len(calls)==1
        assert client.cookies.get('vaa_purpose_session')=='owned-product-session'
        assert client.get('/api/bridge/state').json()=={'sources':[],'jobs':[]}
        assert calls[0][1]=='http://127.0.0.1:19551'


def test_import_requires_explicit_preview_then_confirmation_and_preserves_key(tmp_path,monkeypatch):
    import desktop_import
    import desktop_library
    from uuid import uuid4
    source_id,output_id=str(uuid4()),str(uuid4())
    committed=[]
    monkeypatch.setattr(desktop_library,'can_switch_import',lambda _:True)
    monkeypatch.setattr(desktop_library,'select_import',lambda root,target:committed.append(target))
    monkeypatch.setattr(desktop_import,'scan',lambda root:{'sources':[{'source_id':source_id}],
        'outputs':[{'job_id':output_id}],'rejected_counts':{'unsupported_import_kind':2}})
    monkeypatch.setattr(desktop_import,'inspect_import',lambda *a,**kw:{'selection_sha256':'a'*64,
        'included_source_ids':[source_id],'included_output_ids':[output_id],'files':[{'bytes':12}]})
    def commit(root,target,**kw):
        assert kw['expected_selection_sha256']=='a'*64
        target.mkdir(parents=True)
        return {'imported_source_ids':[source_id],'imported_output_ids':[output_id]}
    monkeypatch.setattr(desktop_import,'commit_import',commit)
    app,settings,calls=service(tmp_path)
    settings.key='retained-fixture'
    origin='http://127.0.0.1:19551'
    with TestClient(app,base_url=origin) as client:
        client.get('/desktop/settings')
        # Establish app-owned session through the entry first.
        client.get('/')
        response=client.post('/desktop/import/commit',json={'preview_id':'not-reviewed'},headers={'Origin':origin})
        assert response.status_code==409
        preview=client.post('/desktop/import/preview',json={'source_root':str(tmp_path/'old')},headers={'Origin':origin})
        assert preview.status_code==200
        assert preview.json()['skipped_count']==2
        assert committed==[]
        accepted=client.post('/desktop/import/commit',json={'preview_id':preview.json()['preview_id']},headers={'Origin':origin})
        assert accepted.status_code==200
        assert accepted.json()['restart_required'] is True
        assert settings.read_key()=='retained-fixture' and len(committed)==1
        assert client.get('/api/bridge/state').status_code==503
