'use strict';
const { contextBridge, ipcRenderer } = require('electron');
const commands = new Set(['snapshot', 'connect', 'submit', 'refresh', 'cancel', 'open_result',
  'new_task', 'show_panel', 'hide_panel', 'open_platform', 'quit', 'mark_seen',
  'panel_height', 'pet_height', 'begin_drag', 'drag_pet', 'end_drag', 'pet_hit', 'show_result']);
contextBridge.exposeInMainWorld('videoAssistant', {
  command(name, payload = {}) {
    if (!commands.has(name)) return Promise.reject(new Error('command_not_allowed'));
    return ipcRenderer.invoke('vaa:command', { name, payload });
  },
  onState(callback) {
    if (typeof callback !== 'function') throw new Error('invalid_listener');
    const listener = (_event, value) => callback(value);
    ipcRenderer.on('vaa:state', listener);
    return () => ipcRenderer.removeListener('vaa:state', listener);
  },
  onRevealActivity(callback) {
    if(typeof callback!=='function')throw new Error('invalid_listener');
    const listener=()=>callback();ipcRenderer.on('vaa:reveal-activity',listener);
    return ()=>ipcRenderer.removeListener('vaa:reveal-activity',listener);
  },
  onComposerOpen(callback) {
    if(typeof callback!=='function')throw new Error('invalid_listener');
    const listener=(_event, draft)=>callback(draft);ipcRenderer.on('vaa:composer-open',listener);
    return ()=>ipcRenderer.removeListener('vaa:composer-open',listener);
  },
  storeComposerDraft(text) {
    ipcRenderer.send('vaa:composer-draft', text);
  },
});
contextBridge.exposeInMainWorld('__TAURI__', {
  core: { invoke: (command, args = {}) => ipcRenderer.invoke('vaa:theme', { command, args }) },
});
