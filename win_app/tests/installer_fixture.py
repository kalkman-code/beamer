import hashlib
import os
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[2]
WIN_APP = ROOT / "win_app"
ISCC = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Inno Setup 6/ISCC.exe"
CSC = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
AVAILABLE = os.name == "nt" and ISCC.is_file() and CSC.is_file()

STUB = r'''
using System; using System.IO; using System.Threading;
[assembly: System.Reflection.AssemblyInformationalVersion("LABEL")]
class Stub {
    static int Main(string[] a) {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        File.AppendAllText(Path.Combine(folder, "trace.txt"), "LABEL " + string.Join(" ", a) + "\n");
        if (a.Length == 0 || (a[0] != "--task-start" && a[0] != "--hold")) return 0;
        bool created;
        Mutex held = new Mutex(true, "Local\\MUTEX", out created);
        string stop = Path.Combine(folder, a[0] == "--hold" ? "quit" : "stop");
        for (int i = 0; i < 6000 && !File.Exists(stop); i++) Thread.Sleep(50);
        GC.KeepAlive(held);
        return 0;
    }
}
'''

USER = "S-1-5-21-1000-2000-3000-1001"

SCRIPT_HOST = r'''
using System; using System.IO;
class Host {
    static int Main(string[] a) {
        string app = Environment.GetEnvironmentVariable("BEAMER_FIXTURE_APP");
        string name = Path.GetFileName(a[Array.IndexOf(a, "-File") + 1]);
        if (!File.Exists(a[Array.IndexOf(a, "-File") + 1])) return 98;
        if (name == "Get-InstallDirectory.ps1") { File.WriteAllText(a[Array.IndexOf(a, "-OutputFile") + 1], app); return 0; }
        if (name == "Invoke-InstallMaintenance.ps1" && Environment.GetEnvironmentVariable("BEAMER_FIXTURE_IDENTITY") == "refuse") { Console.WriteLine("other account"); return 2; }
        if (name == "Invoke-InstallMaintenance.ps1") { Console.WriteLine("S-1-5-21-1000-2000-3000-1001"); return 0; }
        if (name != "Install-Maintenance.ps1") return 99;
        if (Array.IndexOf(a, "-CheckShared") >= 0) { Console.WriteLine(Environment.GetEnvironmentVariable("BEAMER_FIXTURE_SHARED")); return 0; }
        if (Array.IndexOf(a, "-CheckLeft") >= 0) { Console.WriteLine(Environment.GetEnvironmentVariable("BEAMER_FIXTURE_LEFT") ?? "none"); return 0; }
        File.AppendAllText(Path.Combine(app, "trace.txt"), "maintenance\n");
        return int.Parse(Environment.GetEnvironmentVariable("BEAMER_FIXTURE_MAINTENANCE"));
    }
}
'''

BOUNDARY = r'''
function FixtureUnfinished(var Value: String): Boolean;
begin
  Result := GetEnv('BEAMER_FIXTURE_SERVICE') = 'unfinished';
  if Result then Value := 'Automatic';
end;

function FixtureScheme(var Value: Cardinal): Boolean;
begin
  Result := GetEnv('BEAMER_FIXTURE_SCHEME') <> '';
  if Result then Value := StrToInt(GetEnv('BEAMER_FIXTURE_SCHEME'));
end;

function FixtureRoot(const RootKey: Integer): String;
begin
  if RootKey = HKCU then Result := 'HKCU' else if RootKey = HKLM64 then Result := 'HKLM64' else Result := 'HKLM32';
  Result := AddBackslash(GetEnv('BEAMER_FIXTURE_REGISTRY')) + Result + '.ini';
end;

function InstalledValue(const RootKey: Integer; const Name: String): String;
begin
  Result := GetIniString('beamer', Name, '', FixtureRoot(RootKey));
end;

procedure SetInstalledVersion(const Version: String);
begin
  SetIniString('beamer', 'DisplayVersion', Version, FixtureRoot(HKCU));
end;

function FixtureMachinePass(const Params: String; var ResultCode: Integer): Boolean;
var Mode: String;
begin
  SetIniString('beamer', 'Inno Setup: App Path', ExpandConstant('{app}'), FixtureRoot(HKCU));
  SetInstalledVersion('new');
  Mode := GetEnv('BEAMER_FIXTURE_MACHINE');
  if Mode = 'child' then begin
    Sleep(1000);
    Result := Exec(ExpandConstant('{srcexe}'), Params, '', SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
  end else begin
    ResultCode := StrToInt(Mode);
    Result := ResultCode = 0;
  end;
  if Result then
    if CompareText(GetIniString('beamer', 'Inno Setup: App Path', '', FixtureRoot(HKLM64)), ExpandConstant('{app}')) = 0 then
      DeleteFile(FixtureRoot(HKLM64));
  if Result then
    if CompareText(GetIniString('beamer', 'Inno Setup: App Path', '', FixtureRoot(HKLM32)), ExpandConstant('{app}')) = 0 then
      DeleteFile(FixtureRoot(HKLM32));
end;

'''

