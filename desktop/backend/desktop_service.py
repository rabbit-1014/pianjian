"""App-owned loopback service. The packaged reader and APIs share one origin."""
from contextlib import asynccontextmanager
from functools import partial
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import threading
from urllib.parse import urlsplit

# Runtime resources stay unchanged; child interpreters inherit this policy too.
sys.dont_write_bytecode=True
os.environ['PYTHONDONTWRITEBYTECODE']='1'

# Resolve only our installed sibling modules, including isolated Python (-I).
sys.path.insert(0,str(Path(__file__).resolve().parent))

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles

from desktop_config import ModelSettings, SettingsError, SpeechSettings
import desktop_import
import desktop_library
from uuid import uuid4


STYLE = '''
:root{color-scheme:light;--vaa-ink:#202631;--vaa-muted:#5D6673;--vaa-line:#E2E6ED;--vaa-surface:#FFFFFF;--vaa-sidebar:#F6F7F9;--vaa-canvas:#F1F3F6;--vaa-blue:#3155D9;--vaa-blue-dark:#2444B9;--vaa-error:#A12A25}
*{box-sizing:border-box}
body{font:14px/1.6 "Segoe UI Variable Text","Segoe UI","Microsoft YaHei UI",sans-serif;color:var(--vaa-ink);background:var(--vaa-surface);margin:0}
::selection{background:#DCE4FF;color:var(--vaa-ink)}
.app-header{height:64px;display:flex;align-items:center;padding:0 32px;background:var(--vaa-sidebar);border-bottom:1px solid var(--vaa-line);font-size:16px;font-weight:600}
main{max-width:640px;margin:0 auto;padding:48px 32px 64px;overflow-wrap:anywhere}
h1{font-size:28px;line-height:1.3;font-weight:600;margin:0 0 12px;text-wrap:balance}
h2{font-size:20px;line-height:1.4;font-weight:600;margin:32px 0 8px}
p{color:var(--vaa-muted);margin:0 0 16px}
a{color:var(--vaa-blue);text-underline-offset:3px}a:hover{color:var(--vaa-blue-dark)}a:active{color:var(--vaa-ink)}
label{display:block;font-weight:600;margin:24px 0 8px}
input{min-width:0;width:100%;height:40px;padding:8px 12px;border:1px solid var(--vaa-line);border-radius:8px;font:inherit;color:var(--vaa-ink);background:var(--vaa-surface);caret-color:var(--vaa-blue)}
input::placeholder{color:var(--vaa-muted);opacity:1}input:hover{border-color:var(--vaa-muted)}input:focus{border-color:var(--vaa-blue)}
button{min-height:40px;background:var(--vaa-blue);color:white;border:1px solid transparent;padding:8px 16px;border-radius:8px;font:inherit;font-weight:600;cursor:pointer}
button:hover{background:var(--vaa-blue-dark)}button:active{background:#1E399B}
button:disabled{cursor:wait;opacity:.65}input:disabled{background:var(--vaa-sidebar);color:var(--vaa-muted)}
button:focus-visible,a:focus-visible,input:focus-visible{outline:2px solid var(--vaa-blue);outline-offset:3px}
.key-entry{display:flex;gap:8px;align-items:stretch}.key-entry input{flex:1}
.secondary{background:var(--vaa-surface);color:var(--vaa-ink);border-color:var(--vaa-line);white-space:nowrap;padding:8px 16px;font-weight:400}
.secondary:hover{background:var(--vaa-sidebar);border-color:var(--vaa-muted)}.secondary:active{background:var(--vaa-canvas)}
.help{font-size:12px;color:var(--vaa-muted)}.help{margin-top:8px}
.primary{display:block;width:100%;margin-top:24px}
#save-status{min-height:1.6em;margin:12px 0 24px;font-size:14px}#save-status[data-state="error"]{color:var(--vaa-error)}
.settings-heading{display:flex;align-items:center;justify-content:space-between;gap:24px}.settings-close{display:inline-flex;align-items:center;justify-content:center;width:40px;height:40px;color:var(--vaa-ink);border-radius:8px}.settings-close:hover{background:var(--vaa-sidebar)}.connection-state{font-size:14px;color:var(--vaa-muted)}
.intro{margin-bottom:0}
[hidden]{display:none!important}
@media(max-width:600px){.app-header{padding:0 20px}main{padding:32px 20px 48px}}
@media(forced-colors:active){button,input{border:1px solid ButtonText}}
'''


