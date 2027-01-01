; Lynvia Host installer (NSIS). Admin install to Program Files so the
; firewall rules can be created; settings live in %APPDATA%\Lynvia and are
; preserved across upgrades/uninstall.
Unicode True
RequestExecutionLevel admin
!include "MUI2.nsh"
!include "LogicLib.nsh"

Name "Lynvia Host"
OutFile "${OUTFILE}"
InstallDir "$PROGRAMFILES\Lynvia"
InstallDirRegKey HKLM "Software\Lynvia" "InstallDir"
VIProductVersion "1.0.3.0"
VIAddVersionKey "ProductName" "Lynvia Host"
VIAddVersionKey "FileVersion" "1.0.3"
VIAddVersionKey "CompanyName" "Lynvia"
VIAddVersionKey "FileDescription" "Lynvia Host — phone mic, speaker and touchpad for this PC (${BITS}-bit)"

!define MUI_ICON "${DIST}\lynvia.ico"
!define MUI_UNICON "${DIST}\lynvia.ico"
!define MUI_ABORTWARNING

!define MUI_WELCOMEPAGE_TITLE "Lynvia Host — your phone becomes this PC's microphone, speaker and touchpad"
!define MUI_WELCOMEPAGE_TEXT "Lynvia will also set up the virtual microphone automatically, so muse.ai / Discord / Zoom can hear your phone: it downloads VB-CABLE from vb-audio.com (nothing is bundled), verifies it, and installs it silently. VB-CABLE is donationware by VB-Audio (Vincent Burel) — please consider donating at https://vb-audio.com/Cable/ . Your voice will NOT play on the PC speakers unless you turn speaker monitor on yourself in the app. If VB-CABLE is already installed, the download is skipped (an AudioRelay/VoiceMeeter endpoint alone does not count). Your Windows default playback/recording devices are recorded before driver setup and restored after, so the virtual cable can never swallow your PC sound. A restart may be asked for once, to finalize the driver. Afterwards open Lynvia > Microphone and press 'Test microphone' to prove apps will hear your phone."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\Lynvia.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Start Lynvia Host now"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "Lynvia Host (${BITS}-bit)" SecMain
  SectionIn RO
  ; stop a running host so files can be replaced (upgrade)
  nsExec::ExecToLog 'taskkill /IM Lynvia.exe /T /F'
  Sleep 800
  SetOutPath "$INSTDIR"
  ; Upgrade: only program files are replaced. Settings/pairings live in
  ; %APPDATA%\Lynvia and are never touched by install or uninstall.
  File /r "${DIST}\*.*"
  WriteRegStr HKLM "Software\Lynvia" "InstallDir" "$INSTDIR"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Lynvia" \
    "DisplayName" "Lynvia Host"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Lynvia" \
    "DisplayVersion" "1.0.3"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Lynvia" \
    "DisplayIcon" "$INSTDIR\lynvia.ico"
  WriteRegStr HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Lynvia" \
    "UninstallString" "$INSTDIR\Uninstall.exe"
  WriteRegDWORD HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Lynvia" \
    "NoModify" 1
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\Lynvia"
  CreateShortcut "$SMPROGRAMS\Lynvia\Lynvia Host.lnk" "$INSTDIR\Lynvia.exe" "" \
    "$INSTDIR\lynvia.ico"
  CreateShortcut "$SMPROGRAMS\Lynvia\Uninstall Lynvia.lnk" "$INSTDIR\Uninstall.exe"
  ; Firewall: profile=any on purpose. The Tailscale adapter and a LAN that
  ; Windows classified as Public are NOT private/domain, and v1.0.0 rules
  ; silently blocked pairing there. Program rule for the host runtime +
  ; explicit Lynvia ports (47813 inbound added for symmetry/robustness:
  ; speaker audio itself is host->phone outbound).
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="Lynvia Host"'
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="Lynvia Host" dir=in action=allow program="$INSTDIR\runtime\pythonw.exe" enable=yes profile=any'
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="Lynvia Ports"'
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="Lynvia Ports" dir=in action=allow protocol=UDP localport=47810,47812,47813,47814 enable=yes profile=any'
  nsExec::ExecToLog 'netsh advfirewall firewall add rule name="Lynvia Ports" dir=in action=allow protocol=TCP localport=47811 enable=yes profile=any'
SectionEnd