REMOVAL = r'''
function FixtureElevated(const Step: String; var ResultCode: Integer): Boolean;
begin
  SaveStringToFile(ExpandConstant('{app}\..\steps.txt'), Step + #10, True);
  ResultCode := StrToInt(GetEnv('BEAMER_FIXTURE_REMOVE_' + Uppercase(Step)));
  Result := ResultCode <> 1223;
  if (Step = 'maintenance') and Result and (ResultCode <> 1) and (GetEnv('BEAMER_FIXTURE_SHARED') <> 'shared') and
     (GetEnv('BEAMER_FIXTURE_OLD_COPY') = '') then
    DelTree(GetEnv('BEAMER_FIXTURE_PROGRAMS') + '\Beamer Secure Desktop', True, True, True);
end;

'''

MACHINE_START = r'''function InitializeMachinePass: Boolean;
begin
  Result := False;
  if HasDisallowedMachineSwitch then Exit;
  InstallDirectory := ExpandConstant('{tmp}\machine-pass');
  UninstallDirectory := InstallDirectory;
  InstallingUserSid := ExpandConstant('{param:BEAMERUSER|}');
  MachineExe := ExpandConstant('{param:BEAMEREXE|}');
  Result := True;
end;

'''


def _replace(code, pattern, replacement):
    code, count = re.subn(pattern, lambda _: replacement, code, flags=re.S | re.M)
    if count != 1:
        raise AssertionError(f"Setup changed: {pattern} matched {count} times")
    return code


def _run(command):
    built = subprocess.run([str(part) for part in command], capture_output=True, text=True, timeout=90)
    if built.returncode:
        raise AssertionError(built.stdout + built.stderr)


