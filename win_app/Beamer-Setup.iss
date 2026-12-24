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
; DistDir is the full path of the dist folder inside the build folder build_win_app.ps1 prints.
#ifndef DistDir
  #error Pass /DDistDir=<build folder>\dist
#endif
#define ShellDllHash GetSHA256OfFile(AddBackslash(DistDir) + "BeamerShell.dll")
#define ShellDllName "BeamerShell-" + ShellDllHash + ".dll"
#define BeamerExeHash GetSHA256OfFile(AddBackslash(DistDir) + "Beamer.exe")
#define SecureKeyScheme 2
#define PowerShellScriptMissing -196608
#define ApproveAgain "Secure desktop must be approved again after this update. You need a keyboard or mouse plugged into this PC."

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
PrivilegesRequired=lowest
ArchitecturesInstallIn64BitMode=x64compatible
Uninstallable=not IsMachinePass
UninstallFilesDir={code:GetUninstallDirectory}
UninstallDisplayIcon={app}\Beamer.exe
; An older elevated receiver must still be quit before its executable can be replaced.
AppMutex={code:GetAppMutex}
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
Name: "securedesktop"; Description: "Secure desktop (each paired computer needs administrator approval before it can type here)"; GroupDescription: "Windows sign-in, lock screen and permission prompts:"; Flags: unchecked
#endif
; Autostart is asked for, never assumed, so it starts unticked.
Name: "autostart"; Description: "Start Beamer at sign-in"; GroupDescription: "Startup options:"; Flags: unchecked

[Files]
#ifdef SignedScriptsDir
Source: "{#SignedScriptsDir}\Invoke-InstallMaintenance.ps1"; Flags: dontcopy
Source: "{#SignedScriptsDir}\Get-InstallDirectory.ps1"; Flags: dontcopy
Source: "{#SignedScriptsDir}\Install-Maintenance.ps1"; Flags: dontcopy
#else
Source: "Invoke-InstallMaintenance.ps1"; Flags: dontcopy
Source: "Get-InstallDirectory.ps1"; Flags: dontcopy
Source: "Install-Maintenance.ps1"; Flags: dontcopy
#endif
Source: "{#DistDir}\Beamer.exe"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass
Source: "{#DistDir}\BeamerDropHelper.exe"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass
Source: "{#DistDir}\BeamerShell.dll"; DestDir: "{app}"; DestName: "{#ShellDllName}"; Flags: onlyifdoesntexist uninsneveruninstall; Check: IsUserPass
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass
Source: "..\THIRD-PARTY-NOTICES.md"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass
Source: "assets\B612Mono-OFL.txt"; DestDir: "{app}\licences"; Flags: ignoreversion; Check: IsUserPass
Source: "assets\HankenGrotesk-OFL.txt"; DestDir: "{app}\licences"; Flags: ignoreversion; Check: IsUserPass
Source: "assets\ChakraPetch-OFL.txt"; DestDir: "{app}\licences"; Flags: ignoreversion; Check: IsUserPass
Source: "assets\LGPL-3.0.txt"; DestDir: "{app}\licences"; Flags: ignoreversion; Check: IsUserPass
Source: "assets\PyInstaller-COPYING.txt"; DestDir: "{app}\licences"; Flags: ignoreversion; Check: IsUserPass
Source: "{#HeadlessRuntimeDir}\Licences\GStreamer\*"; DestDir: "{app}\licences\GStreamer"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: IsUserPass
#ifdef SecureDesktop
#ifdef SignedScriptsDir
Source: "{#SignedScriptsDir}\Manage-SecureDesktop.ps1"; DestName: "SecureDesktopSetup.ps1"; Flags: dontcopy
Source: "{#DistDir}\BeamerSecure\*"; DestDir: "{commonpf64}\Beamer Secure Desktop"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: SecureDesktopWanted
Source: "{#SignedScriptsDir}\Manage-SecureDesktop.ps1"; DestDir: "{commonpf64}\Beamer Secure Desktop"; Flags: ignoreversion; Check: SecureDesktopWanted
#else
Source: "Manage-SecureDesktop.ps1"; DestName: "SecureDesktopSetup.ps1"; Flags: dontcopy
Source: "{#DistDir}\BeamerSecure\*"; DestDir: "{commonpf64}\Beamer Secure Desktop"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: SecureDesktopWanted
Source: "Manage-SecureDesktop.ps1"; DestDir: "{commonpf64}\Beamer Secure Desktop"; Flags: ignoreversion; Check: SecureDesktopWanted
#endif
#endif
#ifdef SignedScriptsDir
Source: "{#SignedScriptsDir}\Install-Maintenance.ps1"; DestDir: "{commonpf64}\Beamer\Maintenance\{code:GetInstallingUserSid}"; Flags: ignoreversion; Check: IsMachinePass
Source: "{#SignedScriptsDir}\Install-Maintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass
Source: "{#SignedScriptsDir}\Invoke-InstallMaintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass
Source: "{#SignedScriptsDir}\Install-Maintenance.ps1"; DestDir: "{code:GetUninstallDirectory}"; Flags: ignoreversion; Check: HasSeparateUninstaller
Source: "{#SignedScriptsDir}\Invoke-InstallMaintenance.ps1"; DestDir: "{code:GetUninstallDirectory}"; Flags: ignoreversion; Check: HasSeparateUninstaller
#else
Source: "Install-Maintenance.ps1"; DestDir: "{commonpf64}\Beamer\Maintenance\{code:GetInstallingUserSid}"; Flags: ignoreversion; Check: IsMachinePass
Source: "Install-Maintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass
Source: "Invoke-InstallMaintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass
Source: "Install-Maintenance.ps1"; DestDir: "{code:GetUninstallDirectory}"; Flags: ignoreversion; Check: HasSeparateUninstaller
Source: "Invoke-InstallMaintenance.ps1"; DestDir: "{code:GetUninstallDirectory}"; Flags: ignoreversion; Check: HasSeparateUninstaller
#endif