def page(body, script=''):
    return '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>片笺</title><link rel="icon" href="/app-icon.png" type="image/png"><style>'+STYLE+'</style></head><body><header class="app-header">片笺</header><main>'+body+'</main><script>'+script+'</script></body></html>'


def _relay_endpoint(value):
    if not value:
        return None
    url = urlsplit(value)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.port not in {None, 443} or url.query or url.fragment
            or url.path != '/v1/audio/transcriptions'):
        raise ValueError('invalid_speech_relay_endpoint')
    return value


def production_factory(data_dir, origin, settings, *, speech_credential=None, speech_relay_endpoint=None):
    app_dir = Path(__file__).resolve().parent/'app'
    os.environ['VAA_DATA_DIR'] = str(data_dir)
    os.environ['VAA_RESOURCE_DIR'] = str(Path(__file__).resolve().parent.parent)
    directories = ('tmp',)
    if speech_credential is None and not speech_relay_endpoint:
        directories += ('recognition/tmp','recognition/cache/numba','recognition/hf-cache','recognition/model-cache')
    for relative in directories:
        (data_dir/relative).mkdir(parents=True,exist_ok=True)
    os.environ['TEMP']=str(data_dir/'tmp')
    os.environ['TMP']=str(data_dir/'tmp')
    sys.path.insert(0,str(app_dir))
    from purpose_app import build_app
    from video_action_agent.content_intake import IntakeError, capture

    live_capture = capture
    if speech_credential is not None or speech_relay_endpoint:
        from video_action_agent.siliconflow_transcriber import transcribe_siliconflow

        def live_capture(source, output, **options):
            if speech_relay_endpoint:
                return capture(source, output, transcriber=partial(transcribe_siliconflow, api_key='',
                    relay_endpoint=speech_relay_endpoint), **options)
            try:
                key = speech_credential()
            except SettingsError:
                raise IntakeError("speech_auth_failed") from None
            if not key:
                raise IntakeError("speech_key_missing")
            return capture(source, output, transcriber=partial(transcribe_siliconflow, api_key=key),
                           **options)

    app = build_app(runtime=data_dir, deepseek_credential=settings.read_key,
        platform_status=lambda: {'configured': True, 'ready': settings.configured(), 'local': True},
        platform_check=settings.configured, allowed_origin=origin,
        live_capture=live_capture, text_only=True)
    def close():
        app.state.flows.close()
        app.state.outputs.close()
        app.state.sources.close()
    return app,close


