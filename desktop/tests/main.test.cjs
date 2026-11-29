'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const path = require('node:path');
const os = require('node:os');
const { createDesktopHost } = require('../electron/main.cjs');

function electronFixture() {
  const app = new EventEmitter(); const windows = [];
  const locations = { appData: path.join(os.tmpdir(), 'pianjian-host-test') };
  Object.assign(app, { setName(name) { app.name = name; }, setPath(name, value) { locations[name] = value; },
    setAppUserModelId() {}, requestSingleInstanceLock: () => true,
    whenReady: async () => {}, getAppPath: () => '/app', getPath: name => locations[name],
    quit() { app.quitCount = (app.quitCount || 0) + 1; } });
  class BrowserWindow extends EventEmitter {
    constructor(options) {
      super();
      this.options = options; this.loads = []; this.destroyed = false; windows.push(this);
      this.webContents = new EventEmitter();this.webContents.id=windows.length;this.webContents.mainFrame={url:'file:///startup.html'};
      this.webContents.getURL = () => this.webContents.mainFrame.url;
      this.webContents.setWindowOpenHandler = handler => { this.openHandler = handler; };
      this.webContents.session = { setPermissionRequestHandler() {}, webRequest: { onBeforeRequest: (_filter, handler) => { this.requestHandler = handler; } } };
    }
    isDestroyed() { return this.destroyed; }
    isMinimized() { return false; }
    show() {}
    focus() {}
    hide() {}
    close() {
      let prevented = false;
      this.emit('close', { preventDefault() { prevented = true; } });
      if (prevented) return;
      this.destroyed = true;
      this.emit('closed');
    }
    loadFile(file, options) { this.loads.push({ file, options }); return Promise.resolve(); }
    loadURL(url) { this.loads.push({ url });this.webContents.mainFrame.url=url;return Promise.resolve(); }
  }
  const handlers=new Map();const ipcMain={handle:(name,handler)=>handlers.set(name,handler)};
  const dialog={showOpenDialog:async()=>({canceled:true,filePaths:[]})};
  return { app, BrowserWindow, windows, ipcMain, dialog, handlers };
}
test('companion launch defers workbench and closing it frees the window', async t => {
  const previous = process.argv;
  process.argv = [...previous, '--companion'];
  t.after(() => { process.argv = previous; });
  let workbench;
  t.mock.method(require('../electron/companion.cjs'), 'createCompanion', (_electron, options) => {
    workbench = options.openWorkbench;
    return { show() {}, connectIfNeeded() {} };
  });
  const electron = electronFixture();
  let starts = 0;
  const url = 'http://127.0.0.1:54321/';
  await createDesktopHost(electron, {
    discoverResources: () => ({}), backendCommand: () => ({}),
    startBackend: async () => { starts++; return { baseUrl: url, stop: async () => {} }; },
  });
  assert.equal(electron.windows.length, 0, 'starting the pet creates no workbench window');
  const resultId = '3597a66f-041c-4d1f-b062-717b020c7a61';
  await workbench({ resultId, ask: true });
  const first = electron.windows[0];
  assert.equal(first.loads.at(-1).url, url + '?content=' + resultId + '&ask=1');
  first.close();
  assert.equal(first.isDestroyed(), true, 'closing the workbench releases its renderer');
  await workbench();
  assert.equal(electron.windows[1].loads.at(-1).url, url + '?content=' + resultId + '&ask=1');
  assert.equal(starts, 1);
});

