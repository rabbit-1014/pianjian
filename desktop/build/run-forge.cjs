'use strict';
const fs=require('node:fs');
const path=require('node:path');
const {spawn,spawnSync}=require('node:child_process');
const crypto=require('node:crypto');
const root=process.env.VAA_RELEASE_BUILD_DIR;
if(!root || !path.isAbsolute(root)) throw new Error('Set VAA_RELEASE_BUILD_DIR to an absolute build/output directory.');
for(const name of ['temp','cache/electron','cache/npm','out']) fs.mkdirSync(path.join(root,name),{recursive:true});
if(process.argv[2]==='make') {
  const nuget=path.join(root,'tools/squirrel-vendor-nuget-6.14.0/nuget.exe');
  const expected='92dbed160ddee0f64b901e907439e021211b428e57c089ecc12fc38dcc4bd9a5';
  if(!fs.existsSync(nuget) || crypto.createHash('sha256').update(fs.readFileSync(nuget)).digest('hex')!==expected)
    throw new Error('Pinned NuGet 6.14.0 is missing or changed. Populate the build-only Squirrel vendor directory from the installed electron-winstaller/vendor and official https://dist.nuget.org/win-x86-commandline/v6.14.0/nuget.exe; see build/package-report.md.');
  const signatureEnv={...process.env,VAA_NUGET_VERIFY_PATH:nuget};
  delete signatureEnv.PSModulePath;
  const signature=spawnSync('powershell.exe',['-NoProfile','-NonInteractive','-Command',"Import-Module (Join-Path $PSHOME 'Modules/Microsoft.PowerShell.Security') -ErrorAction Stop; $vaaSignature = Get-AuthenticodeSignature -LiteralPath $env:VAA_NUGET_VERIFY_PATH; if ($vaaSignature.Status -ne 'Valid' -or $vaaSignature.SignerCertificate.Subject -notlike '*O=Microsoft Corporation*') { exit 1 }"],{windowsHide:true,encoding:'utf8',env:signatureEnv});
  if(signature.status!==0) throw new Error('Pinned NuGet Microsoft Authenticode verification failed: '+signature.stderr);
}
const pkgPath=require.resolve('@electron-forge/cli/package.json');
const pkg=JSON.parse(fs.readFileSync(pkgPath,'utf8'));
const cli=path.join(path.dirname(pkgPath),pkg.bin['electron-forge']);
const child=spawn(process.execPath,[cli,...process.argv.slice(2),'--platform','win32','--arch','x64'],{
  cwd:path.join(__dirname,'..'),windowsHide:true,stdio:'inherit',env:{...process.env,
    TEMP:path.join(root,'temp'),TMP:path.join(root,'temp'),ELECTRON_CACHE:path.join(root,'cache/electron'),
    npm_config_cache:path.join(root,'cache/npm'),XDG_CACHE_HOME:path.join(root,'cache'),
  },
});
child.on('error',error=>{console.error(error.message);process.exitCode=1;});
child.on('exit',code=>{process.exitCode=code??1;});