[Icons]
; The same paths Install-Beamer.ps1 writes, so either installer replaces the other's shortcuts
; instead of adding a second Beamer to the Start Menu.
Name: "{autoprograms}\Beamer"; Filename: "{app}\Beamer.exe"; Parameters: "--task-start"; AppUserModelID: "uk.co.kalkman.beamer"; Check: IsUserPass

[UninstallDelete]
; In-app updates stage here (update_install.py); a failed one keeps its recovery files.
Type: filesandordirs; Name: "{localappdata}\Beamer\Updates"
Type: dirifempty; Name: "{localappdata}\Beamer\Runtime"; Check: not IsAdmin

[InstallDelete]
; Remove pre-task autostart entries so there is only one starter.
Type: files; Name: "{userstartup}\Beamer.lnk"; Check: IsUserPass

[Registry]
; The same legacy Run entry has the same UAC behaviour as the old Startup shortcut.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueName: "Beamer"; Flags: deletevalue; Check: IsUserPass
Root: HKCU64; Subkey: "Software\Classes\CLSID\{{6AA7C967-4055-4387-B65E-21E0543C174E}"; ValueType: string; ValueData: "Beamer Beam to"; Flags: uninsdeletekey; Check: IsUserPass
Root: HKCU64; Subkey: "Software\Classes\CLSID\{{6AA7C967-4055-4387-B65E-21E0543C174E}\InprocServer32"; ValueType: string; ValueData: "{app}\{#ShellDllName}"; Check: IsUserPass
Root: HKCU64; Subkey: "Software\Classes\CLSID\{{6AA7C967-4055-4387-B65E-21E0543C174E}\InprocServer32"; ValueType: string; ValueName: "ThreadingModel"; ValueData: "Apartment"; Check: IsUserPass
Root: HKCU64; Subkey: "Software\Classes\AllFilesystemObjects\shellex\ContextMenuHandlers\Beamer.BeamTo"; ValueType: string; ValueData: "{{6AA7C967-4055-4387-B65E-21E0543C174E}"; Flags: uninsdeletekey; Check: IsUserPass

[Run]
Filename: "{app}\Beamer.exe"; Parameters: "--task-start"; Description: "Launch Beamer"; Flags: postinstall skipifsilent nowait runasoriginaluser; Check: IsInteractiveLaunch

[Code]
var InstallDirectory: String;
    UninstallDirectory: String;
    WasInstalled: Boolean;
    MachinePass: Boolean;
    InstallingUserSid: String;
    MachineExe: String;
    MachineLastOutput: String;
    PreviousVersion: String;
    FailureExitCode: Integer;
    LeftBehind: TFileStream;
    LeftBehindFile: String;
    OlderEntryFiles: array[0..2] of TFileStream;
#ifdef SecureDesktop
    SecureSetupScript: String;
    SecureWasInstalled: Boolean;
    SecureWasAutomatic: Boolean;
    SecureTaskChecked: Boolean;
    SecureLastOutput: String;
#endif

function IsMachinePass: Boolean;
begin
  Result := MachinePass;
end;

function GetAppMutex(Param: String): String;
begin
  if ExpandConstant('{param:BEAMERMACHINE|0}') = '1' then
    Result := ''
  else
    Result := 'Beamer.Receiver';
end;

function GetCustomSetupExitCode: Integer;
begin
  Result := FailureExitCode;
end;

procedure ShowMessage(const Text: String; const Kind: TMsgBoxType);
begin
  SuppressibleMsgBox(Text, Kind, MB_OK, IDOK);
end;

function IsUserPass: Boolean;
begin
  Result := not MachinePass;
end;

function GetInstallingUserSid(Param: String): String;
begin
  Result := InstallingUserSid;
end;

function GetInstallDirectory(Param: String): String;
begin
  Result := InstallDirectory;
end;

function GetUninstallDirectory(Param: String): String;
begin
  Result := UninstallDirectory;
end;

function HasSeparateUninstaller: Boolean;
begin
  Result := not MachinePass and (CompareText(UninstallDirectory, InstallDirectory) <> 0);
end;