Section "Virtual microphone (VB-CABLE by VB-Audio, automatic)" SecVirtualMic
  ; Licensing: VB-CABLE must NOT be bundled with Lynvia (readme: package may
  ; be copied AS IS, but integrating it into another installation procedure
  ; needs the author's agreement; vb-audio.com/Services/licensing.htm only
  ; grants bundling rights for Voicemeeter). So the already-elevated
  ; installer downloads the official package from download.vb-audio.com,
  ; verifies its pinned SHA-256, runs VB-Audio's own setup silent (-i -h),
  ; restarts the Windows Audio service, and re-checks the endpoints.
  ; Already-installed virtual cable (VB-CABLE / VoiceMeeter / AudioRelay)
  ; skips the download entirely. Offline = Lynvia still installs, and the
  ; Microphone page offers the same one-click automatic setup.
  DetailPrint "Setting up the virtual microphone (VB-CABLE by VB-Audio, donationware — https://vb-audio.com/Cable/ )..."
  DetailPrint "Downloading VB-CABLE from vb-audio.com if needed (skipped if already installed)..."
  ExecWait '"$INSTDIR\runtime\python.exe" "$INSTDIR\app\main.pyw" --install-vmic --result-file "$TEMP\lynvia-vmic-result.json"' $0
  ${If} $0 == 0
    DetailPrint "Virtual microphone ready. In muse.ai / Discord / Zoom select microphone: CABLE Output. Default playback/recording devices kept unchanged."
  ${ElseIf} $0 == 2
    DetailPrint "VB-CABLE installed — a restart finalizes the driver (VB-Audio requirement)."
    IfSilent vmic_done
    MessageBox MB_YESNO|MB_ICONQUESTION "VB-CABLE (virtual microphone) is installed. VB-Audio says a restart finalizes the driver.$\r$\n$\r$\nRestart the PC now? After restarting, in muse.ai / Discord / Zoom select microphone: CABLE Output." IDYES vmic_reboot IDNO vmic_done
    vmic_reboot:
      Reboot
    vmic_done:
  ${ElseIf} $0 == 3
    DetailPrint "VB-CABLE download failed (offline?). Lynvia is installed — press 'Install virtual microphone' in the Microphone page when online."
    IfSilent vmic_offline_done
    MessageBox MB_OK|MB_ICONINFORMATION "Lynvia is installed, but VB-CABLE could not be downloaded from vb-audio.com (no internet?).$\r$\n$\r$\nWhen you are online, open Lynvia > Microphone and press 'Install virtual microphone' — it does everything automatically. Until then your voice will not play on the PC speakers (speaker monitor is off by default)."
    vmic_offline_done:
  ${Else}
    DetailPrint "Virtual microphone setup did not finish (code $0). Open Lynvia > Microphone and press 'Install virtual microphone' to retry automatically."
    IfSilent vmic_fail_done
    MessageBox MB_OK|MB_ICONEXCLAMATION "Lynvia is installed, but the virtual microphone setup did not finish.$\r$\n$\r$\nOpen Lynvia > Microphone and press 'Install virtual microphone' to retry automatically, or get VB-CABLE (donationware by VB-Audio) from https://vb-audio.com/Cable/"
    vmic_fail_done:
  ${EndIf}
SectionEnd

Section "Start with Windows (24/7, recommended)" SecAutostart
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "Lynvia" \
    '"$INSTDIR\Lynvia.exe" --hidden'
SectionEnd

Section "Desktop shortcut" SecDesktop
  CreateShortcut "$DESKTOP\Lynvia Host.lnk" "$INSTDIR\Lynvia.exe" "" \
    "$INSTDIR\lynvia.ico"
SectionEnd

LangString DESC_SecMain ${LANG_ENGLISH} "The Lynvia host app. Runs in the system tray and keeps your phone connected."
LangString DESC_SecAutostart ${LANG_ENGLISH} "Lynvia starts itself when Windows starts, so your phone reconnects without any taps."
LangString DESC_SecVirtualMic ${LANG_ENGLISH} "Automatic: downloads VB-CABLE (donationware by VB-Audio, vb-audio.com/Cable) and installs it silently so muse.ai/Discord/Zoom hear your phone as microphone 'CABLE Output'. Skipped only if VB-CABLE already exists. Your default playback/recording devices are preserved. Not bundled with Lynvia."
LangString DESC_SecDesktop ${LANG_ENGLISH} "Put a Lynvia Host shortcut on the Desktop."
!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SecMain} $(DESC_SecMain)
  !insertmacro MUI_DESCRIPTION_TEXT ${SecVirtualMic} $(DESC_SecVirtualMic)
  !insertmacro MUI_DESCRIPTION_TEXT ${SecAutostart} $(DESC_SecAutostart)
  !insertmacro MUI_DESCRIPTION_TEXT ${SecDesktop} $(DESC_SecDesktop)
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Section "Uninstall"
  nsExec::ExecToLog 'taskkill /IM Lynvia.exe /T /F'
  Sleep 800
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="Lynvia Host"'
  nsExec::ExecToLog 'netsh advfirewall firewall delete rule name="Lynvia Ports"'
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "Lynvia"
  Delete "$DESKTOP\Lynvia Host.lnk"
  RMDir /r "$SMPROGRAMS\Lynvia"
  RMDir /r "$INSTDIR"
  DeleteRegKey HKLM "Software\Microsoft\Windows\CurrentVersion\Uninstall\Lynvia"
  DeleteRegKey HKLM "Software\Lynvia"
  ; %APPDATA%\Lynvia settings intentionally kept (pairings survive reinstall)
SectionEnd
