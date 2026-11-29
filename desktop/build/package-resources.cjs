'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const {spawn}=require('node:child_process');
const {distributions}=require('./backend-runtime.json');
const RESOURCE_NAMES = ['backend','reader','media','models','ffmpeg'];
const MEDIA_PACKAGES = 'media/python/Lib/site-packages';
const BACKEND_PACKAGES = 'backend/python/Lib/site-packages';
const BACKEND_RUNTIME_ENTRIES = new Set(Object.entries(distributions).flatMap(([metadata, entries])=>[metadata,...entries]));
const RETIRED_PLATFORM_FILES = [
  'deerflow_client.py','embedded_platform.py','embedded_worker.py','embedded_runtime.py','embedded_sandbox.py',
  'managed_platform.py','native_workspace.py','platform_deployment_probe.py','platform_executor.py','platform_runtime.py',
];
const DEERFLOW_PACKAGE = /^deerflow(?:$|_(?:extension_api|harness)(?:$|-.*\.dist-info$))/i;
const OMITTED_DIRECTORIES = [
  'backend/app/checks',
  'backend/app/metadata',
  'vendor/deerflow',
  'vendor/metadata',
  // The desktop calls the Sherpa Python module, whose DLLs live under sherpa_onnx/lib.
  'media/python/Lib/site-packages/Scripts',
];
const HOST_FILES = new Set([
  '/electron/main.cjs','/electron/main-preload.cjs','/electron/backend-lifecycle.cjs',
  '/electron/companion.cjs','/electron/preload.cjs','/electron/activity-attention.cjs',
  '/electron/local-skin.cjs','/electron/overlay-placement.cjs','/electron/result-gate.cjs','/electron/result-preload.cjs',
  '/renderer/startup.html','/renderer/startup.js','/renderer/index.html','/renderer/video.css','/renderer/video.js',
  '/renderer/view-state.mjs','/renderer/result.html','/renderer/result.css','/renderer/result.js',
  '/build/icon.png','/build/icon.ico','/package.json','/LICENSE','/THIRD_PARTY_NOTICES.md',
]);
function ignoreAppFile(filename) {
  const name=filename.replaceAll('\\','/');
  if (['','/electron','/renderer','/build','/node_modules'].includes(name)) return false;
  if (HOST_FILES.has(name) || name === '/build/claude-pet' || name.startsWith('/build/claude-pet/')) return false;
  return !name.startsWith('/node_modules/electron-squirrel-startup/') && name!=='/node_modules/electron-squirrel-startup';
}
function releaseSpeechProvider(value=process.env.VAA_SPEECH_PROVIDER || 'siliconflow') {
  if (!['local','siliconflow'].includes(value)) throw new Error('invalid_speech_provider');
  return value;
}
function releaseSpeechRelay(value=process.env.VAA_SPEECH_RELAY_URL || '') {
  if (!value) return '';
  const url=new URL(value);
  if (url.protocol!=='https:' || url.username || url.password || url.port && url.port!=='443' || url.search || url.hash || url.pathname!=='/v1/audio/transcriptions') throw new Error('invalid_speech_relay_endpoint');
  return url.toString();
}
function resourceNames(provider) {
  return provider==='siliconflow' ? RESOURCE_NAMES.filter(name=>name!=='models') : RESOURCE_NAMES;
}
function isLocalSpeechArtifact(relative) {
  if (relative==='models' || relative.startsWith('models/')) return true;
  if (!relative.startsWith(MEDIA_PACKAGES+'/')) return false;
  const packageName=relative.slice(MEDIA_PACKAGES.length+1).split('/')[0];
  return /^(numpy(?:[.-]|$)|sherpa_onnx(?:[_-]|$)|_?soundfile(?:[._-]|$))/.test(packageName);
}
function isDeerFlowArtifact(relative) {
  return relative === 'vendor/deerflow' || relative.startsWith('vendor/deerflow/') ||
    RETIRED_PLATFORM_FILES.some(name=>relative===`backend/app/${name}`) ||
    relative.startsWith(BACKEND_PACKAGES+'/') &&
      DEERFLOW_PACKAGE.test(relative.slice(BACKEND_PACKAGES.length+1).split('/')[0]);
}
function isUnbundledBackendArtifact(relative) {
  return relative.startsWith(BACKEND_PACKAGES+'/') &&
    !BACKEND_RUNTIME_ENTRIES.has(relative.slice(BACKEND_PACKAGES.length+1).split('/')[0]);
}
async function assertBackendRuntime(resources) {
  const entries=new Set(await fs.readdir(path.join(resources,BACKEND_PACKAGES)));
  const missing=[...BACKEND_RUNTIME_ENTRIES].filter(name=>!entries.has(name));
  const unexpected=[...entries].filter(name=>!BACKEND_RUNTIME_ENTRIES.has(name));
  if(missing.length || unexpected.length) {
    throw new Error(`release_backend_runtime_mismatch:${JSON.stringify({missing,unexpected})}`);
  }
}
async function materializeBackendRuntime(sourceRoot, destinationRoot, provider) {
  const root=path.join(sourceRoot,BACKEND_PACKAGES);
  const entries=await fs.readdir(root).catch(err=>{
    if(err.code==='ENOENT') return [];
    throw err;
  });
  // Copy selected wheels' existing files. Large donor environments can exceed the
  // Windows command line limit if every other path is passed to Robocopy /XD.
  await Promise.all(entries.filter(entry=>BACKEND_RUNTIME_ENTRIES.has(entry)).map(entry=>
    fs.cp(path.join(root,entry),path.join(destinationRoot,BACKEND_PACKAGES,entry),{
      recursive:true,dereference:true,filter:filename=>resourceFilter(sourceRoot,filename,provider),
    })));
}
async function speechExclusions(sourceRoot, provider) {
  if (provider!=='siliconflow') return {directories:[],files:[]};
  const root=path.join(sourceRoot,MEDIA_PACKAGES);
  const entries=await fs.readdir(root,{withFileTypes:true});
  const selected=entries.filter(entry=>isLocalSpeechArtifact(MEDIA_PACKAGES+'/'+entry.name));
  return {
    directories:selected.filter(entry=>entry.isDirectory()).map(entry=>path.join(root,entry.name)),
    files:selected.filter(entry=>!entry.isDirectory()).map(entry=>path.join(root,entry.name)),
  };
}
async function writeSpeechProfile(resources,provider) {
  await assertBackendRuntime(resources);
  if (await fs.stat(path.join(resources,'vendor','deerflow')).then(()=>true,err=>{
        if(err.code==='ENOENT') return false;
        throw err;
      })) throw new Error('release_contains_deerflow_runtime');
  if (releaseSpeechProvider(provider)==='siliconflow') {
    const roots=await fs.readdir(resources);
    const exclusions=await speechExclusions(resources,provider);
    if (roots.includes('models') || exclusions.directories.length || exclusions.files.length) {
      throw new Error('cloud_speech_build_contains_local_speech_resources');
    }
  }
  await fs.writeFile(path.join(resources,'speech-provider'),provider+'\n','ascii');
  const relay=provider==='siliconflow'?releaseSpeechRelay():'';
  if(relay) await fs.writeFile(path.join(resources,'speech-relay-url'),relay+'\n','ascii');
  else await fs.unlink(path.join(resources,'speech-relay-url')).catch(e=>{if(e.code!=='ENOENT')throw e;});
}
async function assertNoLinks(root) {
  const stat=await fs.lstat(root);
  if (stat.isSymbolicLink()) throw new Error(`External link in candidate: ${root}`);
  if(!stat.isDirectory()) return;
  async function visit(directory) {
    for(const entry of await fs.readdir(directory,{withFileTypes:true})) {
      const filename=path.join(directory,entry.name);
      if(entry.isSymbolicLink()) throw new Error(`External link in candidate: ${filename}`);
      if(entry.isDirectory()) await visit(filename);
    }
  }
  await visit(root);
}
function resourceFilter(sourceRoot,filename,provider='local') {
  const relative=path.relative(sourceRoot,filename).replaceAll('\\','/');
  if(isDeerFlowArtifact(relative) || isUnbundledBackendArtifact(relative) || provider==='siliconflow' && isLocalSpeechArtifact(relative)) return false;
  if(relative.split('/').includes('__pycache__') || relative.endsWith('.pyc')) return false;
  if(OMITTED_DIRECTORIES.some(directory => relative === directory || relative.startsWith(directory + '/'))) return false;
  return !['.env','auth.json','pyvenv.cfg'].includes(path.basename(filename)) && !filename.endsWith('.dpapi');
}
async function materialize(sourceRoot, destinationRoot, names=RESOURCE_NAMES, provider='local') {
  sourceRoot=path.resolve(sourceRoot); destinationRoot=path.resolve(destinationRoot);
  releaseSpeechProvider(provider);
  if(destinationRoot===sourceRoot || destinationRoot.startsWith(sourceRoot+path.sep)) throw new Error('staging_must_be_outside_source');
  await fs.mkdir(destinationRoot,{recursive:true});
  for(const name of names.filter(name=>provider==='local' || name!=='models')) {
    if(!/^[a-z]+$/.test(name)) throw new Error('invalid_resource_name');
    const source=path.join(sourceRoot,name),target=path.join(destinationRoot,name);
    if(process.platform==='win32') {
      // Robocopy follows link targets by default. Never enable /SJ, /SL or /MIR.
      // Bounded parallel copying avoids sequential per-file overhead on Python distributions.
      const excluded=name==='backend' ? {
        directories:[path.join(sourceRoot,BACKEND_PACKAGES)],
        files:RETIRED_PLATFORM_FILES.map(entry=>path.join(sourceRoot,'backend','app',entry)),
      } :
        name==='media' ? await speechExclusions(sourceRoot,provider) : {directories:[],files:[]};
      await new Promise((resolve,reject)=>{
        const child=spawn('robocopy.exe',[source,target,'/E','/MT:16','/R:0','/W:0','/COPY:DAT','/DCOPY:DA','/NFL','/NDL','/NJH','/NJS','/NP',
          '/XD','__pycache__',...OMITTED_DIRECTORIES.map(directory=>path.join(sourceRoot,directory)),...excluded.directories,
          '/XF','*.pyc','*.dpapi','.env','auth.json','pyvenv.cfg',...excluded.files],{windowsHide:true,stdio:['ignore','pipe','pipe']});
        let details='';
        child.stdout.on('data',chunk=>{details=(details+chunk).slice(-8000);});
        child.stderr.on('data',chunk=>{details=(details+chunk).slice(-8000);});
        child.once('error',reject);
        child.once('exit',code=>{if(code!==null && code<8)resolve();else reject(new Error(`resource_copy_failed:${name}:${code}\n${details}`));});
      });
      if(name==='backend') await materializeBackendRuntime(sourceRoot,destinationRoot,provider);
    } else {
      await fs.cp(source,target,{recursive:true,dereference:true,force:true,filter:filename=>resourceFilter(sourceRoot,filename,provider)});
    }
    console.log(`Materialized ${name}`);
  }
  await assertNoLinks(destinationRoot);
}
async function refreshApplication(sourceRoot,stagedRoot,releaseRoot,kind='stage') {
  sourceRoot=path.resolve(sourceRoot);
  stagedRoot=await fs.realpath(stagedRoot);
  releaseRoot=await fs.realpath(releaseRoot);
  const boundary=path.join(releaseRoot,kind==='candidate'?'out':'staged-resources');
  if(!stagedRoot.startsWith(boundary+path.sep)) throw new Error('reuse_stage_outside_release_root');
  if(kind==='candidate' && (path.basename(stagedRoot)!=='resources' || !(await fs.stat(path.join(stagedRoot,'..','VideoActionAgent.exe'))).isFile())) throw new Error('not_a_candidate_resource_directory');
  await assertNoLinks(stagedRoot);
  for(const name of ['backend/app','reader']) {
    const target=path.resolve(stagedRoot,name);
    if(!target.startsWith(stagedRoot+path.sep)) throw new Error('refresh_target_escape');
    await fs.rm(target,{recursive:true,force:true});
    await fs.cp(path.join(sourceRoot,name),target,{recursive:true,dereference:true,filter:filename=>resourceFilter(sourceRoot,filename)});
  }
  for(const entry of await fs.readdir(path.join(sourceRoot,'backend'),{withFileTypes:true})) {
    if(entry.isFile() && entry.name.endsWith('.py')) await fs.copyFile(path.join(sourceRoot,'backend',entry.name),path.join(stagedRoot,'backend',entry.name));
  }
  await assertNoLinks(stagedRoot);
}
module.exports={
  RESOURCE_NAMES, ignoreAppFile, materialize, refreshApplication, assertNoLinks,
  releaseSpeechProvider, releaseSpeechRelay, resourceNames, isLocalSpeechArtifact, isDeerFlowArtifact, assertBackendRuntime, writeSpeechProfile,
};