function UninstallScript(const Name: String): String;
begin
  Result := AddBackslash(ExtractFileDir(ExpandConstant('{uninstallexe}'))) + Name;
  if not FileExists(Result) then
    Result := ExpandConstant('{app}\') + Name;
end;

function IsUpdateRelaunch: Boolean;
var ExpectedExe: String;
begin
  Result := False;
#ifdef SignInstaller
  if MachinePass then Exit;
  ExpectedExe := ExpandConstant('{param:UPDATEEXE|}');
  if (ExpandConstant('{param:RELAUNCH|0}') = '1') and (ExpectedExe <> '') then
    Result := CompareText(ExpandFileName(ExpectedExe), ExpandFileName(ExpandConstant('{app}\Beamer.exe'))) = 0;
#endif
end;

function IsSilentUpgrade: Boolean;
begin
  Result := not MachinePass and WizardSilent and WasInstalled and not IsUpdateRelaunch;
end;

function IsInteractiveLaunch: Boolean;
begin
  Result := not MachinePass and not WizardSilent and not IsUpdateRelaunch;
end;

#ifdef SecureDesktop
function SecureServiceInstalled: Boolean;
begin
  Result := FileExists(ExpandConstant('{commonpf64}\Beamer Secure Desktop\Manage-SecureDesktop.ps1')) or
    RegKeyExists(HKLM, 'SYSTEM\CurrentControlSet\Services\BeamerSecureDesktop');
end;
#endif

#ifdef SecureDesktop
function SecureApprovalsEnd: Boolean;
var Scheme: Cardinal;
begin
  Result := SecureWasAutomatic and not (RegQueryDWordValue(HKLM, 'SOFTWARE\Beamer\SecureDesktop', 'KeyScheme', Scheme) and
    (Scheme = {#SecureKeyScheme}));
end;
#endif

procedure InitializeWizard;
#ifdef SecureDesktop
var StartType: Cardinal; Unfinished: String;
#endif
begin
  { /DIR must not turn an update into another installation. }
  WizardForm.DirEdit.Text := InstallDirectory;
#ifdef SecureDesktop
  SecureWasInstalled := SecureServiceInstalled;
  { Read before Prepare stops it: only a service in use (Automatic) is kept by an update. }
  SecureWasAutomatic := RegQueryDWordValue(HKLM, 'SYSTEM\CurrentControlSet\Services\BeamerSecureDesktop',
    'Start', StartType) and (StartType = 2);
  if not SecureWasAutomatic and RegQueryStringValue(HKLM, 'SOFTWARE\Beamer\SecureDesktop', 'UnfinishedStartType', Unfinished) then
    SecureWasAutomatic := Unfinished = 'Automatic';
  if MachinePass or not SecureApprovalsEnd then Exit;
  if WizardSilent then
    Log('{#ApproveAgain}')
  else
    CreateOutputMsgPage(wpWelcome, 'Secure desktop', '', '{#ApproveAgain}');
#endif
end;

function TasksGiven: Boolean;
var Index: Integer;
begin
  Result := False;
  for Index := 1 to ParamCount do
    if (CompareText(Copy(ParamStr(Index), 1, 7), '/TASKS=') = 0) or
       (CompareText(Copy(ParamStr(Index), 1, 12), '/MERGETASKS=') = 0) then
      Result := True;
end;

#ifdef SecureDesktop
procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpSelectTasks) and not SecureTaskChecked then begin
    if SecureWasAutomatic then
      WizardSelectTasks('securedesktop')
    else if not TasksGiven then
      WizardSelectTasks('!securedesktop');
    SecureTaskChecked := True;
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

function PowerShellPath: String;
begin
  Result := ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe');
end;

function IsPlainSid(const Value: String): Boolean;
var Index, SegmentLen, Segments: Integer;
begin
  Result := (Length(Value) > 5) and (Length(Value) < 200) and (Copy(Value, 1, 4) = 'S-1-');
  if not Result then Exit;
  SegmentLen := 0;
  Segments := 0;
  for Index := 5 to Length(Value) do begin
    if (Value[Index] >= '0') and (Value[Index] <= '9') then begin
      SegmentLen := SegmentLen + 1;
    end else if (Value[Index] = '-') and (SegmentLen > 0) then begin
      Segments := Segments + 1;
      SegmentLen := 0;
    end else begin
      Result := False;
      Exit;
    end;
  end;
  Result := (SegmentLen > 0) and (Segments >= 1);
end;

function GetFileAttributesW(const FileName: String): LongWord;
  external 'GetFileAttributesW@kernel32.dll stdcall';
function ConvertStringSecurityDescriptorToSecurityDescriptorW(
  const StringSecurityDescriptor: String; StringSDRevision: LongWord;
  var SecurityDescriptor: LongWord; SecurityDescriptorSize: LongWord): Integer;
  external 'ConvertStringSecurityDescriptorToSecurityDescriptorW@advapi32.dll stdcall';
function GetSecurityDescriptorOwner(pSecurityDescriptor: LongWord;
  var pOwner: LongWord; var lpbOwnerDefaulted: LongWord): Integer;
  external 'GetSecurityDescriptorOwner@advapi32.dll stdcall';
function GetSecurityDescriptorDacl(pSecurityDescriptor: LongWord;
  var lpbDaclPresent: LongWord; var pDacl: LongWord;
  var lpbDaclDefaulted: LongWord): Integer;
  external 'GetSecurityDescriptorDacl@advapi32.dll stdcall';
function SetNamedSecurityInfoW(const pObjectName: String; ObjectType: LongWord;
  SecurityInfo: LongWord; psidOwner, psidGroup, pDacl, pSacl: LongWord): LongWord;
  external 'SetNamedSecurityInfoW@advapi32.dll stdcall';
function LocalFree(hMem: LongWord): LongWord;
  external 'LocalFree@kernel32.dll stdcall';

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

function LockAdminTempDir: Boolean;
var
  TempDir: String;
  SD, OwnerSid, Dacl, OwnerDefaulted, DaclPresent, DaclDefaulted: LongWord;
begin
  Result := False;
  TempDir := ExpandConstant('{tmp}');
  if not SecurePathIsPlain(TempDir) then Exit;
  SD := 0;
  if ConvertStringSecurityDescriptorToSecurityDescriptorW(
    'O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)', 1, SD, 0) = 0 then Exit;
  try
    OwnerSid := 0;
    Dacl := 0;
    OwnerDefaulted := 0;
    DaclPresent := 0;
    DaclDefaulted := 0;
    if (GetSecurityDescriptorOwner(SD, OwnerSid, OwnerDefaulted) = 0) or (OwnerSid = 0) then Exit;
    if (GetSecurityDescriptorDacl(SD, DaclPresent, Dacl, DaclDefaulted) = 0) or (DaclPresent = 0) or (Dacl = 0) then Exit;
    Result := SetNamedSecurityInfoW(TempDir, 1, $80000005, OwnerSid, 0, Dacl, 0) = 0;
  finally
    if SD <> 0 then LocalFree(SD);
  end;
end;

function HasDisallowedMachineSwitch: Boolean;
var Index: Integer;
begin
  Result := False;
  for Index := 1 to ParamCount do
    if (CompareText(ParamStr(Index), '/NOREDIRECTIONGUARD') = 0) or
       (CompareText(Copy(ParamStr(Index), 1, 8), '/SAVEINF') = 0) or
       (CompareText(Copy(ParamStr(Index), 1, 8), '/LOADINF') = 0) then begin
      Result := True;
      Exit;
    end;
end;

function HasControlOrTraversal(const Value: String): Boolean;
var Index: Integer;
begin
  Result := False;
  for Index := 1 to Length(Value) do
    if Ord(Value[Index]) < 32 then begin
      Result := True;
      Exit;
    end;
  Result := (Pos('\..\', Value) > 0) or (Pos('/../', Value) > 0) or
    (Pos('\../', Value) > 0) or (Pos('/..\', Value) > 0) or
    (Pos('/', Value) > 0);
end;

function RunScript(const Script, Arguments, Name: String; var Output: String): Boolean;
var ExitCode: Integer; OutputFile: String; Text: AnsiString;
begin
  OutputFile := ExpandConstant('{tmp}\') + Name + '.txt';
  DeleteFile(OutputFile);
  Result := Exec(ExpandConstant('{cmd}'), '/D /V:OFF /S /C ""' + PowerShellPath +
    '" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + Script + '" ' + Arguments +
    ' > "' + OutputFile + '" 2>&1"', ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) and (ExitCode = 0);
  Output := '';
  if LoadStringFromFile(OutputFile, Text) then
    Output := Trim(String(Text));
  Log(Name + ' exit code ' + IntToStr(ExitCode) + ': ' + Output);
end;

function LastLine(const Text: String): String;
var Index: Integer;
begin
  Result := Trim(Text);
  for Index := Length(Result) downto 1 do
    if (Result[Index] = #10) or (Result[Index] = #13) then begin
      Result := Trim(Copy(Result, Index + 1, Length(Result)));
      Exit;
    end;
end;

function CheckSignedInUserWith(const Script, TargetSid: String; var Message: String): Boolean;
var Arguments, Output: String;
begin
  Arguments := '-CheckIdentityOnly';
  if TargetSid <> '' then Arguments := Arguments + ' -UserSid ' + TargetSid;
  Result := RunScript(Script, Arguments, 'beamer-identity', Output);
  Message := Output;
  if Result then begin
    Output := LastLine(Output);
    Result := IsPlainSid(Output) and ((TargetSid = '') or (CompareText(Output, TargetSid) = 0));
    if Result then InstallingUserSid := Output;
  end;
  if not Result and (Message = '') then
    Message := 'Setup could not confirm who is signed in to Windows. No files were changed.';
end;

function CheckSignedInUser(const TargetSid: String; var Message: String): Boolean;
begin
  ExtractTemporaryFile('Invoke-InstallMaintenance.ps1');
  Result := CheckSignedInUserWith(ExpandConstant('{tmp}\Invoke-InstallMaintenance.ps1'), TargetSid, Message);
end;

#ifdef SecureDesktop
function RunSecureAction(Action: String): Boolean;
var ExitCode: Integer; Script, OutputFile: String; Output: AnsiString;
begin
  Script := SecureSetupScript;
  if Script = '' then
    Script := ExpandConstant('{commonpf64}\Beamer Secure Desktop\Manage-SecureDesktop.ps1');
  OutputFile := ExpandConstant('{tmp}\secure-desktop-action.txt');
  DeleteFile(OutputFile);
  Result := Exec(ExpandConstant('{cmd}'), '/D /V:OFF /S /C ""' + PowerShellPath +
    '" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + Script + '" -Action ' + Action +
    ' > "' + OutputFile + '" 2>&1"', ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ExitCode) and (ExitCode = 0);
  SecureLastOutput := '';
  if LoadStringFromFile(OutputFile, Output) then
    SecureLastOutput := Trim(String(Output));
  Log('Secure desktop ' + Action + ' exit code ' + IntToStr(ExitCode) + ': ' + SecureLastOutput);
end;

function SecureDesktopRequested: Boolean;
begin
  Result := WizardIsTaskSelected('securedesktop') or SecureWasInstalled;
end;

function SecureDesktopUnticked: Boolean;
begin
  Result := SecureWasInstalled and not WizardIsTaskSelected('securedesktop') and not IsUpdateRelaunch and not WizardSilent;
end;

function SecureDesktopWanted: Boolean;
begin
  Result := MachinePass and ((ExpandConstant('{param:BEAMERSECURE|0}') = '1') or SecureWasInstalled);
end;

function SecureAction(const Action: String): String;
begin
  Result := Action;
  if ExpandConstant('{param:BEAMERSECUREOFF|0}') = '1' then
    Result := Result + ' -KeepOff';
end;
#endif

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not MachinePass then Exit;
  if not SecurePathIsPlain(ExpandConstant('{commonpf64}\Beamer\Maintenance\') + InstallingUserSid) then begin
    Result := 'Setup refuses a redirected maintenance directory.';
    Exit;
  end;
#ifdef SecureDesktop
  if not SecurePathIsPlain(ExpandConstant('{commonpf64}\Beamer Secure Desktop')) or
     not SecurePathIsPlain(ExpandConstant('{commonappdata}\BeamerSecureDesktop')) then begin
    Result := 'Secure desktop refuses a redirected installation or state directory.';
    Exit;
  end;
  if SecureDesktopWanted then begin
    ExtractTemporaryFile('SecureDesktopSetup.ps1');
    SecureSetupScript := ExpandConstant('{tmp}\SecureDesktopSetup.ps1');
    if not RunSecureAction(SecureAction('Prepare')) then
      Result := 'Secure desktop could not be prepared safely. No service files have been replaced.' + #13#10#13#10 + SecureLastOutput;
  end;
#endif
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

function CheckSharedUse(const UserSid: String; var Shared: Boolean; var Answer: String): Boolean;
begin
  Result := RunScript(UninstallScript('Install-Maintenance.ps1'), '-CheckShared -ExePath "' +
    ExpandConstant('{app}\Beamer.exe') + '" -UserSid ' + UserSid, 'beamer-shared', Answer);
  Answer := LastLine(Answer);
  Result := Result and ((Answer = 'shared') or (Answer = 'alone'));
  Shared := Result and (Answer = 'shared');
end;

function InstalledValue(const RootKey: Integer; const Name: String): String;
begin
  Result := '';
  if not RegQueryStringValue(RootKey, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{9A4E2B1F-4309-4E65-B86D-C7B9F4F64D01}_is1', Name, Result) then
    Result := '';
end;

procedure SetInstalledVersion(const Version: String);
begin
  if not RegWriteStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{9A4E2B1F-4309-4E65-B86D-C7B9F4F64D01}_is1', 'DisplayVersion', Version) then
    Log('Could not record that the update is unfinished.');
end;

function InstalledIn(const RootKey: Integer): Boolean;
var Registered: String;
begin
  Registered := InstalledValue(RootKey, 'Inno Setup: App Path');
  Result := (Registered <> '') and (CompareText(RemoveBackslashUnlessRoot(ExpandFileName(Registered)),
    RemoveBackslashUnlessRoot(ExpandFileName(InstallDirectory))) = 0);
end;

function InstalledForAllUsers: Boolean;
begin
  Result := InstalledIn(HKLM64) or InstalledIn(HKLM32);
end;

function OlderEntryFile(const Index: Integer): String;
begin
  case Index of
    0: Result := 'Beamer.exe';
    1: Result := 'Install-Maintenance.ps1';
  else
    Result := 'Invoke-InstallMaintenance.ps1';
  end;
end;

function OlderEntryNeedsFiles: Boolean;
var Folder: String; Index: Integer;
begin
  Result := False;
  InstallDirectory := ExpandConstant('{app}');
  Folder := AddBackslash(InstallDirectory);
  if not InstalledForAllUsers or not FileExists(Folder + 'unins000.exe') or
     (CompareText(Folder + 'unins000.exe', ExpandConstant('{uninstallexe}')) = 0) then Exit;
  for Index := 0 to 2 do
    if not FileExists(Folder + OlderEntryFile(Index)) then Exit;
  for Index := 0 to 2 do
    OlderEntryFiles[Index] := TFileStream.Create(Folder + OlderEntryFile(Index), fmOpenRead or fmShareDenyWrite);
  Log('Beamer.exe and its maintenance scripts stay for the older entry in Settings > Apps.');
  Result := True;
end;

procedure ReleaseOlderEntryFiles;
var Index: Integer;
begin
  for Index := 0 to 2 do
    if OlderEntryFiles[Index] <> nil then begin
      OlderEntryFiles[Index].Free;
      OlderEntryFiles[Index] := nil;
    end;
end;

function AdministratorPartsLeft(const UserSid: String): Boolean;
var Answer: String;
begin
  Result := not RunScript(UninstallScript('Install-Maintenance.ps1'), '-CheckLeft -ExePath "' +
    ExpandConstant('{app}\Beamer.exe') + '" -UserSid ' + UserSid, 'beamer-left', Answer) or
    (LastLine(Answer) <> 'none');
end;

procedure MarkLeftBehind;
begin
  if LeftBehind <> nil then Exit;
  LeftBehindFile := UninstallScript('Install-Maintenance.ps1');
  try
    LeftBehind := TFileStream.Create(LeftBehindFile, fmOpenRead or fmShareDenyWrite);
  except
    Log('Could not mark the removal as incomplete: ' + GetExceptionMessage);
  end;
end;

procedure ClearLeftBehindMark;
begin
  if LeftBehind = nil then Exit;
  LeftBehind.Free;
  LeftBehind := nil;
  if not DeleteFile(LeftBehindFile) then Log('Could not remove ' + LeftBehindFile);
  RemoveDir(ExtractFileDir(LeftBehindFile));
  RemoveDir(ExpandConstant('{app}'));
end;

#ifdef SecureDesktop
function SecureDesktopPresent: Boolean;
begin
  Result := SecureServiceInstalled or DirExists(ExpandConstant('{commonpf64}\Beamer Secure Desktop'));
end;

function RemoveSecureDesktop: Boolean;
var ResultCode: Integer; Script: String;
begin
  Script := ExpandConstant('{commonpf64}\Beamer Secure Desktop\Manage-SecureDesktop.ps1');
  Result := SecurePathIsPlain(ExpandConstant('{commonpf64}\Beamer Secure Desktop'));
  if not Result then Exit;
  Result := ShellExec('runas', PowerShellPath, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    Script + '" -Action Remove', ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
  if not Result then Log(OperationFailure('Secure desktop removal failed.', True, ResultCode));
  if not Result and (ResultCode = {#PowerShellScriptMissing}) and not SecureServiceInstalled then begin
    MarkLeftBehind;
    Result := True;
  end;
end;
#endif

function MaintenanceCopy(const UserSid: String): String;
begin
  Result := ExpandConstant('{commonpf64}\Beamer\Maintenance\') + UserSid + '\Install-Maintenance.ps1';
end;

function HasMaintenanceCopy(const UserSid: String): Boolean;
begin
  Result := SecurePathIsPlain(MaintenanceCopy(UserSid)) and FileExists(MaintenanceCopy(UserSid));
end;

procedure RemoveMachineMaintenance(const UserSid: String; const WithSecureDesktop: Boolean);
var ResultCode: Integer; Failure: String;
begin
  if ShellExec('runas', PowerShellPath, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + MaintenanceCopy(UserSid) +
    '" -ExePath "' + ExpandConstant('{app}\Beamer.exe') + '" -UserSid ' + UserSid + ' -Remove', ExpandConstant('{sys}'), SW_HIDE,
    ewWaitUntilTerminated, ResultCode) and ((ResultCode = 0) or (ResultCode = 20) or (ResultCode = 21)) then begin
    Log('Administrator removal finished; clearing unpacked copies: ' + IntToStr(ResultCode) + ' (0 cleared, 20 some left, 21 refused).');
    if ResultCode <> 0 then MarkLeftBehind;
    Exit;
  end;
  Failure := 'Administrator maintenance did not complete.';
#ifdef SecureDesktop
  if WithSecureDesktop and SecureDesktopPresent then
    Failure := 'Secure desktop could not be removed. Its installed files have been retained.';
#endif
  Failure := OperationFailure(Failure, True, ResultCode);
  if ResultCode = 1223 then Failure := Failure + ' Nothing was removed.';
  Log(Failure);
  RaiseException(Failure);
end;

procedure FinishWithoutMaintenanceCopy(const UserSid: String);
begin
  if OlderEntryNeedsFiles then Exit;
  if not AdministratorPartsLeft(UserSid) then begin
    Log('No firewall rules or start-up tasks for this Beamer.');
    Exit;
  end;
  MarkLeftBehind;
  if not SecurePathIsPlain(MaintenanceCopy(UserSid)) then begin
    Log('Refused redirected administrator maintenance path: ' + MaintenanceCopy(UserSid));
    ShowMessage('Beamer was removed, but its firewall rules and start-up tasks were left because the administrator maintenance folder is redirected.', mbError);
  end else begin
    Log('No administrator maintenance copy for ' + UserSid + '; firewall rules and tasks were left.');
    ShowMessage('Beamer was removed, but its firewall rules and start-up tasks were left because Setup''s administrator steps never completed for this account.', mbInformation);
  end;
end;

procedure ClearUnpackedCopies;
var ResultCode: Integer;
begin
  if IsAdmin then Exit;
  if Exec(ExpandConstant('{app}\Beamer.exe'), '--clear-unpacked-copies', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Log('Clear unpacked copies exit code ' + IntToStr(ResultCode))
  else
    Log('Could not clear unpacked copies: ' + SysErrorMessage(ResultCode));
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var Message: String; HasCopy, WithSecureDesktop: Boolean;
#ifdef SecureDesktop
    SharedUse: Boolean;
#endif
begin
  if CurUninstallStep = usUninstall then begin
    if not CheckSignedInUserWith(UninstallScript('Invoke-InstallMaintenance.ps1'), '', Message) then
      RaiseException(Message);
    WithSecureDesktop := False;
#ifdef SecureDesktop
    if SecureDesktopPresent then begin
      if not CheckSharedUse(InstallingUserSid, SharedUse, Message) then
        RaiseException('Beamer could not tell whether another account on this computer uses it. Nothing was removed. ' + Message);
      WithSecureDesktop := not SharedUse;
      if SharedUse then Log('Secure desktop stays for another account on this computer.');
    end;
#endif
    HasCopy := HasMaintenanceCopy(InstallingUserSid);
    ClearUnpackedCopies;
    if HasCopy then RemoveMachineMaintenance(InstallingUserSid, WithSecureDesktop);
#ifdef SecureDesktop
    if WithSecureDesktop and (not HasCopy or DirExists(ExpandConstant('{commonpf64}\Beamer Secure Desktop'))) then
      if not RemoveSecureDesktop then
        RaiseException('Secure desktop could not be removed. Its installed files have been retained.');
#endif
    if not HasCopy then FinishWithoutMaintenanceCopy(InstallingUserSid);
  end;
  if CurUninstallStep = usPostUninstall then begin
    CleanOldBeamToDlls('');
    ReleaseOlderEntryFiles;
    ClearLeftBehindMark;
  end;
end;

function SetEnvironmentVariable(const Name, Value: String): Integer;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';
function ClearEnvironmentVariable(const Name: String; Value: LongWord): Integer;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function UseSystemEnvironment: Boolean;
var Sys, Win: String;
begin
  Sys := ExpandConstant('{sys}');
  Win := ExpandConstant('{win}');
  Result := (SetEnvironmentVariable('PATH', Sys + ';' + Win + ';' + Sys + '\Wbem') <> 0) and
    (SetEnvironmentVariable('PSModulePath', Sys + '\WindowsPowerShell\v1.0\Modules') <> 0) and
    (SetEnvironmentVariable('SystemRoot', Win) <> 0) and (SetEnvironmentVariable('windir', Win) <> 0) and
    (SetEnvironmentVariable('ComSpec', Sys + '\cmd.exe') <> 0);
  ClearEnvironmentVariable('COR_ENABLE_PROFILING', 0);
  ClearEnvironmentVariable('COR_PROFILER', 0);
  ClearEnvironmentVariable('COR_PROFILER_PATH', 0);
  ClearEnvironmentVariable('COR_PROFILER_PATH_32', 0);
  ClearEnvironmentVariable('COR_PROFILER_PATH_64', 0);
end;

function InitializeMachinePass: Boolean;
var Message, SecureFlag: String; DriveLetter: Char;
begin
  Result := False;
  InstallDirectory := ExpandConstant('{tmp}\machine-pass');
  UninstallDirectory := InstallDirectory;
  if not IsAdmin then begin
    ShowMessage('The Beamer administrator steps need administrator permission. Run Beamer Setup normally; Windows asks for it.', mbError);
    Exit;
  end;
  if HasDisallowedMachineSwitch then begin
    ShowMessage('The Beamer administrator steps refused an unsafe command-line option. Run Beamer Setup normally.', mbError);
    Exit;
  end;
  if not UseSystemEnvironment then begin
    ShowMessage('The Beamer administrator steps could not start safely. No files were changed.', mbError);
    Exit;
  end;
  if not LockAdminTempDir then begin
    ShowMessage('Setup could not lock its temporary folder to administrators. No files were changed.', mbError);
    Exit;
  end;
  InstallingUserSid := ExpandConstant('{param:BEAMERUSER|}');
  MachineExe := ExpandConstant('{param:BEAMEREXE|}');
  SecureFlag := ExpandConstant('{param:BEAMERSECURE|0}') + ExpandConstant('{param:BEAMERSECUREOFF|0}');
  if (SecureFlag <> '00') and (SecureFlag <> '10') and (SecureFlag <> '11') then begin
    ShowMessage('The Beamer administrator steps received an invalid secure desktop option. Run Beamer Setup normally.', mbError);
    Exit;
  end;
  DriveLetter := #0;
  if Length(MachineExe) >= 1 then DriveLetter := MachineExe[1];
  if not IsPlainSid(InstallingUserSid) or (Pos('"', MachineExe) > 0) or (Pos('%', MachineExe) > 0) or (Length(MachineExe) < 4) or
     not (((DriveLetter >= 'A') and (DriveLetter <= 'Z')) or ((DriveLetter >= 'a') and (DriveLetter <= 'z'))) or
     (Copy(MachineExe, 2, 2) <> ':\') or HasControlOrTraversal(MachineExe) or
     (CompareText(ExtractFileName(MachineExe), 'Beamer.exe') <> 0) or
     not SecurePathIsPlain(MachineExe) or not FileExists(MachineExe) then begin
    ShowMessage('The Beamer administrator steps were started without an installed Beamer. Run Beamer Setup normally.', mbError);
    Exit;
  end;
  if not CheckSignedInUser(InstallingUserSid, Message) then begin
    ShowMessage(Message, mbError);
    Exit;
  end;
  Result := True;
end;

procedure ReadPreviousInstall;
var RootKey: Integer;
begin
  PreviousVersion := '';
  if InstalledIn(HKCU) then
    PreviousVersion := InstalledValue(HKCU, 'DisplayVersion')
  else if InstalledForAllUsers then begin
    if InstalledIn(HKLM64) then RootKey := HKLM64 else RootKey := HKLM32;
    PreviousVersion := InstalledValue(RootKey, 'DisplayVersion');
  end;
end;

procedure ChooseUninstallDirectory;
var Separate: String;
begin
  Separate := AddBackslash(InstallDirectory) + 'Uninstall';
  if InstalledForAllUsers or FileExists(Separate + '\unins000.dat') or
     (FileExists(AddBackslash(InstallDirectory) + 'unins000.dat') and not InstalledIn(HKCU)) then
    UninstallDirectory := Separate
  else
    UninstallDirectory := InstallDirectory;
end;

procedure RemoveOldAdministratorUninstaller;
var Old: String;
begin
  if (CompareText(UninstallDirectory, InstallDirectory) = 0) or InstalledForAllUsers then Exit;
  Old := AddBackslash(InstallDirectory) + 'unins000';
  if FileExists(Old + '.dat') and not DeleteFile(Old + '.dat') then Log('Could not remove ' + Old + '.dat');
  if FileExists(Old + '.exe') and not DeleteFile(Old + '.exe') then Log('Could not remove ' + Old + '.exe');
end;

function InitializeSetup: Boolean;
var
  ResultCode: Integer;
  Started: Boolean;
  Lines: TArrayOfString;
  ExpectedExe, Message: String;
begin
  MachinePass := ExpandConstant('{param:BEAMERMACHINE|0}') = '1';
  if MachinePass then begin
    Result := InitializeMachinePass;
    Exit;
  end;
  Result := CheckSignedInUser('', Message);
  if not Result then begin
    ShowMessage(Message, mbError);
    Exit;
  end;
  ExtractTemporaryFile('Get-InstallDirectory.ps1');
  Started := Exec(PowerShellPath, '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' +
    ExpandConstant('{tmp}\Get-InstallDirectory.ps1') + '" -OutputFile "' +
    ExpandConstant('{tmp}\beamer-install-directory.txt') + '"', ExpandConstant('{sys}'), SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if Started and (ResultCode = 3) and
     LoadStringsFromFile(ExpandConstant('{tmp}\beamer-install-directory.txt'), Lines) and (GetArrayLength(Lines) = 1) then begin
    Result := False;
    ShowMessage(Lines[0], mbError);
    Exit;
  end;
  Result := Started and (ResultCode = 0);
  if Result then
    Result := LoadStringsFromFile(ExpandConstant('{tmp}\beamer-install-directory.txt'), Lines);
  if Result then
    Result := (GetArrayLength(Lines) = 1) and (Trim(Lines[0]) <> '');
  if not Result then begin
    ShowMessage('Beamer could not choose one existing installation directory. No files were changed.', mbError);
    Exit;
  end;
  InstallDirectory := Trim(Lines[0]);
  ReadPreviousInstall;
  ChooseUninstallDirectory;
  WasInstalled := FileExists(AddBackslash(InstallDirectory) + 'Beamer.exe');
  if ExpandConstant('{param:RELAUNCH|0}') = '1' then
  begin
#ifdef SignInstaller
    ExpectedExe := ExpandConstant('{param:UPDATEEXE|}');
    Result := (ExpectedExe <> '') and
      (CompareText(ExpandFileName(ExpectedExe), ExpandFileName(AddBackslash(InstallDirectory) + 'Beamer.exe')) = 0);
    if not Result then
      ShowMessage('Update destination differs from the running Beamer installation. No files were changed.', mbError);
#else
    Result := False;
    ShowMessage('In-app updates require a signed installer. No files were changed.', mbError);
#endif
  end;
end;

procedure RunMachineSteps;
begin
#ifdef SecureDesktop
  if SecureDesktopWanted then
    if not RunSecureAction(SecureAction('Install')) then
      RaiseException('Secure desktop installation failed; leave the service disabled.' + #13#10#13#10 + SecureLastOutput);
#endif
  ExtractTemporaryFile('Install-Maintenance.ps1');
  if not RunScript(ExpandConstant('{tmp}\Install-Maintenance.ps1'), '-ExePath "' + MachineExe + '" -UserSid ' +
    InstallingUserSid, 'beamer-maintenance', MachineLastOutput) then
    RaiseException('Administrator maintenance did not complete.' + #13#10#13#10 + MachineLastOutput);
  if not SaveStringToFile(ExpandConstant('{commonpf64}\Beamer\Maintenance\') + InstallingUserSid + '\Beamer.sha256', '{#BeamerExeHash}', False) then
    Log('Could not record the installed Beamer.exe for the uninstaller.');
end;

function RunMachinePass(var ResultCode: Integer): Boolean;
var Params: String;
begin
  Params := '/SP- /NORESTART /NOCANCEL /BEAMERMACHINE=1 /BEAMERUSER=' + InstallingUserSid +
    ' /BEAMEREXE="' + ExpandConstant('{app}\Beamer.exe') + '"';
#ifdef SecureDesktop
  if SecureDesktopRequested then Params := Params + ' /BEAMERSECURE=1' else Params := Params + ' /BEAMERSECURE=0';
  if SecureDesktopUnticked then Params := Params + ' /BEAMERSECUREOFF=1';
#endif
  if WizardSilent then
    Params := '/VERYSILENT /SUPPRESSMSGBOXES ' + Params
  else
    Params := '/SILENT ' + Params;
  Log('Starting the administrator pass: ' + Params);
  Result := ShellExec('runas', ExpandConstant('{srcexe}'), Params, ExpandConstant('{sys}'), SW_SHOWNORMAL, ewWaitUntilTerminated, ResultCode) and
    (ResultCode = 0);
end;

procedure RelaunchBeamer;
#ifdef SignInstaller
var ResultCode: Integer;
#endif
begin
#ifdef SignInstaller
  if not (IsUpdateRelaunch or IsSilentUpgrade) then Exit;
  if not ExecAsOriginalUser(ExpandConstant('{app}\Beamer.exe'), '--task-start --hidden', ExpandConstant('{app}'),
    SW_SHOWNORMAL, ewNoWait, ResultCode) then
    Log('Could not restart Beamer: ' + SysErrorMessage(ResultCode));
#endif
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ResultCode: Integer;
  Started: Boolean;
  Failure: String;
begin
  if CurStep <> ssPostInstall then Exit;
  FailureExitCode := 4;
  if MachinePass then begin
    RunMachineSteps;
    FailureExitCode := 0;
    Exit;
  end;
  CleanOldBeamToDlls('{#ShellDllName}');
  ClearUnpackedCopies;
  if not RunMachinePass(ResultCode) then begin
    if ResultCode = 1223 then FailureExitCode := 5;
    if PreviousVersion <> '' then SetInstalledVersion(PreviousVersion);
    Failure := OperationFailure('Beamer was installed for you, but the administrator steps did not complete.', True, ResultCode);
    if ResultCode <> 1223 then
      Failure := Failure + ' Run Beamer Setup again; when Windows asks, an administrator can type their name and password.';
    Log(Failure);
    RaiseException(Failure);
  end;
  FailureExitCode := 0;
  RemoveOldAdministratorUninstaller;
  RelaunchBeamer;
  if not WizardIsTaskSelected('autostart') then Exit;
  Started := Exec(ExpandConstant('{app}\Beamer.exe'), '--enable-autostart', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  if (not Started) or (ResultCode <> 0) then
  begin
    Failure := OperationFailure('Could not run Beamer sign-in setup.', Started, ResultCode);
    Log(Failure);
    RaiseException('Beamer was installed, but start at sign-in was not configured. ' + Failure);
  end;
end;
