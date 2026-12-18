; Inno Setup Script for Beamer Windows Receiver
; Built by build_win_app.ps1 -Release. The version is read from the repo-root VERSION file, the one
; place it is set for both apps.

#define VersionFile FileOpen(AddBackslash(SourcePath) + "..\VERSION")
#define AppVersion Trim(FileRead(VersionFile))
#expr FileClose(VersionFile)
; PrivateTest (build_win_app.ps1 -PrivateTest -Unsigned -PrivateSetup) builds an unsigned Setup of a
; stable version for install and upgrade checks, named ...-private.exe so it can never pass for the
; release asset; the stage script refuses it.
#ifdef PrivateTest
  #ifdef SignInstaller
    #error A private test Setup is never signed.
  #endif
  #define OutputSuffix "-private"
#else
  #define OutputSuffix ""
  #ifndef SignInstaller
    #if (Pos("-preview.", AppVersion) == 0) && (Pos("-alpha.", AppVersion) == 0) && (Pos("-beta.", AppVersion) == 0)
      #error Stable Beamer Setup must be built through build_win_app.ps1 -Release with signing enabled.
    #endif
  #endif
#endif
#define HeadlessRuntimeDir GetEnv("BEAMER_HEADLESS_RUNTIME_DIR")
; A beta such as 1.5.0-beta.1 names itself in the shown version, but the file version resource
; takes four integers, so it carries the release number.
#define NumericVersion Copy(AppVersion, 1, Pos("-", AppVersion + "-") - 1)
#define ShellDllHash GetSHA256OfFile(AddBackslash(SourcePath) + "dist\BeamerShell.dll")
#define ShellDllName "BeamerShell-" + ShellDllHash + ".dll"

