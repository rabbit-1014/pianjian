'use strict';
const {contextBridge,ipcRenderer}=require('electron');
contextBridge.exposeInMainWorld('resultPopup',{
 onResult(callback){if(typeof callback!=='function')throw new Error('invalid_listener'); const listener=(_e,value)=>callback(value);ipcRenderer.on('vaa:result',listener);return ()=>ipcRenderer.removeListener('vaa:result',listener);},
 action(name){if(!['close','open_full','ask'].includes(name))return Promise.reject(new Error('command_not_allowed'));return ipcRenderer.invoke('vaa:result-action',name);},
 resize(height){return ipcRenderer.invoke('vaa:result-size',height);}
});