def build(folder, secure=False, version=None, old="old", new="new", removal=False):
    mutex = "Beamer.Fixture." + hashlib.sha256(str(folder).encode()).hexdigest()[:16]
    for label, name in ((new, "Beamer.exe"), (old, "old.exe")):
        source = folder / f"{name}.cs"
        source.write_text(STUB.replace("LABEL", label).replace("MUTEX", mutex), encoding="utf-8")
        _run([CSC, "/nologo", "/target:winexe", f"/out:{folder / name}", source])
    (folder / "last.bin").write_text("new last file")
    host = folder / "host.cs"
    host.write_text(SCRIPT_HOST, encoding="utf-8")
    _run([CSC, "/nologo", "/target:exe", f"/out:{folder / 'host.exe'}", host])
    for name in ("Install-Maintenance.ps1", "Get-InstallDirectory.ps1", "Invoke-InstallMaintenance.ps1"):
        (folder / name).write_text("throw 'The stand-in host answers for this script'\n")
    text = (WIN_APP / "Beamer-Setup.iss").read_text(encoding="utf-8")
    parts = re.split(r"(?m)^(\[[^\]]+\])\s*$", text)
    sections = dict(zip(parts[1::2], parts[2::2]))
    setup = re.sub(r"(?m)^(?:AppId|AppName|SetupIconFile|OutputBaseFilename|ChangesAssociations)=.*\n", "", sections["[Setup]"])
    code = sections["[Code]"].replace("Beamer.Receiver", mutex)
    code = _replace(code, r"  Result := ShellExec\('runas', ExpandConstant\('\{srcexe\}'\).*?\(ResultCode = 0\);\n",
                    "  Result := FixtureMachinePass(Params, ResultCode);\n")
    code = _replace(code, r"\{commonpf64\}\\Beamer\\Maintenance\\'\) \+ InstallingUserSid \+ '\\Beamer\.sha256'",
                    "{tmp}\\Beamer.sha256')")
    code = _replace(code, r"^function InstalledValue\(.*?(?=^function InstalledIn\()", "")
    code = _replace(code, r"^function InitializeMachinePass: Boolean;.*?^end;\n\n", MACHINE_START)
    if removal:
        for step, name in (("secure", "RemoveSecureDesktop"), ("maintenance", "RemoveMachineMaintenance")):
            code, count = re.subn(rf"(?s)(\n(?:function|procedure) {name}\b(?:(?!\nend;).)*?)ShellExec\('runas', PowerShellPath,.*?ResultCode\)",
                                  lambda found: found.group(1) + f"FixtureElevated('{step}', ResultCode)", code, count=1)
            if count != 1:
                raise AssertionError(f"Setup changed: no elevated {step} step")
    else:
        code = re.sub(r"(?s)ShellExec\('runas', PowerShellPath,.*?ResultCode\)", "False", code)
    code = _replace(code, r"RegQueryDWordValue\(HKLM, 'SOFTWARE\\Beamer\\SecureDesktop', 'KeyScheme', Scheme\)", "FixtureScheme(Scheme)")
    code = _replace(code, r"RegQueryDWordValue\(HKLM, .*?\(StartType = 2\)", "(GetEnv('BEAMER_FIXTURE_SERVICE') = 'automatic')")
    code = _replace(code, r"RegQueryStringValue\(HKLM, 'SOFTWARE\\Beamer\\SecureDesktop', 'UnfinishedStartType', Unfinished\)",
                    "FixtureUnfinished(Unfinished)")
    code = _replace(code, r"  Result := FileExists\(ExpandConstant\('\{commonpf64\}\\Beamer Secure Desktop\\Manage-SecureDesktop\.ps1'\)\) or\n.*?;\n",
                    "  Result := GetEnv('BEAMER_FIXTURE_SERVICE') <> '';\n")
    code = _replace(code, r"^  Result := ExpandConstant\('\{sys\}\\WindowsPowerShell\\v1\.0\\powershell\.exe'\);\n",
                    "  Result := GetEnv('BEAMER_FIXTURE_HOST');\n")
    if removal:
        code = code.replace("{commonpf64}", "{%BEAMER_FIXTURE_PROGRAMS}")
    version = version or (ROOT / "VERSION").read_text().strip()
    (folder / "fixture.iss").write_text(
        f'#define AppVersion "{version}"\n#define NumericVersion "{version.split("-")[0]}"\n'
        '#define ShellDllName "fixture-shell.dll"\n' + "".join(re.findall(r"(?m)^#define (?:SecureKeyScheme|ApproveAgain|PowerShellScriptMissing) .*\n", text)) +
        '#define BeamerExeHash GetSHA256OfFile(AddBackslash(SourcePath) + "Beamer.exe")\n' + ("#define SecureDesktop\n" if secure else "") +
        "[Setup]\n" + setup +
        f"\nAppId={mutex}\nAppName=Beamer Setup fixture\nOutputDir=.\n"
        "OutputBaseFilename=setup\nCreateUninstallRegKey=no\nUsePreviousTasks=no\n"
        "CloseApplications=no\nRestartApplications=no\n"
        "[Languages]\n" + sections["[Languages]"] + "[Tasks]\n" + sections["[Tasks]"] +
        '[Files]\nSource: "Beamer.exe"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass\n'
        'Source: "last.bin"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass\n'
        'Source: "Invoke-InstallMaintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass\n'
        'Source: "Install-Maintenance.ps1"; DestDir: "{app}"; Flags: ignoreversion; Check: IsUserPass\n'
        'Source: "Install-Maintenance.ps1"; DestDir: "{code:GetUninstallDirectory}"; Flags: ignoreversion; Check: HasSeparateUninstaller\n'
        'Source: "Invoke-InstallMaintenance.ps1"; DestDir: "{code:GetUninstallDirectory}"; Flags: ignoreversion; Check: HasSeparateUninstaller\n'
        'Source: "Get-InstallDirectory.ps1"; Flags: dontcopy\n'
        'Source: "Install-Maintenance.ps1"; Flags: dontcopy\n'
        'Source: "Invoke-InstallMaintenance.ps1"; Flags: dontcopy\n'
        "#define SignInstaller\n[Run]\n" + sections["[Run]"] + "[Code]\n" + BOUNDARY + (REMOVAL if removal else "") + code, encoding="utf-8")
    _run([ISCC, "/Qp", folder / "fixture.iss"])


