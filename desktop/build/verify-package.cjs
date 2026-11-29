'use strict';
const fs=require('node:fs/promises');
const path=require('node:path');
const crypto=require('node:crypto');
const {spawnSync}=require('node:child_process');
const {isDeepStrictEqual}=require('node:util');
const {assertNoLinks,ignoreAppFile,isLocalSpeechArtifact,isDeerFlowArtifact,assertBackendRuntime,releaseSpeechProvider,releaseSpeechRelay}=require('./package-resources.cjs');
async function verify(candidate,sourceRoot,reportPath) {
  candidate=path.resolve(candidate);sourceRoot=path.resolve(sourceRoot);
  await assertNoLinks(candidate);
  const resources=path.join(candidate,'resources');
  await assertBackendRuntime(resources);
  const speechProvider=await fs.readFile(path.join(resources,'speech-provider'),'ascii')
    .then(value=>releaseSpeechProvider(value.trim()),error=>{
      if(error.code==='ENOENT') return 'local';
      throw error;
    });
  const asar=await import('@electron/asar');
  const speechRelay=await fs.readFile(path.join(resources,'speech-relay-url'),'ascii').then(value=>releaseSpeechRelay(value.trim()),error=>{if(error.code==='ENOENT')return '';throw error;});
  if(speechRelay&&speechProvider!=='siliconflow')throw new Error('speech_relay_requires_cloud_speech');
  const archive=path.join(candidate,'resources/app.asar');
  const {NtExecutable,NtExecutableResource}=await import('resedit');
  const executable=NtExecutable.from(await fs.readFile(path.join(candidate,'VideoActionAgent.exe')));
  const integrityEntries=NtExecutableResource.from(executable).entries.filter(entry=>entry.type==='INTEGRITY' && entry.id==='ELECTRONASAR');
  if(integrityEntries.length!==1) throw new Error('exe_asar_integrity_entry_count');
  const integrity=JSON.parse(Buffer.from(integrityEntries[0].bin).toString('utf8'));
  const expected=crypto.createHash('sha256').update(asar.getRawHeader(archive).headerString).digest('hex');
  if(!integrity.some(item=>item.file.replaceAll('\\','/')==='resources/app.asar' && item.alg==='SHA256' && item.value===expected)) throw new Error('exe_asar_integrity_mismatch');
  const entries=asar.listPackage(archive);
  for(const entry of entries) if(ignoreAppFile(entry)) throw new Error(`unexpected_archive_entry:${entry}`);
  const archiveHashes=[];
  for(const name of ['electron/main.cjs','electron/main-preload.cjs','electron/backend-lifecycle.cjs','electron/companion.cjs','renderer/startup.html','renderer/startup.js','renderer/video.js','renderer/view-state.mjs','build/icon.png','build/icon.ico','LICENSE','THIRD_PARTY_NOTICES.md']) {
    const packaged=asar.extractFile(archive,name),source=await fs.readFile(path.join(sourceRoot,name));
    const digest=crypto.createHash('sha256').update(packaged).digest('hex');
    if(digest!==crypto.createHash('sha256').update(source).digest('hex')) throw new Error(`archive_source_mismatch:${name}`);
    archiveHashes.push({path:name,sha256:digest,bytes:packaged.length});
  }
  const manifest=asar.extractFile(archive,'package.json');
  const expectedManifest=JSON.parse(await fs.readFile(path.join(sourceRoot,'package.json'),'utf8'));
  for(const key of ['private','scripts','devDependencies']) delete expectedManifest[key];
  if(!isDeepStrictEqual(JSON.parse(manifest.toString('utf8')),expectedManifest)) throw new Error('archive_package_manifest_mismatch');
  const critical=['backend/desktop_service.py','backend/desktop_config.py','backend/app/runtime_paths.py',
    'backend/python/python.exe','media/python/python.exe','ffmpeg/ffmpeg.exe','ffmpeg/COPYING.GPLv3.txt'];
  if(speechProvider==='local') critical.push('models/onnx/model.int8.onnx','models/onnx/silero_vad.onnx',
    'models/onnx/tokens.txt','models/onnx/LICENSE');
  async function walk(directory,callback) {
    for(const entry of await fs.readdir(directory,{withFileTypes:true})) {
      const filename=path.join(directory,entry.name);
      if(entry.isDirectory()) await walk(filename,callback);
      else if(entry.isFile()) await callback(filename);
    }
  }
  await walk(path.join(sourceRoot,'reader'),async filename=>{critical.push(path.relative(sourceRoot,filename).replaceAll('\\','/'));});
  await walk(path.join(sourceRoot,'backend/app'),async filename=>{
    const relative=path.relative(sourceRoot,filename).replaceAll('\\','/');
    if(isDeerFlowArtifact(relative) || relative.split('/').includes('__pycache__') || relative.endsWith('.pyc') || /^backend\/app\/(checks|metadata)(\/|$)/.test(relative) || ['.env','auth.json','pyvenv.cfg'].includes(path.basename(filename))) return;
    if(!critical.includes(relative)) critical.push(relative);
  });
  for(const entry of await fs.readdir(path.join(sourceRoot,'backend'),{withFileTypes:true})) if(entry.isFile() && entry.name.endsWith('.py') && !critical.includes(`backend/${entry.name}`)) critical.push(`backend/${entry.name}`);
  const hashes=[];
  await walk(path.join(sourceRoot,'ffmpeg'),async filename=>{
    const relative=path.relative(sourceRoot,filename).replaceAll('\\','/');
    if(!critical.includes(relative)) critical.push(relative);
  });
  for(const name of critical) {
    const packaged=path.join(candidate,'resources',name);
    const source=path.join(sourceRoot,name);
    const [a,b]=await Promise.all([fs.readFile(packaged),fs.readFile(source)]);
    const digest=crypto.createHash('sha256').update(a).digest('hex');
    if(digest!==crypto.createHash('sha256').update(b).digest('hex')) throw new Error(`resource_hash_mismatch:${name}`);
    hashes.push({path:name,bytes:a.length,sha256:digest});
  }
  const privateState=[];let fileCount=0,totalBytes=0;
  await walk(candidate,async filename=>{
    fileCount++;totalBytes+=(await fs.stat(filename)).size;
    const relative=path.relative(resources,filename).replaceAll('\\','/');
    if(isDeerFlowArtifact(relative)) throw new Error('release_contains_deerflow_runtime');
    if(speechProvider==='siliconflow' && isLocalSpeechArtifact(relative)) {
      throw new Error('cloud_speech_build_contains_local_speech_resources');
    }
    if(/^(auth\.json|\.env|pyvenv\.cfg|ui-session\.json|downloader\.json|profile\.json)$/i.test(path.basename(filename)) || /\.(sqlite3?|db|dpapi)$/i.test(filename)) privateState.push(path.relative(candidate,filename));
  });
  if(privateState.length) throw new Error(`review_unexpected_state_files:${JSON.stringify(privateState)}`);
  const interpreters=[];
  const sourceModule=speechProvider==='siliconflow'?'bilibili_api':'sherpa_onnx';
  for(const [relative,module] of [['backend/python/python.exe','fastapi'],['media/python/python.exe',sourceModule]]) {
    const executable=path.join(candidate,'resources',relative);
    const environment={...process.env};for(const key of Object.keys(environment)) if(key.startsWith('VAA_') || ['PYTHONHOME','PYTHONPATH'].includes(key)) delete environment[key];
    const code=`import sys,json,pathlib,importlib.util; p=pathlib.Path(sys.prefix).resolve(); assert sys.prefix==sys.base_prefix; assert not (p/'pyvenv.cfg').exists(); assert all(pathlib.Path(x).resolve().is_relative_to(p) for x in sys.path); s=importlib.util.find_spec('${module}'); assert s and pathlib.Path(s.origin).resolve().is_relative_to(p); print(json.dumps({'prefix':str(p),'base_prefix':sys.base_prefix,'module_origin':s.origin,'sys_path':sys.path}))`;
    const run=spawnSync(executable,['-I','-B','-c',code],{windowsHide:true,cwd:candidate,env:environment,encoding:'utf8',timeout:120000});
    if(run.status!==0) throw new Error(`packaged_python_failed:${relative}:${run.status}:${run.error?.message||run.stderr}`);
    interpreters.push({resource:relative,...JSON.parse(run.stdout)});
  }
  const result={candidate,speechProvider,speechRelayConfigured:Boolean(speechRelay),fileCount,totalBytes,archiveEntries:entries,archiveHashes,exeAsarIntegrity:integrity,criticalHashes:hashes,privateState,interpreters};
  await fs.writeFile(reportPath,JSON.stringify(result,null,2)+'\n');
  console.log(JSON.stringify({candidate,speechProvider,fileCount,totalBytes,archiveEntries:entries.length,matchedResourceHashes:hashes.length,privateState:0,isolatedInterpreters:interpreters.length}));
  return result;
}
module.exports={verify};
if(require.main===module) verify(process.argv[2],path.join(__dirname,'..'),process.argv[3]).catch(error=>{console.error(error.message);process.exitCode=1;});