[Setup]
AppId={{9A4E2B1F-4309-4E65-B86D-C7B9F4F64D01}
AppName=Beamer
AppVersion={#AppVersion}
VersionInfoVersion={#NumericVersion}.0
VersionInfoProductTextVersion={#AppVersion}
AppPublisher=Kalkman Code
DefaultDirName={code:GetInstallDirectory}
UsePreviousAppDir=no
DisableDirPage=yes
DisableProgramGroupPage=yes
OutputBaseFilename=Beamer-Setup-{#AppVersion}{#OutputSuffix}
Compression=lzma2/max
SolidCompression=yes
ChangesAssociations=yes
; File installation and every Beamer operation stay with the original user. Only the fixed
; maintenance script requests administrator permission.
#ifdef SecureDesktop
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
#else
PrivilegesRequired=lowest
#endif
UninstallDisplayIcon={app}\Beamer.exe
; An older elevated receiver must still be quit before its executable can be replaced.
AppMutex=Beamer.Receiver
SetupIconFile=Beamer.ico
; Beamer.exe is x64. This refuses 32-bit Windows with the installer's own message; Windows 11 on
; ARM is allowed, as it runs x64 apps under emulation.
ArchitecturesAllowed=x64compatible
; When build_win_app.ps1 passes /DSignInstaller and /Sbeamer=..., ISCC signs the setup engine
; extracted to %TEMP% during install and the uninstaller (SignedUninstaller). Without the define,
; local builds without a certificate still compile an unsigned installer.
#ifdef SignInstaller
SignTool=beamer
SignedUninstaller=yes
#endif

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
#ifdef SecureDesktop
; Selected by default. The service accepts no input until an administrator
; approves a paired computer, so installing it changes nothing on its own.
Name: "securedesktop"; Description: "Secure desktop (each paired computer needs administrator approval before it can type here)"; GroupDescription: "Windows sign-in, lock screen and permission prompts:"
#endif
; Autostart is asked for, never assumed, so it starts unticked.
Name: "autostart"; Description: "Start Beamer at sign-in"; GroupDescription: "Startup options:"; Flags: unchecked

[Files]
#ifdef SignedScriptsDir
Source: "{#SignedScriptsDir}\Invoke-InstallMaintenance.ps1"; Flags: dontcopy
Source: "{#SignedScriptsDir}\Get-InstallDirectory.ps1"; Flags: dontcopy
#else
Source: "Invoke-InstallMaintenance.ps1"; Flags: dontcopy
Source: "Get-InstallDirectory.ps1"; Flags: dontcopy
#endif
Source: "dist\Beamer.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\BeamerDropHelper.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\BeamerShell.dll"; DestDir: "{app}"; DestName: "{#ShellDllName}"; Flags: onlyifdoesntexist uninsneveruninstall
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\THIRD-PARTY-NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "assets\B612Mono-OFL.txt"; DestDir: "{app}\licences"; Flags: ignoreversion
Source: "assets\HankenGrotesk-OFL.txt"; DestDir: "{app}\licences"; Flags: ignoreversion
Source: "assets\ChakraPetch-OFL.txt"; DestDir: "{app}\licences"; Flags: ignoreversion
Source: "assets\LGPL-3.0.txt"; DestDir: "{app}\licences"; Flags: ignoreversion
Source: "assets\PyInstaller-COPYING.txt"; DestDir: "{app}\licences"; Flags: ignoreversion
Source: "{#HeadlessRuntimeDir}\Licences\GStreamer\*"; DestDir: "{app}\licences\GStreamer"; Flags: ignoreversion recursesubdirs createallsubdirs
#ifdef SecureDesktop
#ifdef SignedScriptsDir
Source: "{#SignedScriptsDir}\Manage-SecureDesktop.ps1"; DestName: "SecureDesktopSetup.ps1"; Flags: dontcopy
Source: "dist\BeamerSecure\*"; DestDir: "{commonpf64}\Beamer Secure Desktop"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: SecureDesktopWanted
Source: "{#SignedScriptsDir}\Manage-SecureDesktop.ps1"; DestDir: "{commonpf64}\Beamer Secure Desktop"; Flags: ignoreversion; Check: SecureDesktopWanted
#else
Source: "Manage-SecureDesktop.ps1"; DestName: "SecureDesktopSetup.ps1"; Flags: dontcopy
Source: "dist\BeamerSecure\*"; DestDir: "{commonpf64}\Beamer Secure Desktop"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: SecureDesktopWanted
Source: "Manage-SecureDesktop.ps1"; DestDir: "{commonpf64}\Beamer Secure Desktop"; Flags: ignoreversion; Check: SecureDesktopWanted
#endif
#endif
#ifdef SignedScriptsDir
Source: "{#SignedScriptsDir}\Install-Maintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SignedScriptsDir}\Invoke-InstallMaintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion
#else
Source: "Install-Maintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "Invoke-InstallMaintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion
#endif

[Icons]
; The same paths Install-Beamer.ps1 writes, so either installer replaces the other's shortcuts
; instead of adding a second Beamer to the Start Menu.
Name: "{autoprograms}\Beamer"; Filename: "{app}\Beamer.exe"; Parameters: "--task-start"; AppUserModelID: "uk.co.kalkman.beamer"

#ifndef SecureDesktop
[UninstallDelete]
; In-app updates stage here (update_install.py); a failed one keeps its recovery files. The
; elevated SecureDesktop build would resolve {localappdata} to the administrator's profile.
Type: filesandordirs; Name: "{localappdata}\Beamer\Updates"
#endif

#ifdef SecureDesktop
[UninstallDelete]
; Prepare creates this folder with its protected ACL before [Files] runs, so Setup did not record
; it. Remove only once the uninstaller has deleted every file in it.
Type: dirifempty; Name: "{commonpf64}\Beamer Secure Desktop"
#endif

[InstallDelete]
; Remove pre-task autostart entries so there is only one starter.
Type: files; Name: "{userstartup}\Beamer.lnk"

[Registry]
; The same legacy Run entry has the same UAC behaviour as the old Startup shortcut.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "Beamer"; Flags: deletevalue
Root: HKCU64; Subkey: "Software\Classes\CLSID\{{6AA7C967-4055-4387-B65E-21E0543C174E}"; ValueType: string; ValueData: "Beamer Beam to"; Flags: uninsdeletekey
Root: HKCU64; Subkey: "Software\Classes\CLSID\{{6AA7C967-4055-4387-B65E-21E0543C174E}\InprocServer32"; ValueType: string; ValueData: "{app}\{#ShellDllName}"
Root: HKCU64; Subkey: "Software\Classes\CLSID\{{6AA7C967-4055-4387-B65E-21E0543C174E}\InprocServer32"; ValueType: string; ValueName: "ThreadingModel"; ValueData: "Apartment"
Root: HKCU64; Subkey: "Software\Classes\AllFilesystemObjects\shellex\ContextMenuHandlers\Beamer.BeamTo"; ValueType: string; ValueData: "{{6AA7C967-4055-4387-B65E-21E0543C174E}"; Flags: uninsdeletekey

[Run]
#ifdef SignInstaller
Filename: "{app}\Beamer.exe"; Parameters: "--task-start --hidden"; Flags: nowait runasoriginaluser; Check: IsUpdateRelaunch
Filename: "{app}\Beamer.exe"; Parameters: "--task-start --hidden"; Flags: nowait runasoriginaluser; Check: IsSilentUpgrade
#endif
Filename: "{app}\Beamer.exe"; Parameters: "--task-start"; Description: "Launch Beamer"; Flags: postinstall skipifsilent nowait runasoriginaluser; Check: IsInteractiveLaunch

[UninstallRun]
; The same fixed maintenance entry removes only this user's tasks and this executable's rules.
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\Invoke-InstallMaintenance.ps1"" -ExePath ""{app}\Beamer.exe"" -Remove"; Flags: runhidden waituntilterminated; RunOnceId: "BeamerCleanup"

[Code]
var InstallDirectory: String;
    WasInstalled: Boolean;
#ifdef SecureDesktop
    SecureSetupScript: String;
    SecureWasInstalled: Boolean;
    SecureWasAutomatic: Boolean;
    SecureRetickDone: Boolean;
    SecureLastOutput: String;
#endif

function GetInstallDirectory(Param: String): String;
begin
  Result := InstallDirectory;
end;

function IsUpdateRelaunch: Boolean;
var ExpectedExe: String;
begin
  Result := False;
#ifdef SignInstaller
  ExpectedExe := ExpandConstant('{param:UPDATEEXE|}');
  if (ExpandConstant('{param:RELAUNCH|0}') = '1') and (ExpectedExe <> '') then
    Result := CompareText(ExpandFileName(ExpectedExe), ExpandFileName(ExpandConstant('{app}\Beamer.exe'))) = 0;
#endif
end;

function IsSilentUpgrade: Boolean;
begin
  Result := WizardSilent and WasInstalled and not IsUpdateRelaunch;
end;

function IsInteractiveLaunch: Boolean;
begin
  Result := not WizardSilent and not IsUpdateRelaunch;
end;

procedure InitializeWizard;
#ifdef SecureDesktop
var StartType: Cardinal;
#endif
begin
  { /DIR must not turn an update into another installation. }
  WizardForm.DirEdit.Text := InstallDirectory;
#ifdef SecureDesktop
  { Read before Prepare stops it: only a service in use (Automatic) is kept by an update. }
  SecureWasAutomatic := RegQueryDWordValue(HKLM, 'SYSTEM\CurrentControlSet\Services\BeamerSecureDesktop',
    'Start', StartType) and (StartType = 2);
#endif
end;

#ifdef SecureDesktop
procedure CurPageChanged(CurPageID: Integer);
begin
  { An in-app update saves the task unticked; a service in use keeps it ticked for the next run. }
  { Once only, so an untick followed by Back and Next is respected. }
  if (CurPageID = wpSelectTasks) and SecureWasAutomatic and not SecureRetickDone then begin
    WizardSelectTasks('securedesktop');
    SecureRetickDone := True;
  end;
end;
#endif

procedure CleanOldBeamToDlls(const Keep: String);
var Found: TFindRec; Filename: String;
begin
  if FindFirst(ExpandConstant('{app}\BeamerShell-*.dll'), Found) then
  begin
    try
      repeat
        if ((Found.Attributes and FILE_ATTRIBUTE_DIRECTORY) = 0) and
           (CompareText(Found.Name, Keep) <> 0) then
        begin
          Filename := ExpandConstant('{app}\') + Found.Name;
          if not DeleteFile(Filename) then
            Log('Retained loaded Beam to extension: ' + Filename);
        end;
      until not FindNext(Found);
    finally
      FindClose(Found);
    end;
  end;
end;

#ifdef SecureDesktop
function GetFileAttributesW(const FileName: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';

function SecurePathIsPlain(Path: String): Boolean;
var Attributes: LongWord;
begin
  Result := True;
  while Length(Path) > 3 do begin
    Attributes := GetFileAttributesW(Path);
    if (Attributes <> $FFFFFFFF) and ((Attributes and $400) <> 0) then begin
      Result := False;
      Exit;
    end;
    Path := ExtractFileDir(Path);
  end;
end;

function RunSecureAction(Action: String): Boolean;
var ExitCode: Integer; Script, OutputFile: String; Output: AnsiString;
begin
  Script := SecureSetupScript;
  if Script = '' then
    Script := ExpandConstant('{commonpf64}\Beamer Secure Desktop\Manage-SecureDesktop.ps1');
  { cmd.exe only redirects the script's output into the Setup log, so a failure says why. }
  OutputFile := ExpandConstant('{tmp}\secure-desktop-') + Lowercase(Action) + '.txt';
  DeleteFile(OutputFile);
  Result := Exec(ExpandConstant('{cmd}'), '/S /C ""' + ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe') +
    '" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + Script + '" -Action ' + Action +
    ' > "' + OutputFile + '" 2>&1"', '', SW_HIDE, ewWaitUntilTerminated, ExitCode) and (ExitCode = 0);
  SecureLastOutput := '';
  if LoadStringFromFile(OutputFile, Output) then
    SecureLastOutput := Trim(String(Output));
  Log('Secure desktop ' + Action + ' exit code ' + IntToStr(ExitCode) + ': ' + SecureLastOutput);
end;

function SecureDesktopWanted: Boolean;
begin
  { An in-app update passes /TASKS="". It must update a service in use, not leave it stopped. An
    unticked or disabled service stays off: Manage-SecureDesktop.ps1 starts only what was Automatic. }
  Result := WizardIsTaskSelected('securedesktop') or (SecureWasAutomatic and IsUpdateRelaunch);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not SecurePathIsPlain(ExpandConstant('{commonpf64}\Beamer Secure Desktop')) or
     not SecurePathIsPlain(ExpandConstant('{commonappdata}\BeamerSecureDesktop')) then begin
    Result := 'Secure desktop refuses a redirected installation or state directory.';
    Exit;
  end;
  SecureWasInstalled := FileExists(ExpandConstant('{commonpf64}\Beamer Secure Desktop\Manage-SecureDesktop.ps1'));
  if WizardIsTaskSelected('securedesktop') or SecureWasInstalled then begin
    ExtractTemporaryFile('SecureDesktopSetup.ps1');
    SecureSetupScript := ExpandConstant('{tmp}\SecureDesktopSetup.ps1');
    if not RunSecureAction('Prepare') then
      Result := 'Secure desktop could not be prepared safely. No service files have been replaced.' + #13#10#13#10 + SecureLastOutput;
  end;
end;

#endif

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
#ifdef SecureDesktop
  if (CurUninstallStep = usUninstall) and FileExists(ExpandConstant('{commonpf64}\Beamer Secure Desktop\Manage-SecureDesktop.ps1')) then begin
    if not SecurePathIsPlain(ExpandConstant('{commonpf64}\Beamer Secure Desktop')) or
       not RunSecureAction('Remove') then
      RaiseException('Secure desktop could not be removed. Its installed files have been retained.');
  end;
#endif
  if CurUninstallStep = usPostUninstall then
    CleanOldBeamToDlls('');
end;

function OperationFailure(const Action: String; const Started: Boolean; const ResultCode: Integer): String;
begin
  if ResultCode = 1223 then
    Result := 'You cancelled the permission request.'
  else if not Started then
    Result := 'Windows could not start the installer operation: ' + SysErrorMessage(ResultCode)
  else
    Result := 'Windows returned exit code ' + IntToStr(ResultCode) + '.';
  Result := Action + ' ' + Result;
end;

function MaintenanceFailure(const Started: Boolean; const ResultCode: Integer): String;
var
  Lines: TArrayOfString;
  Index: Integer;
  LogPath: String;
begin
  Result := OperationFailure('Beamer was installed, but administrator maintenance did not complete.', Started, ResultCode);
  LogPath := ExpandConstant('{app}\install-maintenance.log');
  if Started and LoadStringsFromFile(LogPath, Lines) then
    for Index := 0 to GetArrayLength(Lines) - 1 do
      Result := Result + #13#10 + Lines[Index];
  Result := Result + #13#10 + 'Maintenance log: ' + LogPath;
  Log(Result);
end;

function PowerShellPath: String;
begin
  Result := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
end;

function InitializeSetup: Boolean;
var
  ResultCode: Integer;
  Started: Boolean;
  Lines: TArrayOfString;
  ExpectedExe: String;
begin
  ExtractTemporaryFile('Invoke-InstallMaintenance.ps1');
  Started := Exec(PowerShellPath, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\Invoke-InstallMaintenance.ps1') + '" -CheckIdentityOnly', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := Started and (ResultCode = 0);
  if not Result then begin
    MsgBox('Beamer must be installed by the signed-in user. Run the installer normally; give administrator permission only when maintenance asks.', mbError, MB_OK);
    Exit;
  end;
  ExtractTemporaryFile('Get-InstallDirectory.ps1');
  Started := Exec(PowerShellPath, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\Get-InstallDirectory.ps1') + '" -OutputFile "' +
    ExpandConstant('{tmp}\beamer-install-directory.txt') + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Result := Started and (ResultCode = 0);
  if Result then
    Result := LoadStringsFromFile(ExpandConstant('{tmp}\beamer-install-directory.txt'), Lines);
  if Result then
    Result := (GetArrayLength(Lines) = 1) and (Trim(Lines[0]) <> '');
  if not Result then begin
    MsgBox('Beamer could not choose one existing installation directory. No files were changed.', mbError, MB_OK);
    Exit;
  end;
  InstallDirectory := Trim(Lines[0]);
  WasInstalled := FileExists(AddBackslash(InstallDirectory) + 'Beamer.exe');
  if ExpandConstant('{param:RELAUNCH|0}') = '1' then
  begin
#ifdef SignInstaller
    ExpectedExe := ExpandConstant('{param:UPDATEEXE|}');
    Result := (ExpectedExe <> '') and
      (CompareText(ExpandFileName(ExpectedExe), ExpandFileName(AddBackslash(InstallDirectory) + 'Beamer.exe')) = 0);
    if not Result then
      MsgBox('Update destination differs from the running Beamer installation. No files were changed.', mbError, MB_OK);
#else
    Result := False;
    MsgBox('In-app updates require a signed installer. No files were changed.', mbError, MB_OK);
#endif
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Started: Boolean;
  Failure: String;
begin
  if CurStep = ssPostInstall then
    CleanOldBeamToDlls('{#ShellDllName}');
#ifdef SecureDesktop
  if (CurStep = ssPostInstall) and SecureDesktopWanted then
    if not RunSecureAction('Install') then
      RaiseException('Secure desktop installation failed; leave the service disabled.' + #13#10#13#10 + SecureLastOutput);
#endif
  if CurStep = ssPostInstall then
  begin
    Started := Exec(PowerShellPath, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
      ExpandConstant('{app}\Invoke-InstallMaintenance.ps1') + '" -ExePath "' +
      ExpandConstant('{app}\Beamer.exe') + '"', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if (not Started) or (ResultCode <> 0) then
      RaiseException(MaintenanceFailure(Started, ResultCode));
    if not WizardIsTaskSelected('autostart') then Exit;
    Started := Exec(ExpandConstant('{app}\Beamer.exe'), '--enable-autostart', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if (not Started) or (ResultCode <> 0) then
    begin
      Failure := OperationFailure('Could not run Beamer sign-in setup.', Started, ResultCode);
      Log(Failure);
      RaiseException('Beamer was installed, but start at sign-in was not configured. ' + Failure);
    end;
  end;
end;