test('normal launch opens reader main window and blocks remote navigation/requests', async () => {
  const electron = electronFixture(); let stopped = 0;
  await createDesktopHost(electron, { discoverResources: () => ({}), backendCommand: () => ({}),
    startBackend: async () => ({ baseUrl: 'http://127.0.0.1:54321/', stop: async () => { stopped++; } }) });
  assert.equal(electron.windows.length, 1);
  const win = electron.windows[0];
  assert.equal(electron.app.name, '片笺');
  assert.equal(win.options.title, '片笺');
  assert.equal(electron.app.getPath('userData'), path.join(electron.app.getPath('appData'), 'VideoActionAgent'));
  assert.equal(win.options.show, true);
  assert.equal(win.options.webPreferences.contextIsolation,true);
  assert.equal(win.options.webPreferences.nodeIntegration,false);
  assert.equal(win.options.webPreferences.sandbox,true);
  assert.equal(win.loads.at(-1).url, 'http://127.0.0.1:54321/');
  assert.deepEqual(win.openHandler(), { action: 'deny' });
  let blocked = 0;
  win.webContents.emit('will-navigate', { preventDefault() { blocked++; } }, 'https://example.com');
  win.webContents.emit('will-navigate', { preventDefault() { blocked++; } }, 'http://127.0.0.1:54321/results');
  assert.equal(blocked, 1);
  win.requestHandler({ url: 'https://example.com' }, result => assert.equal(result.cancel, true));
  win.requestHandler({ url: 'http://127.0.0.1:54321/api' }, result => assert.equal(result.cancel, false));
  let prevented = false;
  electron.app.emit('before-quit', { preventDefault() { prevented = true; } });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(prevented, true); assert.equal(stopped, 1); assert.equal(electron.app.quitCount, 1);
});
test('import folder chooser is limited to the exact owned main frame and origin',async()=>{
  const electron=electronFixture();let calls=0;
  electron.dialog.showOpenDialog=async(_window,options)=>{calls++;assert.deepEqual(options.properties,['openDirectory']);return {canceled:false,filePaths:['D:\\SelectedFolder']};};
  await createDesktopHost(electron,{discoverResources:()=>({}),backendCommand:()=>({}),startBackend:async()=>({baseUrl:'http://127.0.0.1:54321/',stop:async()=>{}})});
  const handler=electron.handlers.get('vaa:choose-import-folder');assert.equal(typeof handler,'function');
  const contents=electron.windows[0].webContents,event={sender:contents,senderFrame:contents.mainFrame};
  assert.deepEqual(await handler(event),{path:'D:\\SelectedFolder'});
  await assert.rejects(handler({sender:{id:999},senderFrame:contents.mainFrame}),/import_dialog_not_allowed/);
  await assert.rejects(handler({sender:contents,senderFrame:{url:contents.mainFrame.url}}),/import_dialog_not_allowed/);
  contents.mainFrame.url='http://127.0.0.1:54322/';await assert.rejects(handler(event),/import_dialog_not_allowed/);
  contents.mainFrame.url='http://127.0.0.1:54321/settings';
  electron.dialog.showOpenDialog=async()=>({canceled:true,filePaths:[]});assert.equal(await handler(event),null);
  assert.equal(calls,1);
});
test('missing runtime shows actionable startup page without raw exception details', async () => {
  const electron = electronFixture();
  await createDesktopHost(electron, { discoverResources() { throw new Error('resource_missing:python'); } });
  assert.equal(electron.windows[0].loads.at(-1).options.query.error, 'resource_missing:python');
});
test('a second instance never launches another owned backend', () => {
  const electron = electronFixture(); electron.app.requestSingleInstanceLock = () => false;
  createDesktopHost(electron, { discoverResources() { assert.fail('must not start'); } });
  assert.equal(electron.app.quitCount, 1); assert.equal(electron.windows.length, 0);
});
test('original-video links open only approved HTTPS hosts while all popup windows stay denied', async () => {
  const electron=electronFixture();const opened=[];electron.shell={openExternal:async url=>{opened.push(url);}};
  await createDesktopHost(electron,{discoverResources:()=>({}),backendCommand:()=>({}),startBackend:async()=>({baseUrl:'http://127.0.0.1:54321/',stop:async()=>{}})});
  const win=electron.windows[0];
  for(const url of ['https://www.bilibili.com/video/BV1AJen6SEVQ/?p=42','https://bilibili.com/video/BV1AJen6SEVQ','https://b23.tv/Abc123']) assert.deepEqual(win.openHandler({url}),{action:'deny'});
  for(const url of ['javascript:alert(1)','http://www.bilibili.com/video/BV1AJen6SEVQ','https://bilibili.com.evil.example/video/x','https://user:pass@www.bilibili.com/video/BV1AJen6SEVQ','http://127.0.0.1:54321/api/bridge/state','https://example.com','https://www.bilibili.com:444/video/BV1AJen6SEVQ']) assert.deepEqual(win.openHandler({url}),{action:'deny'});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(opened.length,3);
  let prevented=0;
  win.webContents.emit('will-navigate',{preventDefault(){prevented++;}},'https://www.bilibili.com/video/BV1AJen6SEVQ');
  win.webContents.emit('will-navigate',{preventDefault(){prevented++;}},'http://127.0.0.1:54321/api/bridge/state');
  assert.equal(prevented,2);assert.equal(opened.length,4);
});

test('settings can open the official key page without opening arbitrary provider URLs', async () => {
  const electron=electronFixture();const opened=[];
  electron.shell={openExternal:async url=>{opened.push(url);}};
  await createDesktopHost(electron,{discoverResources:()=>({}),backendCommand:()=>({}),startBackend:async()=>({baseUrl:'http://127.0.0.1:54321/',stop:async()=>{}})});
  const win=electron.windows[0];
  for(const url of ['https://platform.deepseek.com/api_keys','https://platform.deepseek.com/other','https://platform.deepseek.com/api_keys?key=secret','https://platform.deepseek.com.evil.example/api_keys','https://user:pass@platform.deepseek.com/api_keys','http://platform.deepseek.com/api_keys']) win.openHandler({url});
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(opened,['https://platform.deepseek.com/api_keys']);
});
