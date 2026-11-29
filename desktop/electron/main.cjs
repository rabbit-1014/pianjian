'use strict';
const fs = require('node:fs');
const path = require('node:path');
const lifecycle = require('./backend-lifecycle.cjs');

function createDesktopHost(electron, backend = lifecycle) {
  const { app, BrowserWindow, shell, ipcMain, dialog } = electron;
  let mainWindow, ownedBackend, startingBackend, ownedOrigin=null, quitting = false, shutdownComplete = false;
  let resources, companion, workbenchUrl, backendFailure, pendingLaunch = process.argv;
  const background = process.argv.includes('--background-check');
  const companionLaunch = process.argv.includes('--companion');
  const contentId = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;

  async function openWorkbench({ resultId, flowId, ask } = {}) {
    if (quitting) throw new Error('launcher_unavailable');
    if (backendFailure) return showFailure(backendFailure, true);
    if (!ownedOrigin) throw new Error('launcher_unavailable');
    let destination;
    if (resultId || flowId) {
      if (!contentId.test(resultId || flowId)) throw new Error('result_unavailable');
      const url = new URL('/', ownedOrigin);
      url.searchParams.set(resultId ? 'content' : 'flow', resultId || flowId);
      if (resultId && ask) url.searchParams.set('ask', '1');
      destination = url.href;
    }
    const existing = mainWindow && !mainWindow.isDestroyed();
    const window = existing ? mainWindow : createWorkbench(false);
    destination ??= existing ? null : workbenchUrl || ownedBackend.baseUrl;
    if (destination && destination !== window.webContents.getURL()) await window.loadURL(destination);
    if (!background && !window.isDestroyed()) {
      if (window.isMinimized()) window.restore();
      window.show();
      window.focus();
    }
  }

  function openCompanion() {
    if (!ownedOrigin || quitting) throw new Error('local_service_unavailable');
    companion ??= require('./companion.cjs').createCompanion(electron, {
      baseUrl: ownedBackend.baseUrl, resources, userData: app.getPath('userData'), openWorkbench, backgroundCheck: background,
    });
    companion.show();
  }

  async function openLaunch(args) {
    if (args.includes('--companion')) return openCompanion();
    const argument = args.find(value => value.startsWith('--content='));
    const resultId = argument?.slice('--content='.length);
    await openWorkbench({ resultId: contentId.test(resultId || '') ? resultId : undefined });
  }
  function openOriginalVideo(value) {
    let url;
    try { url=new URL(value); } catch { return; }
    if(url.protocol!=='https:' || url.username || url.password || url.port) return;
    const videoHost=['bilibili.com','www.bilibili.com','b23.tv'].includes(url.hostname);
    const keyPage=url.hostname==='platform.deepseek.com' && url.pathname==='/api_keys' && !url.search && !url.hash;
    if(!videoHost && !keyPage) return;
    if(typeof shell?.openExternal==='function') shell.openExternal(url.href).catch(()=>{});
  }
  const startupPage = path.join(__dirname, '..', 'renderer', 'startup.html');
  const errorCodes = new Set(['resource_missing:python', 'resource_missing:service', 'resource_missing:reader',
    'backend_start_failed', 'backend_start_timeout', 'backend_exited', 'backend_invalid_url', 'backend_invalid_readiness']);
  function showFailure(code, showWindow = false) {
    if (quitting) return;
    backendFailure = errorCodes.has(code) ? code : 'backend_start_failed';
    const window = mainWindow ?? (showWindow ? createWorkbench(!background) : null);
    if (window) return window.loadFile(startupPage, { query: { error: backendFailure } });
  }

  function createWorkbench(show) {
    const window = new BrowserWindow({
      title: '片笺', width: 1180, height: 820, minWidth: 760, minHeight: 560,
      show, autoHideMenuBar: true, icon: path.join(__dirname, '..', 'build', 'icon.png'),
      webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, partition: 'video-assistant-workbench',
        preload:path.join(__dirname,'main-preload.cjs') },
    });
    mainWindow = window;
    window.on('close', () => {
      try {
        const url = new URL(window.webContents.getURL());
        if (url.origin === ownedOrigin) workbenchUrl = url.href;
      } catch { /* The startup/error page has no workbench address. */ }
    });
    window.on('closed', () => {
      if (mainWindow === window) mainWindow = null;
    });
    window.webContents.on('did-finish-load', () => companion?.connectIfNeeded());
    window.webContents.setWindowOpenHandler(details => {
      openOriginalVideo(details?.url);
      return {action:'deny'};
    });
    window.webContents.on('will-navigate', (event, url) => {
      try {
        const target = new URL(url);
        if (target.origin === ownedOrigin && target.pathname !== '/api' && !target.pathname.startsWith('/api/')) return;
      } catch { /* Deny invalid destinations. */ }
      event.preventDefault();
      openOriginalVideo(url);
    });
    window.webContents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
    window.webContents.session.webRequest.onBeforeRequest({ urls: ['http://*/*', 'https://*/*'] }, (details, callback) => {
      let allowed = false;
      try { allowed = new URL(details.url).origin === ownedOrigin; } catch { /* Deny invalid destinations. */ }
      callback({ cancel: !allowed });
    });
    return window;
  }
  const dataArgument = process.argv.find(value => value.startsWith('--user-data-dir='));
  const dataDirectory = dataArgument ? path.resolve(dataArgument.slice('--user-data-dir='.length))
    : path.join(app.getPath('appData'), 'VideoActionAgent');
  fs.mkdirSync(dataDirectory, { recursive:true });
  app.setName('片笺');
  app.setPath('userData', dataDirectory);
  app.setAppUserModelId('local.video.action.agent');
  if (!app.requestSingleInstanceLock()) { app.quit(); return; }
  app.on('second-instance', (_event, args) => {
    if (background) return;
    pendingLaunch = args;
    if (ownedOrigin) openLaunch(args).catch(() => {});
  });
  app.on('window-all-closed', () => app.quit());
  app.on('before-quit', event => {
    quitting = true;
    const managed = ownedBackend || startingBackend;
    if (shutdownComplete || !managed) return;
    event.preventDefault();
    managed.stop().finally(() => { shutdownComplete = true; app.quit(); });
  });
  return app.whenReady().then(async () => {
    const trustedImportEvent=event=>{
      if(!ownedOrigin || !mainWindow || mainWindow.isDestroyed() || event.sender?.id!==mainWindow.webContents.id || event.senderFrame!==mainWindow.webContents.mainFrame) return false;
      try {return new URL(event.senderFrame.url).origin===ownedOrigin;} catch {return false;}
    };
    ipcMain.handle('vaa:open-companion', event => {
      if (!trustedImportEvent(event)) throw new Error('command_not_allowed');
      openCompanion();
    });
    ipcMain.handle('vaa:choose-import-folder',async event=>{
      if(!trustedImportEvent(event)) throw new Error('import_dialog_not_allowed');
      const result=await dialog.showOpenDialog(mainWindow,{properties:['openDirectory']});
      if(!trustedImportEvent(event)) throw new Error('import_dialog_not_allowed');
      if(result.canceled || result.filePaths.length!==1) return null;
      return {path:result.filePaths[0]};
    });
    const startupWindow = companionLaunch ? null : createWorkbench(!background);
    if (startupWindow) await startupWindow.loadFile(startupPage);
    if (quitting) return;
    try {
      resources = backend.discoverResources({ isPackaged: app.isPackaged, resourcesPath: process.resourcesPath,
        appPath: app.getAppPath(), userData: app.getPath('userData') });
      startingBackend = backend.startBackend(backend.backendCommand(resources), { onExit: code => { showFailure(code)?.catch(() => {}); } });
      ownedBackend = await startingBackend;
      if (quitting) { await ownedBackend.stop(); return; }
      ownedOrigin = new URL(ownedBackend.baseUrl).origin;
      if (startupWindow && !startupWindow.isDestroyed()) await startupWindow.loadURL(ownedBackend.baseUrl);
      if (companionLaunch || pendingLaunch !== process.argv || pendingLaunch.some(value => value.startsWith('--content='))) {
        await openLaunch(pendingLaunch);
      }
    } catch (error) {
      await showFailure(error.message, true);
    }
  });
}
module.exports = { createDesktopHost };
if (require.main === module) {
  const electron = require('electron');
  if (require('electron-squirrel-startup')) electron.app.quit();
  else createDesktopHost(electron);
}