def create_service(data_dir, reader_dir, *, origin, factory=None, settings=None,
                   speech_provider='local', provisioned_speech_key='', speech_relay_endpoint=None):
    data_dir,reader_dir=Path(data_dir).resolve(),Path(reader_dir).resolve()
    data_dir.mkdir(parents=True,exist_ok=True)
    settings=settings or ModelSettings(data_dir)
    speech_credential = None
    speech_relay_endpoint = _relay_endpoint(speech_relay_endpoint)
    if speech_provider == 'siliconflow':
        if not speech_relay_endpoint:
            speech_settings = SpeechSettings(data_dir)

            def speech_credential():
                return speech_settings.read_key() or provisioned_speech_key
    elif speech_provider != 'local':
        raise ValueError('invalid_speech_provider')
    elif speech_relay_endpoint:
        raise ValueError('speech_relay_requires_cloud_speech')
    factory = factory or partial(production_factory, speech_credential=speech_credential, speech_relay_endpoint=speech_relay_endpoint)
    state={'inner':None,'error':None,'started':False,'closed':False,'close':None,
           'import_preview':None,'migrating':False,'restart_required':False,'requests':0}
    lock=threading.Lock()
    shell_token=secrets.token_urlsafe(32)

    def initialize():
        try:
            inner,close=factory(desktop_library.selected_library(data_dir),origin,settings)
            with lock:
                if state['closed']:
                    close()
                else:
                    state.update(inner=inner,close=close)
        except Exception as exc:
            # Never put provider exception text, prompts, or a key into UI/logs.
            with lock:
                state['error']=type(exc).__name__

    def start():
        with lock:
            if not state['started']:
                state['started']=True
                threading.Thread(target=initialize,daemon=True).start()

    @asynccontextmanager
    async def lifespan(app):
        yield
        with lock:
            state['closed']=True
            closer=state['close']
        if closer:
            closer()

    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)
    app.state.desktop=state
    @app.middleware('http')
    async def shell_access(request,call_next):
        if request.url.path.startswith('/desktop/'):
            if request.cookies.get('vaa_desktop_session') != shell_token:
                return JSONResponse({'detail':'local_session_required'},status_code=401)
            if request.method != 'GET' and request.headers.get('origin') != origin:
                return JSONResponse({'detail':'origin_not_admitted'},status_code=403)
        return await call_next(request)

    def settings_page(unreadable=False):
        try:
            configured=False if unreadable else settings.configured()
        except SettingsError:
            configured=False
            unreadable=True
        if configured:
            heading='''<div class="settings-heading"><h1>设置</h1><a id="settings-close" class="settings-close" href="/" aria-label="关闭设置" title="关闭设置"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg></a></div>
<p class="connection-state">已保存 DeepSeek 密钥</p>'''
        else:
            heading='<h1>连接 DeepSeek</h1><p class="intro">填写你的 API Key 即可开始使用。</p>'
        action='保存修改' if configured else '保存并开始'
        notice='原密钥无法读取，请重新填写。已保存内容仍保留。' if unreadable else ''
        notice_state='error' if unreadable else ''
        body=heading+f'''
<form id="form" aria-busy="false">
<label for="key">DeepSeek API Key</label>
<div class="key-entry"><input id="key" type="password" autocomplete="off" spellcheck="false" autocapitalize="off" required maxlength="4096" placeholder="粘贴你的 API Key" aria-describedby="key-help save-status">
<button type="button" class="secondary" id="key-toggle" aria-controls="key" aria-pressed="false" aria-label="显示密钥">显示</button></div>
<p class="help" id="key-help">还没有密钥？<a href="https://platform.deepseek.com/api_keys" target="_blank" rel="noopener noreferrer">前往 DeepSeek 获取</a></p>
<button class="primary" id="save" type="submit">{action}</button>
<p id="save-status" role="status" aria-live="polite" aria-atomic="true" data-state="{notice_state}">{notice}</p>
</form>'''
        script='''const form=document.querySelector('#form');
const key=document.querySelector('#key');
const toggle=document.querySelector('#key-toggle');
const save=document.querySelector('#save');
const status=document.querySelector('#save-status');
const saveLabel=save.textContent;
let saving=false;
toggle.onclick=()=>{const visible=key.type==='password';key.type=visible?'text':'password';
toggle.textContent=visible?'隐藏':'显示';toggle.setAttribute('aria-pressed',String(visible));
toggle.setAttribute('aria-label',visible?'隐藏密钥':'显示密钥');};
form.onsubmit=async e=>{e.preventDefault();if(saving)return;
saving=true;form.setAttribute('aria-busy','true');save.disabled=true;key.disabled=true;toggle.disabled=true;
save.textContent='正在保存…';status.textContent='正在保存密钥…';status.setAttribute('data-state','');
try{const r=await fetch('/desktop/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({api_key:key.value})});
if(!r.ok)throw Error('save_failed');
key.value='';key.type='password';status.textContent='已保存，正在打开工作台…';location.href='/';
}catch{status.textContent='未能保存，请重新尝试。若仍失败，请关闭并重新打开应用。';status.setAttribute('data-state','error');
}finally{saving=false;form.setAttribute('aria-busy','false');save.disabled=false;key.disabled=false;toggle.disabled=false;save.textContent=saveLabel;}};'''
        if configured:
            script+='''
document.addEventListener('keydown',e=>{
if(e.key==='Escape'||(e.altKey&&e.key==='ArrowLeft')){e.preventDefault();location.href='/';}});
document.addEventListener('click',e=>{if(!e.target.closest('main'))location.href='/';});
'''
        response=HTMLResponse(page(body,script))
        response.set_cookie('vaa_desktop_session',shell_token,httponly=True,samesite='strict')
        response.headers['Cache-Control']='no-store'
        response.headers['X-VAA-Desktop-State']='setup' if not configured else 'ready'
        return response

    @app.get('/desktop/settings')
    def configuration():
        return settings_page()

    @app.post('/desktop/settings')
    async def save(request: Request):
        if int(request.headers.get('content-length','0'))>8192:
            return JSONResponse({'detail':'model_key_invalid'},status_code=400)
        try:
            body=await request.json()
            if not isinstance(body,dict) or set(body)!={'api_key'}:
                raise SettingsError('model_key_invalid')
            settings.save_key(body['api_key'])
        except (SettingsError,ValueError,TypeError):
            return JSONResponse({'detail':'model_key_save_failed'},status_code=400)
        return {'configured':True}

    @app.post('/desktop/import/preview')
    def import_preview(body:dict):
        if set(body)!={'source_root'} or not isinstance(body['source_root'],str) or len(body['source_root'])>2048:
            return JSONResponse({'detail':'invalid_import_request'},status_code=400)
        if not desktop_library.can_switch_import(data_dir):
            return JSONResponse({'detail':'library_not_empty'},status_code=409)
        try:
            inventory=desktop_import.scan(body['source_root'])
            source_ids=[row['source_id'] for row in inventory['sources']]
            output_ids=[row['job_id'] for row in inventory['outputs']]
            reviewed=desktop_import.inspect_import(body['source_root'],source_ids=source_ids,output_ids=output_ids)
        except (desktop_import.ImportError,desktop_library.LibraryError,OSError,ValueError):
            return JSONResponse({'detail':'import_not_available'},status_code=400)
        token=secrets.token_urlsafe(24)
        with lock:
            state['import_preview']={'preview_id':token,'source_root':body['source_root'],
                'source_ids':source_ids,'output_ids':output_ids,'digest':reviewed['selection_sha256']}
        return {'preview_id':token,'source_count':len(reviewed['included_source_ids']),
            'output_count':len(reviewed['included_output_ids']),
            'skipped_count':sum(inventory['rejected_counts'].values()),
            'bytes':sum(row['bytes'] for row in reviewed['files'])}

    @app.post('/desktop/import/commit')
    def import_commit(body:dict):
        with lock:
            preview=state['import_preview']
            if (set(body)!={'preview_id'} or not preview or body['preview_id']!=preview['preview_id']
                    or state['migrating'] or state['restart_required'] or state['requests']):
                return JSONResponse({'detail':'import_confirmation_required'},status_code=409)
            state['migrating']=True
        try:
            if not desktop_library.can_switch_import(data_dir):
                return JSONResponse({'detail':'library_not_empty'},status_code=409)
            (data_dir/'imports').mkdir(exist_ok=True)
            destination=data_dir/'imports'/str(uuid4())
            result=desktop_import.commit_import(preview['source_root'],destination,
                source_ids=preview['source_ids'],output_ids=preview['output_ids'],
                expected_selection_sha256=preview['digest'])
            desktop_library.select_import(data_dir,destination)
            with lock:
                state['restart_required']=state['started']
                state['import_preview']=None
            return {'imported_source_count':len(result['imported_source_ids']),
                'imported_output_count':len(result['imported_output_ids']),
                'restart_required':state['restart_required']}
        except (desktop_import.ImportError,desktop_library.LibraryError,OSError,ValueError):
            return JSONResponse({'detail':'import_not_completed'},status_code=400)
        finally:
            with lock:state['migrating']=False

    @app.get('/app-icon.png')
    def app_icon():
        icon = reader_dir / 'app-icon.png'
        if icon.is_file():
            return FileResponse(icon, media_type='image/png')
        return Response(status_code=404)

    @app.get('/')
    @app.get('/purpose.html')
    def index():
        with lock:
            if state['restart_required']:
                return HTMLResponse(page('<h1>资料已导入</h1><p>请关闭并重新打开片笺，查看已保存内容。</p>'))
        try:
            configured=settings.configured()
        except SettingsError:
            return settings_page(True)
        if not configured:
            return settings_page()
        start()
        with lock:
            inner,error=state['inner'],state['error']
        if inner is not None:
            response=FileResponse(reader_dir/'index.html')
            response.set_cookie('vaa_purpose_session',inner.state.local_session,httponly=True,samesite='strict')
            response.set_cookie('vaa_desktop_session',shell_token,httponly=True,samesite='strict')
            response.headers['Cache-Control']='no-store'
            return response
        if error:
            response=HTMLResponse(page('<h1>启动失败</h1><p>请关闭并重新打开片笺。</p>'),status_code=503)
        else:
            response=HTMLResponse(page('<h1>正在准备工作台</h1><p>首次打开需要加载本地组件，请稍候。尚未提交任务或调用模型。</p>',
                'setTimeout(()=>location.reload(),1200);'))
            response.headers['X-VAA-Desktop-State']='preparing'
        response.set_cookie('vaa_desktop_session',shell_token,httponly=True,samesite='strict')
        response.headers['Cache-Control']='no-store'
        return response

    if (reader_dir/'assets').is_dir():
        app.mount('/assets',StaticFiles(directory=reader_dir/'assets'),name='reader-assets')

    class Product:
        async def __call__(self,scope,receive,send):
            with lock:
                inner=state['inner']
                blocked=state['migrating'] or state['restart_required']
                if inner is not None and not blocked:state['requests']+=1
            if inner is None or blocked:
                await JSONResponse({'detail':'application_preparing'},status_code=503)(scope,receive,send)
            else:
                try:await inner(scope,receive,send)
                finally:
                    with lock:state['requests']-=1
    app.mount('/',Product())
    return app


