'use strict';
const path = require('node:path');
const fs = require('node:fs');
const { checkResources } = require('./build/check-resources.cjs');
const {materialize,refreshApplication,ignoreAppFile,assertNoLinks,releaseSpeechProvider,resourceNames,writeSpeechProfile}=require('./build/package-resources.cjs');
const releaseRoot=path.resolve(process.env.VAA_RELEASE_BUILD_DIR || path.join(__dirname,'out'));
const stagedRoot=process.env.VAA_STAGED_RESOURCE_DIR ? path.resolve(process.env.VAA_STAGED_RESOURCE_DIR) : path.join(releaseRoot,'staged-resources',`${process.pid}-${Date.now()}`);
const speechProvider=releaseSpeechProvider();
module.exports = {
  outDir:path.join(releaseRoot,'out'),
  packagerConfig: {
    asar: true,
    name: 'VideoActionAgent',
    executableName: 'VideoActionAgent',
    win32metadata: { ProductName: '片笺', FileDescription: '片笺' },
    icon: path.join(__dirname, 'build', 'icon.ico'),
    derefSymlinks:true,
    tmpdir:path.join(releaseRoot,'temp'),
    download:{cacheRoot:path.join(releaseRoot,'cache/electron')},
    electronZipDir:process.env.VAA_ELECTRON_ZIP_DIR || undefined,
    extraResource:resourceNames(speechProvider).map(name=>path.join(stagedRoot,name)),
    ignore:ignoreAppFile,
    afterCopyExtraResources:[async ({buildPath})=>{
      const resources=path.join(buildPath,'resources');
      await assertNoLinks(resources);
      await writeSpeechProfile(resources,speechProvider);
    }],
  },
  makers: [{ name: '@electron-forge/maker-squirrel', config: {
    name: 'VideoActionAgent', setupExe: 'Pianjian-Setup.exe', noMsi: true,
    vendorDirectory:path.join(releaseRoot,'tools/squirrel-vendor-nuget-6.14.0'),
    setupIcon:path.join(__dirname,'build','icon.ico'),
  } }],
  hooks: {prePackage:async()=>{
    if(!process.env.VAA_RELEASE_BUILD_DIR) throw new Error('VAA_RELEASE_BUILD_DIR_required');
    checkResources();
    if(process.env.VAA_STAGED_RESOURCE_DIR) await refreshApplication(__dirname,stagedRoot,releaseRoot);
    else await materialize(__dirname,stagedRoot,resourceNames(speechProvider),speechProvider);
  }},
};