class Install:

    def __init__(self, fixture, name):
        self.fixture = fixture
        self.base = fixture / name
        self.app = self.base / "Beamer"
        self.registry = self.base / "registry"
        self.temporary = self.base / "temporary"
        for folder in (self.app, self.registry, self.temporary):
            folder.mkdir(parents=True)
        self.log = self.base / "setup.log"

    def register(self, root, folder=None, version="old", **values):
        lines = ["[beamer]", f"Inno Setup: App Path={folder or self.app}", f"DisplayVersion={version}"]
        lines += [f"{name}={value}" for name, value in values.items()]
        (self.registry / f"{root}.ini").write_text("\n".join(lines) + "\n")

    def registered(self, root, name):
        path = self.registry / f"{root}.ini"
        found = re.search(rf"(?m)^{re.escape(name)}=(.*)$", path.read_text()) if path.is_file() else None
        return found.group(1) if found else None

    def environment(self, machine="0", maintenance=0, service="", scheme=""):
        return dict(os.environ, TEMP=str(self.temporary), TMP=str(self.temporary),
                    BEAMER_FIXTURE_APP=str(self.app), BEAMER_FIXTURE_REGISTRY=str(self.registry),
                    BEAMER_FIXTURE_MACHINE=str(machine), BEAMER_FIXTURE_MAINTENANCE=str(maintenance),
                    BEAMER_FIXTURE_SERVICE=service, BEAMER_FIXTURE_SCHEME=str(scheme),
                    BEAMER_FIXTURE_HOST=str(self.fixture / "host.exe"))

    def run(self, *switches, **facts):
        process = subprocess.Popen(
            [str(self.fixture / "setup.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", *switches, f"/LOG={self.log}"],
            env=self.environment(**facts))
        try:
            return process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
            raise

    def trace(self):
        path = self.app / "trace.txt"
        return path.read_text().splitlines() if path.is_file() else []

    def stop(self):
        for name in ("stop", "quit"):
            (self.app / name).touch()


def first_page(install, **facts):
    import time
    import uuid
    import win32con
    import win32event
    import win32gui
    import win32process
    import win32service

    name = "BeamerSetupTest-" + uuid.uuid4().hex
    desktop = win32service.CreateDesktop(name, 0, 0x10000000, None)
    startup = win32process.STARTUPINFO()
    startup.lpDesktop = name
    process, thread, pid, _ = win32process.CreateProcess(
        None, f'"{install.fixture / "setup.exe"}" /SP- /NORESTART /LOG="{install.log}"', None, None, False,
        0x400, install.environment(**facts), None, startup)
    thread.Close()

    def read(window):
        size = win32gui.SendMessageTimeout(window, win32con.WM_GETTEXTLENGTH, 0, 0, win32con.SMTO_ABORTIFHUNG, 2000)[1]
        buffer = win32gui.PyMakeBuffer(2 * size + 2)
        win32gui.SendMessageTimeout(window, win32con.WM_GETTEXT, size + 1, buffer, win32con.SMTO_ABORTIFHUNG, 2000)
        return bytes(buffer).decode("utf-16-le", "replace").rstrip("\0")

    def children(window):
        found = []
        win32gui.EnumChildWindows(window, lambda child, _: found.append(child) or True, None)
        return [child for child in found if win32gui.IsWindowVisible(child)]

    def top(kind):
        try:
            windows = desktop.EnumDesktopWindows()
        except win32service.error:
            return None
        return next((window for window in windows
                     if win32gui.IsWindowVisible(window) and win32gui.GetClassName(window) == kind), None)

    def until(check):
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if found := check():
                return found
            time.sleep(0.1)
        raise AssertionError("Setup did not show the expected window")

    try:
        wizard = until(lambda: top("TWizardForm"))
        time.sleep(0.5)
        controls = children(wizard)
        text = "\n".join(read(child) for child in controls)
        cancel = next(child for child in controls if read(child).replace("&", "") == "Cancel")
        win32gui.PostMessage(cancel, win32con.BM_CLICK, 0, 0)
        asked = until(lambda: top("#32770"))
        win32gui.PostMessage(asked, win32con.WM_COMMAND, win32con.IDYES, 0)
        if win32event.WaitForSingleObject(process, 30000):
            raise AssertionError("Setup did not close")
        return text, win32process.GetExitCodeProcess(process)
    finally:
        if win32process.GetExitCodeProcess(process) == 259:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        process.Close()
        desktop.CloseDesktop()
