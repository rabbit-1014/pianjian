'use strict';
const fs=require('node:fs');
const path=require('node:path');
const {spawn}=require('node:child_process');
const root=process.env.VAA_RELEASE_BUILD_DIR;
if(!root || !path.isAbsolute(root)) throw new Error('Set VAA_RELEASE_BUILD_DIR to an absolute build/output directory.');
const cli=path.join(root,'tools/electron-builder/node_modules/electron-builder/out/cli/cli.js');
if(!fs.existsSync(cli)) throw new Error('Install pinned electron-builder@26.18.0 into VAA_RELEASE_BUILD_DIR/tools/electron-builder first; see build/package-report.md.');
const version=JSON.parse(fs.readFileSync(path.join(root,'tools/electron-builder/node_modules/electron-builder/package.json'),'utf8')).version;
if(version!=='26.18.0') throw new Error('Unexpected electron-builder version: '+version);
const candidate=path.join(root,'out/VideoActionAgent-win32-x64');
if(!fs.existsSync(path.join(candidate,'VideoActionAgent.exe'))) throw new Error('Package and verify the actual candidate first.');
for(const folder of ['temp','cache/electron-builder','nsis']) fs.mkdirSync(path.join(root,folder),{recursive:true});
const child=spawn(process.execPath,[cli,'--win','nsis','--x64','--prepackaged',candidate,'--config',path.join(__dirname,'nsis.config.cjs'),'--publish','never'],{
  cwd:path.join(__dirname,'..'),windowsHide:true,stdio:'inherit',env:{...process.env,TEMP:path.join(root,'temp'),TMP:path.join(root,'temp'),
    ELECTRON_BUILDER_CACHE:path.join(root,'cache/electron-builder'),npm_config_cache:path.join(root,'cache/npm'),CSC_IDENTITY_AUTO_DISCOVERY:'false',
    ELECTRON_BUILDER_COMPRESSION_LEVEL:process.env.ELECTRON_BUILDER_COMPRESSION_LEVEL || '3'},
});
child.on('error',error=>{console.error(error.message);process.exitCode=1;});
child.on('exit',code=>{process.exitCode=code??1;});
