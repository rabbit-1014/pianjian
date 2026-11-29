'use strict';
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const { pathToFileURL, fileURLToPath } = require('node:url');
const readline = require('node:readline');
const { loadLocalSkin } = require('./local-skin.cjs');
const { ActivityAttention } = require('./activity-attention.cjs');
const { placeComposer, dragPosition, characterAnchor } = require('./overlay-placement.cjs');
const { matchesCurrentResult } = require('./result-gate.cjs');
const ROOT = path.resolve(__dirname, '..');
const ENTRY = path.join(ROOT, 'renderer', 'index.html');
const RESULT_ENTRY = path.join(ROOT, 'renderer', 'result.html');
const THEMES = path.join(ROOT, 'build', 'claude-pet', 'src', 'themes');
const PARTITION = 'video-assistant-companion';

function createCompanion({ app, BrowserWindow, ipcMain, Menu, Tray, nativeImage, screen },
  { baseUrl, resources, userData, openWorkbench, backgroundCheck }) {
  const RUNTIME = path.join(userData, 'companion');
  fs.mkdirSync(RUNTIME, { recursive: true });

  let pet, panel, resultWindow, tray, bridge, pollTimer, quitting = false, pollBusy = false, connecting = false;
  let resultInFlight = null, resultShownFor = null, resultShownData = null, autoAttemptKey = null;
  let drag = null;
  let petAnchor = null;
  let composerHeight = 80;
  let composerDraft = '';
  let panelReady;
  let submitReplyUnknown = false;
  const preferences = { preload: path.join(__dirname, 'preload.cjs'), partition: PARTITION, contextIsolation: true,
    nodeIntegration: false, sandbox: true, backgroundThrottling: true };
  const attention = new ActivityAttention(path.join(RUNTIME,'activity-attention.json'));
  let latest = { connected: false, connecting: true, connection_label: '正在连接本机',
    task: null, status: { state: 'idle', label: '粘贴链接，填写本次要求', result_id: null,
      can_cancel: false, partial: false, gaps: [] }, busy: false, submission_unknown: false, error: null };
  let nextId = 0;
  const pending = new Map();
  let commandChain = Promise.resolve();
  const allowed = new Set(['snapshot', 'connect', 'submit', 'refresh', 'cancel', 'open_result',
    'new_task', 'show_panel', 'hide_panel', 'open_platform', 'quit', 'mark_seen',
    'panel_height', 'pet_height', 'begin_drag', 'drag_pet', 'end_drag', 'pet_hit', 'show_result']);
  const nativeCommands = new Set(['show_panel','hide_panel','mark_seen','panel_height',
    'pet_height','begin_drag','drag_pet','end_drag','pet_hit','quit']);

  function rpc(command, payload = {}) {
    if (!bridge || bridge.exitCode !== null || bridge.killed || !bridge.stdin.writable) return Promise.reject(new Error('bridge_unavailable'));
    const id = ++nextId;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { pending.delete(id); reject(new Error('bridge_reply_unknown')); }, 65000);
      pending.set(id, { resolve, reject, timer, command });
      bridge.stdin.write(JSON.stringify({ id, command, payload }) + '\n', (error) => {
        if (error) { clearTimeout(timer); pending.delete(id); reject(new Error('bridge_unavailable')); }
      });
    });
  }

  function startBridge() {
    if (quitting) return;
    const backend = path.dirname(resources.service);
    bridge = spawn(resources.python, ['-B', '-X', 'utf8', path.join(backend, 'bridge_host.py'),
      baseUrl, path.join(RUNTIME, 'companion-state.json')], {
      cwd: backend, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    });
    const child = bridge;
    readline.createInterface({ input: bridge.stdout }).on('line', (line) => {
      if (line.length > 1024 * 1024) return;
      let reply;
      try { reply = JSON.parse(line); } catch { return; }
      const wait = pending.get(reply.id);
      if (!wait) return;
      clearTimeout(wait.timer); pending.delete(reply.id);
      if (reply.snapshot) publish(reply.snapshot, true);
      if (reply.ok) wait.resolve(wait.command === 'fetch_result' ? reply.result : latest);
      else wait.reject(new Error(/^[a-z0-9_]{1,100}$/.test(reply.error || '') ? reply.error : 'bridge_command_failed'));
    });
    bridge.stderr.resume();
    bridge.stdin.on('error', () => {});
    bridge.on('error', disconnected);
    bridge.on('close', disconnected);
    function disconnected() {
      if (bridge !== child) return;
      bridge = null;
      for (const wait of pending.values()) { clearTimeout(wait.timer); wait.reject(new Error('bridge_unavailable')); }
      pending.clear();
      if (!quitting) publish({ ...latest, connected: false, connecting: false,
        connection_label: '本机连接已断开', error: 'bridge_unavailable' });
    }
  }

  function publish(value, observed = false) {
    if (observed && !value.submission_unknown && (value.task?.flow_id && value.task?.notes_job_id || !value.task && value.connected && !value.busy)) submitReplyUnknown = false;
    if (submitReplyUnknown) value = { ...value, submission_unknown: true };
    const previousTask = latest.task;
    if (value.task?.request_id !== previousTask?.request_id) {
      const retry = !value.task && !value.busy && !value.submission_unknown
        && previousTask && ['rejected', 'failed', 'interrupted'].includes(latest.status?.state)
        && !latest.busy && !latest.submission_unknown
        && typeof previousTask.source === 'string' && typeof previousTask.user_request === 'string';
      composerDraft = retry ? previousTask.source + '\n' + previousTask.user_request : '';
    }
    latest = {...value, overlay:attention.observe(value)};
    for (const win of [pet, panel]) if (win && !win.isDestroyed()) win.webContents.send('vaa:state', latest);
    const id=latest.task?.request_id;
    if (resultShownData && !matchesCurrentResult(latest,resultShownData,resultShownFor)) {
      if (resultWindow && !resultWindow.isDestroyed()) resultWindow.destroy();
      resultShownFor=null;resultShownData=null;
    }
    const canAuto=Boolean((backgroundCheck || pet?.isVisible()) && id && latest.connected && !latest.submission_unknown && latest.overlay?.unread && latest.status?.result_id && ['available','partial','needs_clarification','unsupported'].includes(latest.status.state));
    const key=canAuto ? `${id}:${latest.status.result_id}:${latest.status.state}` : null;
    if(!canAuto)autoAttemptKey=null;
    if (key && autoAttemptKey!==key && resultShownFor!==id && !resultInFlight) {
      autoAttemptKey=key;setImmediate(()=>showMiniResult().catch(()=>{}));
    }
  }

  function seen() {
    latest={...latest,overlay:attention.markSeen(latest)};
    for(const win of [pet,panel]) if(win&&!win.isDestroyed()) win.webContents.send('vaa:state',latest);
    return latest;
  }

  function positionComposer() {
    const bounds=pet.getBounds();
    panel.setContentSize(360,composerHeight);
    const size=panel.getBounds();
    const next=placeComposer(characterAnchor(bounds),screen.getDisplayMatching(bounds).workArea,size.width,size.height);
    panel.setPosition(next.x,next.y);
  }

  function positionResult() {
    if (!pet || pet.isDestroyed() || !resultWindow || resultWindow.isDestroyed()) return;
    const bounds=pet.getBounds(),area=screen.getDisplayMatching(bounds).workArea,size=resultWindow.getBounds();
    const next=placeComposer(characterAnchor(bounds),area,size.width,size.height);resultWindow.setPosition(next.x,next.y);
  }

  function revealActivity() {
    if(!backgroundCheck) pet.showInactive();
    pet.webContents.send('vaa:reveal-activity');
  }

  function trusted(event) {
    if (![pet, panel].some(win => win && !win.isDestroyed() && win.webContents.id === event.sender.id)) return false;
    try { return fileURLToPath(new URL(event.senderFrame.url)) === ENTRY; } catch { return false; }
  }

  function protect(win) {
    win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
    win.webContents.on('will-navigate', event => event.preventDefault());
    win.webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
    win.webContents.session.webRequest.onBeforeRequest({ urls: ['http://*/*', 'https://*/*'] },
      (_details, callback) => callback({ cancel: true }));
  }

  function closePanel() {
    if (panel && !panel.isDestroyed()) panel.destroy();
  }

  function makePanel() {
    const window = new BrowserWindow({ title: '视频助手 · 新任务', width:360,height:composerHeight,
      frame:false,transparent:true,alwaysOnTop:true,skipTaskbar:true,resizable:false,useContentSize:true,
      show:false,autoHideMenuBar:true,webPreferences:preferences });
    panel = window;
    protect(window);
    window.webContents.on('did-finish-load', () => window.webContents.send('vaa:state', latest));
    window.on('blur', () => {
      if (!window.isDestroyed()) window.destroy();
    });
    window.on('closed', () => {
      if (panel === window) { panel = null; panelReady = null; }
    });
    panelReady = window.loadFile(ENTRY, { query: { panel: '1' } }).catch(error => {
      if (window.isDestroyed()) return;
      window.destroy();
      throw error;
    });
    return window;
  }

  function makePet() {
    const work = screen.getPrimaryDisplay().workArea;
    const petSize = {width:220,height:230};
    let initialPosition={x:work.x+work.width-petSize.width-24,y:work.y+work.height-petSize.height-24};
    try {
      const saved=JSON.parse(fs.readFileSync(path.join(RUNTIME,'pet-position.json'),'utf8'));
      if(Number.isFinite(saved.x)&&Number.isFinite(saved.y)){
        const area=screen.getDisplayNearestPoint({x:Math.round(saved.x),y:Math.round(saved.y)}).workArea;
        initialPosition=dragPosition({...petSize},saved,area);
      }
    } catch { /* First run or malformed local coordinates: use the reachable default. */ }
    pet = new BrowserWindow({ title: '视频助手桌宠', ...petSize,
      ...initialPosition,
      frame: false, transparent: true, alwaysOnTop: true, skipTaskbar: true, resizable: false,useContentSize:true,
      show: false, webPreferences: preferences });
    { const b=pet.getBounds();petAnchor={x:b.x,bottom:b.y+b.height}; }
    pet.on('move',()=>{if(panel&&!panel.isDestroyed())positionComposer();positionResult();});
    protect(pet);
    pet.webContents.on('did-finish-load', () => pet.webContents.send('vaa:state', latest));
    pet.once('ready-to-show', () => { if (!backgroundCheck) pet.showInactive(); });
    pet.setIgnoreMouseEvents(true,{forward:true});
    pet.on('close', event => { if (!quitting) { event.preventDefault(); hide(); } });
    pet.loadFile(ENTRY);
    const menu = Menu.buildFromTemplate([
      { label: '新建任务', click:async()=>{
        if(latest.busy||latest.submission_unknown){revealActivity();return;}
        try{if(latest.task)await enqueue('new_task');await showPanel();}catch{revealActivity();}
      } },
      { label: '查看当前任务', click:revealActivity },
      { label: '打开视频助手', click: () => enqueue('open_platform').catch(revealActivity) },
      { type: 'separator' },
      { label: '隐藏／显示桌宠', click: () => pet.isVisible() ? hide() : show() },
      { label: '退出视频助手', click: () => app.quit() },
    ]);
    const icon = nativeImage.createFromPath(path.join(ROOT, 'build', 'icon.png'));
    if (!backgroundCheck && !icon.isEmpty()) { tray = new Tray(icon); tray.setToolTip('视频助手桌宠'); tray.setContextMenu(menu); tray.on('click', show); }
    pet.webContents.on('context-menu', () => menu.popup({ window: pet }));
  }

  async function showPanel() {
    if(latest.busy||latest.submission_unknown){revealActivity();return;}
    const window = panel ?? makePanel();
    await panelReady;
    if (window.isDestroyed()) return;
    if (latest.busy || latest.submission_unknown) { closePanel(); revealActivity(); return; }
    positionComposer();
    window.webContents.send('vaa:composer-open', composerDraft);
    if (!backgroundCheck) { window.show(); window.focus(); }
  }

  async function nativeCommand(name,payload,event){
    if(name==='show_panel')await showPanel();
    else if(name==='hide_panel')closePanel();
    else if(name==='mark_seen')return seen();
    else if(name==='quit')app.quit();
    else if(name==='panel_height'){
      if(event.sender.id!==panel?.webContents.id||!Number.isFinite(payload.height))throw new Error('command_not_allowed');
      composerHeight=Math.round(Math.min(540,Math.max(64,payload.height)));positionComposer();
    } else {
      if(event.sender.id!==pet.webContents.id)throw new Error('command_not_allowed');
      if(name==='pet_height'){
        if(![230,260,280,320].includes(payload.height))throw new Error('invalid_window_size');
        const b=pet.getBounds(),area=screen.getDisplayMatching(b).workArea;
        pet.setContentSize(220,payload.height);
        const resized=pet.getBounds();
        const point=dragPosition(resized,{x:petAnchor.x,y:petAnchor.bottom-resized.height},area);
        pet.setPosition(point.x,point.y);
      } else if(name==='pet_hit'){
        if(typeof payload.interactive!=='boolean')throw new Error('invalid_pointer');
        pet.setIgnoreMouseEvents(!payload.interactive&&!drag,{forward:true});
      } else if(name==='end_drag'){
        if(drag){try{const b=pet.getBounds();petAnchor={x:b.x,bottom:b.y+b.height};fs.writeFileSync(path.join(RUNTIME,'pet-position.json'),JSON.stringify({x:b.x,y:b.y}));}catch{/* The current window position is already applied. */}}
        drag=null;
      } else {
        if(!Number.isFinite(payload.x)||!Number.isFinite(payload.y)||Math.abs(payload.x)>100000||Math.abs(payload.y)>100000)throw new Error('invalid_pointer');
        if(name==='begin_drag'){drag={x:payload.x,y:payload.y,bounds:pet.getBounds()};pet.setIgnoreMouseEvents(false);}
        else if(name==='drag_pet'&&drag){
          const point={x:Math.round(drag.bounds.x+payload.x-drag.x),y:Math.round(drag.bounds.y+payload.y-drag.y)};
          const area=screen.getDisplayNearestPoint({x:Math.round(payload.x),y:Math.round(payload.y)}).workArea;
          const next=dragPosition(pet.getBounds(),point,area);pet.setPosition(next.x,next.y);
        }
      }
    }
    return latest;
  }

  function enqueue(command, payload = {}) {
    const execute = async () => {
      if (command === 'snapshot') return latest;
      if (command === 'connect' && !bridge) startBridge();
      if (command === 'open_platform') {
        await openWorkbench({ flowId: latest.task?.flow_id });
        closePanel();
        return latest;
      }
      let snapshot;
      try {
        snapshot = await rpc(command, payload);
      } catch (error) {
        if (command === 'submit' && ['bridge_reply_unknown', 'bridge_unavailable'].includes(error.message)) {
          submitReplyUnknown = true;
          publish(latest);
        }
        throw error;
      }
      if(command==='open_result') {
        await openWorkbench({ resultId: snapshot.status.result_id, ask: payload.ask === true });
        return seen();
      }
      return snapshot;
    };
    const result = commandChain.then(execute, execute);
    commandChain = result.catch(() => {});
    return result;
  }

  ipcMain.handle('vaa:command', async (event, input) => {
    if (!trusted(event) || !input || !allowed.has(input.name)) throw new Error('command_not_allowed');
    const payload=input.payload && typeof input.payload==='object' ? input.payload : {};
    if(input.name==='show_result'){await showMiniResult();return latest;}
    if(nativeCommands.has(input.name))return nativeCommand(input.name,payload,event);
    return enqueue(input.name,payload);
  });
  ipcMain.on('vaa:composer-draft', (event, value) => {
    if (typeof value === 'string' && event.sender.id === panel?.webContents.id && trusted(event)) composerDraft = value;
  });

  async function showMiniResult() {
    if (resultInFlight) return resultInFlight;
    const taskId=latest.task?.request_id;
    if (!taskId || latest.submission_unknown || !latest.status?.result_id) throw new Error('result_unavailable');
    resultInFlight=(async()=>{
      try {
        const data=await enqueue('fetch_result');
        if (!matchesCurrentResult(latest,data,taskId)) throw new Error('result_unavailable');
        if (!resultWindow || resultWindow.isDestroyed()) {
          const work=screen.getDisplayMatching(pet.getBounds()).workArea;
          const width=Math.min(420,work.width),height=Math.min(340,work.height);
          resultWindow=new BrowserWindow({title:'答复',width,height,frame:false,transparent:true,alwaysOnTop:true,skipTaskbar:true,resizable:false,show:false,
            webPreferences:{preload:path.join(__dirname,'result-preload.cjs'),partition:PARTITION,contextIsolation:true,nodeIntegration:false,sandbox:true,backgroundThrottling:true}});
          const popup = resultWindow;
          protect(popup);
          popup.on('close', () => { if (!quitting) seen(); });
          popup.on('closed', () => { if (resultWindow === popup) resultWindow = null; });
          await popup.loadFile(RESULT_ENTRY);
        }
        if (!resultWindow || resultWindow.isDestroyed()) return;
        if (!matchesCurrentResult(latest,data,taskId)) throw new Error('result_unavailable');
        const petBounds=pet.getBounds(),area=screen.getDisplayMatching(petBounds).workArea;
        const size=resultWindow.getBounds();const position=placeComposer(characterAnchor(petBounds),area,size.width,size.height);
        resultWindow.setPosition(position.x,position.y);resultShownFor=taskId;resultShownData=data;
        resultWindow.webContents.send('vaa:result',data);
        if (!backgroundCheck) resultWindow.showInactive();
      } catch(error) {
        if(latest.task?.request_id===taskId && !latest.submission_unknown) {const code=/^[a-z0-9_]{1,100}$/.test(error?.message||'')?error.message:'result_unavailable';publish({...latest,error:code});}
        throw error;
      }
    })();
    try{return await resultInFlight;}finally{resultInFlight=null;}
  }
  ipcMain.handle('vaa:result-size',(event,height)=>{
    if(!resultWindow || resultWindow.isDestroyed() || event.sender.id!==resultWindow.webContents.id || fileURLToPath(new URL(event.senderFrame.url))!==RESULT_ENTRY || !Number.isFinite(height)) throw new Error('command_not_allowed');
    const pb=pet.getBounds(),area=screen.getDisplayMatching(pb).workArea,current=resultWindow.getBounds();
    resultWindow.setContentSize(Math.min(420,area.width),Math.max(120,Math.min(340,area.height,Math.ceil(height))));
    const resized=resultWindow.getBounds(),pos=placeComposer(characterAnchor(pb),area,resized.width,resized.height);resultWindow.setPosition(pos.x,pos.y);
  });
  ipcMain.handle('vaa:result-action',async(event,name)=>{
    if(!resultWindow || resultWindow.isDestroyed() || event.sender.id!==resultWindow.webContents.id || fileURLToPath(new URL(event.senderFrame.url))!==RESULT_ENTRY) throw new Error('command_not_allowed');
    const popup = resultWindow;
    if(name==='close'){popup.close();return;}
    if(name==='open_full' || name==='ask'){
      if(!matchesCurrentResult(latest,resultShownData,resultShownFor))throw new Error('result_unavailable');
      await enqueue('open_result', { ask: name === 'ask' });
      if (!popup.isDestroyed()) popup.destroy();
      return;
    }
    throw new Error('command_not_allowed');
  });

  ipcMain.handle('vaa:theme', (event, input) => {
    if (!trusted(event)) throw new Error('theme_not_allowed');
    if (input.command === 'get_local_character_pack') return loadLocalSkin(path.join(RUNTIME, 'pet-skin'));
    if (input.command === 'list_themes') {
      return fs.readdirSync(THEMES, { withFileTypes: true }).filter(item => item.isDirectory()).map(item => {
        const config = JSON.parse(fs.readFileSync(path.join(THEMES, item.name, 'config.json'), 'utf8'));
        return { ...config, id: item.name };
      });
    }
    if (input.command === 'get_theme_image') {
      const id = input.args?.themeId, filename = input.args?.filename;
      if (!/^[a-z0-9_-]+$/.test(id || '') || typeof filename !== 'string') throw new Error('theme_not_allowed');
      const base = path.resolve(THEMES, id);
      const file = path.resolve(base, filename);
      if (!file.startsWith(base + path.sep) || !/\.(png|gif|webp|ttf|woff2?)$/i.test(file)) throw new Error('theme_not_allowed');
      const mime = { '.png': 'image/png', '.gif': 'image/gif', '.webp': 'image/webp', '.ttf': 'font/ttf', '.woff': 'font/woff', '.woff2': 'font/woff2' }[path.extname(file).toLowerCase()];
      return `data:${mime};base64,${fs.readFileSync(file).toString('base64')}`;
    }
    throw new Error('theme_not_allowed');
  });

  app.on('before-quit', () => {
    quitting = true;
    clearInterval(pollTimer);
    if (bridge && !bridge.killed) bridge.stdin.end();
  });
  function hide() {
    closePanel();
    if (resultWindow && !resultWindow.isDestroyed()) resultWindow.destroy();
    if (pet && !pet.isDestroyed()) pet.hide();
  }
  function connectIfNeeded() {
    if (!pet || latest.connected || connecting || quitting) return;
    connecting = true;
    enqueue('connect').catch(error => {
      if (latest.connecting) publish({ ...latest, connecting: false, connected: false,
        error: error.message === 'model_setup_required' ? error.message : 'local_service_unavailable' });
    }).finally(() => { connecting = false; });
  }
  function show() {
    if (!pet) {
      makePet();
      pollTimer = setInterval(async () => {
      if (pollBusy || !(latest.busy || latest.submission_unknown)) return;
      pollBusy = true;
      try { await enqueue('refresh'); } catch { /* Keep last confirmed state; never resend. */ }
      finally { pollBusy = false; }
      }, 2500);
    } else if (!backgroundCheck) pet.showInactive();
    connectIfNeeded();
  }
  return {show, connectIfNeeded};
}

module.exports = { createCompanion };
