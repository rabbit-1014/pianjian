'use strict';
const fs=require('node:fs');
const path=require('node:path');
// User-local imagery is deliberately separate from distributable application code.
function loadLocalSkin(root) {
  try {
    const images={};
    for(const state of ['idle','processing','complete']) {
      const file=path.join(root,state+'.webp');
      const size=fs.statSync(file).size;
      if(size<16 || size>2*1024*1024) return null;
      const data=fs.readFileSync(file);
      if(data.toString('ascii',0,4)!=='RIFF' || data.toString('ascii',8,12)!=='WEBP') return null;
      images[state]='data:image/webp;base64,'+data.toString('base64');
    }
    return {images};
  } catch { return null; }
}
module.exports={loadLocalSkin};
