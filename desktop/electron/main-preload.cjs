'use strict';
const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('videoAssistantDesktop',{
  chooseImportFolder:()=>ipcRenderer.invoke('vaa:choose-import-folder'),
  openCompanion:()=>ipcRenderer.invoke('vaa:open-companion'),
});