def main():
    import argparse
    import uvicorn
    parser=argparse.ArgumentParser()
    parser.add_argument('--data-dir',required=True,type=Path)
    parser.add_argument('--reader-dir',required=True,type=Path)
    parser.add_argument('--port',type=int,default=0)
    args=parser.parse_args()
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    sock.bind(('127.0.0.1',args.port))
    port=sock.getsockname()[1]
    origin=f'http://127.0.0.1:{port}'
    profile = Path(__file__).resolve().parent.parent/'speech-provider'
    speech_provider = profile.read_text(encoding='ascii').strip() if profile.is_file() else 'local'
    speech_key = os.environ.pop('VAA_SILICONFLOW_API_KEY', '').strip()
    relay_profile = profile.with_name('speech-relay-url')
    speech_relay = (relay_profile.read_text(encoding='ascii').strip() if relay_profile.is_file()
                    else os.environ.pop('VAA_SPEECH_RELAY_URL', '').strip())
    app=create_service(args.data_dir,args.reader_dir,origin=origin,speech_provider=speech_provider,
                       provisioned_speech_key=speech_key,speech_relay_endpoint=speech_relay)
    config=uvicorn.Config(app,host='127.0.0.1',port=port,access_log=False,log_config=None)
    server=uvicorn.Server(config)
    def watch_parent():
        sys.stdin.buffer.read()
        server.should_exit=True
    threading.Thread(target=watch_parent,daemon=True).start()
    async def serve():
        import asyncio
        task=asyncio.create_task(server.serve(sockets=[sock]))
        while not server.started:
            if task.done():
                await task
                return
            await asyncio.sleep(.01)
        print(json.dumps({'base_url':origin}),flush=True)
        # Third-party libraries historically print HTTP headers. Keep the host's
        # control channel free of provider output/credentials.
        sys.stdout=open(os.devnull,'w',encoding='utf8')
        sys.stderr=open(os.devnull,'w',encoding='utf8')
        await task
    try:
        import asyncio
        asyncio.run(serve())
    finally:
        sock.close()


if __name__=='__main__':
    main()
