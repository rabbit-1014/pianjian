; First trial release uses the standard independent uninstall + install path.
; Do not enter the old uninstaller's cross-volume update staging implicitly.
!macro customInit
  ${If} $perUserInstallationFolder != ""
    ${IfNot} ${Silent}
      MessageBox MB_OK|MB_ICONINFORMATION "已安装片笺。请先关闭应用，在 Windows“已安装的应用”中卸载旧版，再运行本安装包。个人资料默认保留；不要删除资料文件夹。"
    ${EndIf}
    SetErrorLevel 2
    Quit
  ${EndIf}
!macroend

!macro customInstall
  CreateShortcut "$SMPROGRAMS\片笺桌宠.lnk" "$INSTDIR\VideoActionAgent.exe" "--companion" "$INSTDIR\VideoActionAgent.exe" 0
!macroend

!macro customUnInstall
  Delete "$SMPROGRAMS\片笺桌宠.lnk"
!macroend
