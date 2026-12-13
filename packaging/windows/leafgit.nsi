; The Windows installer: unpacks the setup scripts and the .deb files, then runs install.ps1,
; which sets LeafGit up inside WSL2. Per user, no administrator rights, unsigned.
; Build with packaging/build_windows.sh. `/S /NOSETUP` only copies the files (used by CI).
Unicode true
!include "LogicLib.nsh"
!include "FileFunc.nsh"
!include "x64.nsh"

Name "LeafGit ${VERSION}"
OutFile "${OUTFILE}"
RequestExecutionLevel user
InstallDir "$LOCALAPPDATA\Programs\LeafGit"

!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\LeafGit"

Page instfiles
UninstPage uninstConfirm
UninstPage instfiles

; This installer is a 32-bit program: without Sysnative it would start a 32-bit PowerShell,
; which cannot see wsl.exe.
!macro PowerShell VAR
  StrCpy ${VAR} "$SYSDIR\WindowsPowerShell\v1.0\powershell.exe"
  ${If} ${RunningX64}
    StrCpy ${VAR} "$WINDIR\Sysnative\WindowsPowerShell\v1.0\powershell.exe"
  ${EndIf}
!macroend

Section
  SetOutPath "$INSTDIR"
  Delete "$INSTDIR\*.deb"
  File "install.ps1"
  File "uninstall.ps1"
  File "${DEBDIR}/leafgit_${VERSION}_amd64.deb"
  File "${DEBDIR}/leafgit_${VERSION}_arm64.deb"
  WriteUninstaller "$INSTDIR\uninstall.exe"
  WriteRegStr HKCU "${KEY}" "DisplayName" "LeafGit"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${KEY}" "Publisher" "Duy-Huan Nguyen"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  CreateShortcut "$SMPROGRAMS\LeafGit setup.lnk" "$SYSDIR\WindowsPowerShell\v1.0\powershell.exe" \
    '-NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\install.ps1"'

  ${GetParameters} $0
  ClearErrors
  ${GetOptions} $0 "/NOSETUP" $1
  ${If} ${Errors}
    !insertmacro PowerShell $2
    ExecWait '"$2" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\install.ps1"' $3
    ${If} $3 != 0
      MessageBox MB_OK "LeafGit is not set up yet. Run 'LeafGit setup' from the Start menu." /SD IDOK
      SetErrorLevel 2
    ${EndIf}
  ${EndIf}
SectionEnd

Section "Uninstall"
  !insertmacro PowerShell $2
  ExecWait '"$2" -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\uninstall.ps1"'
  Delete "$INSTDIR\install.ps1"
  Delete "$INSTDIR\uninstall.ps1"
  Delete "$INSTDIR\*.deb"
  Delete "$INSTDIR\uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\LeafGit setup.lnk"
  DeleteRegKey HKCU "${KEY}"
SectionEnd
