'use strict';
const path=require('node:path');
const release=process.env.VAA_RELEASE_BUILD_DIR;
module.exports={
  appId:'local.video.action.agent',productName:'片笺',electronVersion:'45.1.0',
  directories:{output:release ? path.join(release,'nsis') : 'out/nsis',buildResources:__dirname},
  npmRebuild:false,forceCodeSigning:false,publish:null,
  win:{target:['nsis'],executableName:'VideoActionAgent',icon:path.join(__dirname,'icon.ico'),signAndEditExecutable:false},
  nsis:{include:path.join(__dirname,'installer.nsh'),oneClick:false,allowToChangeInstallationDirectory:true,perMachine:false,selectPerMachineByDefault:false,
    allowElevation:false,packElevateHelper:false,deleteAppDataOnUninstall:false,runAfterFinish:false,
    differentialPackage:false,useZip:true,createDesktopShortcut:true,createStartMenuShortcut:true,shortcutName:'片笺',
    installerLanguages:['zh_CN'],language:'2052',artifactName:'Pianjian-Setup-${version}.${ext}'},
};
