"""Prepare a signed ordinary-user update before normal application shutdown."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid


SIGNER_THUMBPRINT = 'EA6F2A81A84E49D31FF7965A50D7DE771601DA0A'
MAX_INSTALLER_BYTES = 150 * 1024 * 1024
STALE_STAGE_SECONDS = 7 * 24 * 60 * 60
READY_TIMEOUT_SECONDS = 30
_VERSION = re.compile(r'\d{1,4}\.\d{1,4}\.\d{1,4}(?:-(?:alpha|beta|rc)\.\d{1,4})?', re.ASCII)
_DIGEST = re.compile(r'[a-fA-F0-9]{64}', re.ASCII)
_NO_WINDOW = 0x08000000


class UpdateInstallError(OSError):
    pass


_VERIFY = r'''
function Assert-PlainPath([string]$Path) {
    $cursor = [System.IO.Path]::GetFullPath($Path)
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            if ((Get-Item -LiteralPath $cursor -Force).Attributes -band [System.IO.FileAttributes]::ReparsePoint) {
                throw 'The updater refuses redirected paths'
            }
        }
        $parent = [System.IO.Path]::GetDirectoryName($cursor)
        if ($parent -eq $cursor) { break }
        $cursor = $parent
    }
}
function Read-Digest([string]$Path) {
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open,
        [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
    $hash = [System.Security.Cryptography.SHA256]::Create()
    try { return [System.BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '').ToLowerInvariant() }
    finally { $hash.Dispose(); $stream.Dispose() }
}
function ConvertTo-PlainVersion($Value) {
    # Inno Setup pads its ProductVersion with spaces to 50 characters, and a Beamer.exe built before
    # 1.6.0's version resource carries none at all ($null); both read as the plain text.
    return ([string]$Value).TrimEnd([char[]]@(' ', [char]0))
}
function Get-ProductVersion([string]$Path) {
    return ConvertTo-PlainVersion ([System.Diagnostics.FileVersionInfo]::GetVersionInfo($Path).ProductVersion)
}
function Open-VerifiedInstaller([string]$Path, [string]$Digest, [string]$Version) {
    Assert-PlainPath $Path
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open,
        [System.IO.FileAccess]::Read, [System.IO.FileShare]::Read)
    $hash = [System.Security.Cryptography.SHA256]::Create()
    try {
        $actual = [System.BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-', '')
        if ($actual -ine $Digest) { throw 'The staged installer failed its SHA-256 check' }
        $signature = Get-AuthenticodeSignature -LiteralPath $Path
        if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate -or
            $signature.SignerCertificate.Thumbprint -ine '@SIGNER@') {
            throw 'The installer signature is not valid for the expected publisher'
        }
        if ((Get-ProductVersion $Path) -cne $Version) {
            throw 'The installer version differs from the offered release'
        }
        return ,$stream
    } catch { $stream.Dispose(); throw }
    finally { $hash.Dispose() }
}
function Get-RawSecurity([string]$Path) {
    # Read through .NET rather than Get-Acl, and judge the raw ACEs, so callback (conditional) and
    # object ACEs cannot pass as ordinary rules.
    $sddl = [System.IO.Directory]::GetAccessControl($Path).GetSecurityDescriptorSddlForm(
        [System.Security.AccessControl.AccessControlSections]'Owner, Access')
    return New-Object System.Security.AccessControl.RawSecurityDescriptor($sddl)
}
function Assert-UpdateRoot([string]$Root) {
    # %TEMP% can carry write grants for other accounts (a sandboxed build account adds them), so
    # updates stage under Beamer's own folder: owned by the user, protected, and open only to the
    # user, SYSTEM and Administrators. Anything wider is refused rather than repaired.
    Assert-PlainPath $Root
    $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trusted = @($sid, 'S-1-5-18', 'S-1-5-32-544')
    if (-not (Test-Path -LiteralPath $Root -PathType Container)) { throw ('Beamer''s update folder is missing: ' + $Root) }
    $raw = Get-RawSecurity $Root
    if ($raw.Owner.Value -ne $sid) {
        throw ('Beamer''s update folder belongs to another account; delete it to let Beamer recreate it: ' + $Root)
    }
    # 0x1000 is DiscretionaryAclProtected and 0x08 InheritOnly: Windows PowerShell 5.1 cannot -band
    # the byte-based AceFlags enum, so the masks are integers.
    $private = ([int]$raw.ControlFlags -band 0x1000) -and
        $null -ne $raw.DiscretionaryAcl
    if ($private) {
        foreach ($ace in $raw.DiscretionaryAcl) {
            if ($ace.AceType -ne [System.Security.AccessControl.AceType]::AccessAllowed -or
                ([int]$ace.AceFlags -band 0x08) -or
                $ace.SecurityIdentifier.Value -notin $trusted) { $private = $false }
        }
    }
    if (-not $private) {
        throw ('Beamer''s update folder permits another account; delete it to let Beamer recreate it: ' + $Root)
    }
    # Whoever can rename entries in the folder above could swap this one out between checks.
    $parent = Get-RawSecurity (Split-Path -Parent $Root)
    if ($parent.Owner.Value -notin $trusted) {
        throw ('The folder above Beamer''s update folder belongs to another account: ' + (Split-Path -Parent $Root))
    }
    # OWNER RIGHTS, which Python's private folders carry, means that trusted owner.
    $trusted += 'S-1-3-4'
    $writes = 0x500D0156  # write data, append, EA, delete child, attributes, delete, DAC, owner, generic all/write
    foreach ($ace in @($parent.DiscretionaryAcl)) {
        if ($null -ne $ace -and $ace.AceType -ne [System.Security.AccessControl.AceType]::AccessDenied -and
            -not ([int]$ace.AceFlags -band 0x08) -and
            ([int]$ace.AccessMask -band $writes) -and
            -not ($ace -is [System.Security.AccessControl.KnownAce] -and $ace.SecurityIdentifier.Value -in $trusted)) {
            throw ('The folder above Beamer''s update folder permits writes from another account: ' + (Split-Path -Parent $Root))
        }
    }
}
function Initialize-UpdateRoot([string]$Root) {
    Assert-PlainPath $Root
    if (-not (Test-Path -LiteralPath $Root)) {
        [System.IO.Directory]::CreateDirectory((Split-Path -Parent $Root)) | Out-Null
        $sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $acl = New-Object System.Security.AccessControl.DirectorySecurity
        $acl.SetSecurityDescriptorSddlForm(('O:' + $sid + 'D:P(A;OICI;FA;;;' + $sid + ')(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'))
        [System.IO.Directory]::CreateDirectory($Root, $acl) | Out-Null
    }
    Assert-UpdateRoot $Root
}
function Assert-OrdinaryUser {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object System.Security.Principal.WindowsPrincipal($identity)
    if ($principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run Beamer without administrator permission to use in-app updates'
    }
}
'''.replace('@SIGNER@', SIGNER_THUMBPRINT)


_HELPER = r'''param(
    [int]$ProcessId, [string]$ProcessStart, [string]$RunningExe,
    [string]$OriginalDigest, [string]$ExpectedDigest,
    [string]$ExpectedVersion, [string]$InstalledVersion, [string]$StageName
)
$ErrorActionPreference = 'Stop'
@VERIFY@
$Stage = $PSScriptRoot
function Publish-Receipt([string]$Name, [hashtable]$Value) {
    $temporary = Join-Path $Stage ('.receipt-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [System.IO.File]::WriteAllText($temporary, ($Value | ConvertTo-Json -Compress))
        [System.IO.File]::Move($temporary, (Join-Path $Stage $Name))
    } finally { [System.IO.File]::Delete($temporary) }
}
$installerLock = $null
$mutex = $null
$locked = $false
$installationStarted = $false
$backupValid = $false
$success = $false
$closed = $false
try {
    Assert-OrdinaryUser
    Assert-UpdateRoot (Split-Path -Parent $Stage)
    Assert-PlainPath $Stage
    Assert-PlainPath $RunningExe
    if ((Split-Path -Leaf $Stage) -cne $StageName -or
        [System.IO.File]::ReadAllText((Join-Path $Stage '.beamer-update')) -cne $StageName) {
        throw 'The updater staging marker changed'
    }
    $Installer = Join-Path $Stage ('Beamer-Setup-' + $ExpectedVersion + '.exe')
    $installerLock = Open-VerifiedInstaller $Installer $ExpectedDigest $ExpectedVersion
    $app = Get-Process -Id $ProcessId -ErrorAction Stop
    if ([System.IO.Path]::GetFullPath($app.Path) -ine [System.IO.Path]::GetFullPath($RunningExe) -or
        $app.StartTime.ToFileTimeUtc().ToString() -cne $ProcessStart -or
        $app.SessionId -ne (Get-Process -Id $PID).SessionId) {
        throw 'The original Beamer process changed'
    }
    $directory = Split-Path -Parent $RunningExe
    $pathBytes = [System.Text.Encoding]::UTF8.GetBytes($directory.ToLowerInvariant())
    $pathHash = [System.Security.Cryptography.SHA256]::Create()
    try { $name = [System.BitConverter]::ToString($pathHash.ComputeHash($pathBytes)).Replace('-', '') }
    finally { $pathHash.Dispose() }
    $mutex = New-Object System.Threading.Mutex($false, ('Local\Beamer.Update.' + $name))
    $locked = $mutex.WaitOne(0)
    if (-not $locked) { throw 'Another Beamer update is already running' }
    if ((Read-Digest $RunningExe) -ine $OriginalDigest) { throw 'The installed Beamer changed before updating' }
    if ((Get-ProductVersion $RunningExe) -cne $InstalledVersion) {
        throw 'The installed Beamer version changed before updating'
    }
    Publish-Receipt 'ready.json' @{stage=$StageName; pid=$ProcessId}
    if (-not $app.WaitForExit(120000)) { throw 'Beamer did not finish closing; no update was installed' }
    if (Test-Path -LiteralPath (Join-Path $Stage 'cancelled')) { throw 'The update was cancelled before installation' }
    $closed = $true
    Assert-UpdateRoot (Split-Path -Parent $Stage)
    Assert-PlainPath $directory
    if ((Read-Digest $RunningExe) -ine $OriginalDigest) { throw 'Another operation replaced Beamer; no update was installed' }
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $backup = Join-Path $Stage 'previous.zip'
    $managed = @('Beamer.exe', 'BeamerDropHelper.exe', 'Install-Maintenance.ps1',
        'Invoke-InstallMaintenance.ps1', 'LICENSE', 'THIRD-PARTY-NOTICES.md')
    foreach ($item in Get-ChildItem -LiteralPath $directory -Filter 'BeamerShell*.dll' -File) {
        if ($item.Name -match '^BeamerShell(?:-[a-fA-F0-9]{64})?\.dll$') { $managed += $item.Name }
    }
    $archive = [System.IO.Compression.ZipFile]::Open($backup, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($name in $managed) {
            $file = Join-Path $directory $name
            if (Test-Path -LiteralPath $file -PathType Leaf) {
                Assert-PlainPath $file
                [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file, $name) | Out-Null
            }
        }
    } finally { $archive.Dispose() }
    $archive = [System.IO.Compression.ZipFile]::OpenRead($backup)
    try {
        $entry = $archive.GetEntry('Beamer.exe')
        if ($null -eq $entry) { throw 'The rollback archive has no Beamer executable' }
        $previous = $entry.Open()
        $hash = [System.Security.Cryptography.SHA256]::Create()
        try {
            $previousDigest = [System.BitConverter]::ToString($hash.ComputeHash($previous)).Replace('-', '')
            if ($previousDigest -ine $OriginalDigest) { throw 'The rollback application changed during archival' }
        } finally { $hash.Dispose(); $previous.Dispose() }
    } finally { $archive.Dispose() }
    $backupValid = $true
    $arguments = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/NORESTARTAPPLICATIONS',
        '/TASKS=""', '/RELAUNCH=1', ('/UPDATEEXE="' + $RunningExe + '"'),
        ('/LOG="' + (Join-Path $Stage 'setup.log') + '"'))
    $installationStarted = $true
    $setup = Start-Process -FilePath $Installer -ArgumentList $arguments -PassThru -WindowStyle Hidden
    $null = $setup.Handle
    $setup.WaitForExit()
    if ($setup.ExitCode -ne 0) { throw ('The installer returned exit code ' + $setup.ExitCode) }
    $success = $true
} catch {
    $failure = $_.Exception.Message
    $restored = $false
    if ($installationStarted -and $backupValid) {
        try {
            Assert-PlainPath $directory
            # The default installation holds Beamer's update folder, which Assert-UpdateRoot covers.
            foreach ($top in Get-ChildItem -LiteralPath $directory -Force) {
                if ($top.FullName -ieq (Split-Path -Parent $Stage)) { continue }
                $items = @($top)
                if ($top.PSIsContainer -and -not ($top.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                    $items += @(Get-ChildItem -LiteralPath $top.FullName -Recurse -Force)
                }
                foreach ($item in $items) {
                    if ($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) { throw 'Rollback refuses redirected paths' }
                }
            }
            $restore = Join-Path $Stage 'restore'
            [System.IO.Compression.ZipFile]::ExtractToDirectory($backup, $restore)
            foreach ($item in Get-ChildItem -LiteralPath $restore -Force) {
                $current = Join-Path $directory $item.Name
                if ((Test-Path -LiteralPath $current -PathType Leaf) -and
                    (Read-Digest $current) -ieq (Read-Digest $item.FullName)) { continue }
                Copy-Item -LiteralPath $item.FullName -Destination $directory -Recurse -Force
            }
            $restored = (Read-Digest $RunningExe) -ieq $OriginalDigest
        } catch { $failure += '; rollback: ' + $_.Exception.Message }
        finally {
            if (Test-Path -LiteralPath (Join-Path $Stage 'restore')) {
                Assert-PlainPath (Join-Path $Stage 'restore')
                Remove-Item -LiteralPath (Join-Path $Stage 'restore') -Recurse -Force
            }
        }
    }
    Publish-Receipt 'result.json' @{status='failed'; error=$failure; application_restored=$restored}
    exit 1
} finally {
    if ($null -ne $installerLock) { $installerLock.Dispose() }
    if ($locked) { $mutex.ReleaseMutex() }
    if ($null -ne $mutex) { $mutex.Dispose() }
    if ($success) {
        Assert-PlainPath $Stage
        Remove-Item -LiteralPath $Stage -Recurse -Force
    } elseif ($closed) {
        try {
            $reopen = @()
            if ((Read-Digest $RunningExe) -ieq $OriginalDigest) {
                $reopen = @('--task-start', '--update-failed', $ExpectedVersion)
            } elseif ($installationStarted) {
                (Open-VerifiedInstaller $RunningExe (Read-Digest $RunningExe) $ExpectedVersion).Dispose()
                $reopen = @('--task-start')
            }
            if ($reopen) {
                Start-Process -FilePath $RunningExe -WorkingDirectory $directory -ArgumentList $reopen
            }
        } catch { [System.IO.File]::WriteAllText((Join-Path $Stage 'reopen.log'), $_.Exception.Message) }
    }
}
'''.replace('@VERIFY@', _VERIFY)


def _quote(value):
    return "'" + re.sub("(['\u2018-\u201b])", r"\1\1", str(value)) + "'"


def _sha256(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _powershell():
    return str(Path(os.environ.get('SystemRoot', r'C:\Windows')) /
               'System32/WindowsPowerShell/v1.0/powershell.exe')


def _powershell_env():
    # Started from PowerShell 7, Beamer inherits its PSModulePath, and Windows PowerShell 5.1 then
    # cannot load Get-Acl or Get-AuthenticodeSignature. Without the variable, 5.1 uses its own.
    return {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}


def update_root():
    """%LOCALAPPDATA%\\Beamer\\Updates, never %TEMP%: the helper scripts create and verify its DACL."""
    base = os.environ.get('LOCALAPPDATA', '')
    if not os.path.isabs(base):
        raise UpdateInstallError('Windows updates need an absolute LOCALAPPDATA folder')
    return Path(os.path.abspath(base)) / 'Beamer' / 'Updates'


def _sweep_stale_stages(root, keep, now=None):
    """A failed update keeps its stage for recovery; nothing else would ever remove one here."""
    cutoff = (time.time() if now is None else now) - STALE_STAGE_SECONDS
    for stage in root.iterdir():
        try:
            if stage != keep and _owned_stage(stage) and stage.stat().st_mtime < cutoff:
                shutil.rmtree(stage)
        except OSError:
            continue


def _owned_stage(stage):
    return (re.fullmatch(r'BeamerUpdate-[a-f0-9]{32}', stage.name) is not None
            and not stage.is_symlink() and stage.is_dir()
            and not (stage / '.beamer-update').is_symlink()
            and (stage / '.beamer-update').read_text(encoding='utf-8') == stage.name)


def _remove_stage(stage):
    if not stage.exists():
        return True
    if not _owned_stage(stage):
        raise UpdateInstallError('The updater staging marker changed; recovery files were retained')
    shutil.rmtree(stage)
    return True


def _read_receipt(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (FileNotFoundError, PermissionError):
        return None


class PreparedUpdate:
    def __init__(self, stage, version, digest, running_exe, process_id, process_start, original_digest, installed_version, popen):
        self.helper = stage / 'install.ps1'
        self.receipt_path = stage / 'result.json'
        self._stage, self._version, self._digest = stage, version, digest
        self._running_exe, self._process_id = running_exe, process_id
        self._process_start, self._original_digest = process_start, original_digest
        self._installed_version = installed_version
        self._popen = popen
        self._process = None
        self._launched = False

    def cleanup(self):
        if self._launched or (self._process is not None and self._process.poll() is None):
            return False
        return _remove_stage(self._stage)

    def _stop(self):
        if self._process is not None and self._process.poll() is None:
            (self._stage / 'cancelled').touch()
            self._process.terminate()
            try:
                self._process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                return

    def launch(self):
        if self._launched:
            raise UpdateInstallError('The update helper was already launched')
        try:
            if not _owned_stage(self._stage) or not self.helper.is_file() or self.helper.is_symlink():
                raise UpdateInstallError('The prepared update is no longer available')
            command = [_powershell(), '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
                '-ExecutionPolicy', 'Bypass', '-File', str(self.helper), '-ProcessId', str(self._process_id),
                '-ProcessStart', self._process_start, '-RunningExe', str(self._running_exe),
                '-OriginalDigest', self._original_digest, '-ExpectedDigest', self._digest,
                '-ExpectedVersion', self._version, '-InstalledVersion', self._installed_version,
                '-StageName', self._stage.name]
            self._process = self._popen(command, cwd=str(self._stage.parent), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                env=_powershell_env() | {'PYINSTALLER_RESET_ENVIRONMENT': '1'},
                creationflags=_NO_WINDOW | 0x00000200)
            deadline = time.monotonic() + READY_TIMEOUT_SECONDS
            while True:
                failure = _read_receipt(self.receipt_path)
                if failure is not None:
                    raise UpdateInstallError(failure.get('error') or 'The updater helper refused the update')
                receipt = _read_receipt(self._stage / 'ready.json')
                if receipt is not None:
                    if receipt != {'stage': self._stage.name, 'pid': self._process_id}:
                        raise UpdateInstallError('The updater readiness receipt changed')
                    if self._process.poll() is not None:
                        raise UpdateInstallError('The updater helper exited before shutdown')
                    self._launched = True
                    return True
                if self._process.poll() is not None:
                    raise UpdateInstallError('The updater helper exited before it was ready')
                if time.monotonic() >= deadline:
                    raise UpdateInstallError('The updater helper did not become ready; Beamer was left running')
                time.sleep(0.05)
        except Exception as exc:
            self._stop()
            self.cleanup()
            if isinstance(exc, UpdateInstallError):
                raise
            raise UpdateInstallError(str(exc)) from exc


def prepare_update(asset_path, version, digest, running_exe, pid=None, *, running_version, runner=None, popen=None):
    """Validate and stage only; launch waits for a bounded helper readiness acknowledgement.

    `running_version` is the running app's VERSION. Beamer.exe's ProductVersion must equal it, and the
    helper checks it again before installing, so the update replaces the Beamer that offered it."""
    if not isinstance(version, str) or _VERSION.fullmatch(version) is None:
        raise ValueError('Unsupported update version')
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        raise ValueError('Expected SHA-256 must contain 64 hexadecimal characters')
    from core.updates import newer_release
    if newer_release(running_version, {'tag_name': version}) is None:
        raise UpdateInstallError('The offered update is not newer than the installed Beamer')
    process_id = os.getpid() if pid is None else pid
    if type(process_id) is not int or process_id <= 0:
        raise ValueError('The Beamer process ID is invalid')
    asset, executable = Path(asset_path), Path(running_exe)
    if (not asset.is_absolute() or not asset.is_file() or asset.is_symlink()
            or not 0 < asset.stat().st_size <= MAX_INSTALLER_BYTES):
        raise UpdateInstallError('The downloaded installer is unavailable or exceeds its size limit')
    if not executable.is_absolute() or not executable.is_file() or executable.is_symlink() or executable.name.lower() != 'beamer.exe':
        raise UpdateInstallError('The running Beamer executable is unavailable')
    if (executable.parent / 'Beamer.portable').exists():
        raise UpdateInstallError('Portable Beamer must be updated from its portable download')
    if _sha256(asset) != digest.lower():
        raise UpdateInstallError('The downloaded installer failed its SHA-256 check')
    if os.name != 'nt' and runner is None:
        raise UpdateInstallError('Windows updates require the Windows runtime')
    original_digest = _sha256(executable)
    root = update_root()
    stage = root / ('BeamerUpdate-' + uuid.uuid4().hex)
    # The default installation is %LOCALAPPDATA%\Beamer itself, so the update folder may sit inside
    # it; only the reverse, Beamer inside the folder the update replaces from, is refused.
    if executable.parent == Path(executable.anchor) or Path(os.path.abspath(executable.parent)).is_relative_to(root):
        raise UpdateInstallError('The installed application and the update folder must be separate')
    script = ("$ErrorActionPreference = 'Stop'\n" + _VERIFY +
        f"\n$stageName = {_quote(stage.name)}\n$stagePath = {_quote(stage)}\n" +
        f"$asset = {_quote(asset)}\n$running = {_quote(executable)}\n" +
        f"$expectedDigest = {_quote(digest)}\n$expectedVersion = {_quote(version)}\n" +
        f"$processId = {process_id}\n" + r'''
Assert-OrdinaryUser
Assert-PlainPath $asset
Assert-PlainPath $running
Assert-PlainPath $stagePath
$app = Get-Process -Id $processId -ErrorAction Stop
if ([System.IO.Path]::GetFullPath($app.Path) -ine [System.IO.Path]::GetFullPath($running) -or
    $app.SessionId -ne (Get-Process -Id $PID).SessionId) { throw 'The running Beamer process changed' }
Initialize-UpdateRoot (Split-Path -Parent $stagePath)
Assert-PlainPath $stagePath
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$acl = New-Object System.Security.AccessControl.DirectorySecurity
$acl.SetSecurityDescriptorSddlForm(('O:' + $sid + 'D:P(A;OICI;FA;;;' + $sid + ')(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'))
if (Test-Path -LiteralPath $stagePath) { throw 'The updater staging directory already exists' }
[System.IO.Directory]::CreateDirectory($stagePath, $acl) | Out-Null
try {
    [System.IO.File]::WriteAllText((Join-Path $stagePath '.beamer-update'), $stageName)
    $staged = Join-Path $stagePath ('Beamer-Setup-' + $expectedVersion + '.exe')
    [System.IO.File]::Copy($asset, $staged, $false)
    $verified = Open-VerifiedInstaller $staged $expectedDigest $expectedVersion
    $verified.Dispose()
    @{stage=$stagePath; process_start=$app.StartTime.ToFileTimeUtc().ToString();
        installed_version=(Get-ProductVersion $running)} | ConvertTo-Json -Compress
} catch {
    Assert-PlainPath $stagePath
    Remove-Item -LiteralPath $stagePath -Recurse -Force
    throw
}
''')
    command = [_powershell(), '-NoProfile', '-NonInteractive', '-Command', script]
    try:
        result = (runner or subprocess.run)(command, capture_output=True, text=True, check=False,
            timeout=45, env=_powershell_env(), creationflags=_NO_WINDOW)
        if result.returncode:
            raise UpdateInstallError((result.stderr or result.stdout or 'Could not verify the Windows installer').strip())
        receipt = json.loads(result.stdout.lstrip('\ufeff'))
        if (not isinstance(receipt, dict) or receipt.get('stage') != str(stage)
                or not isinstance(receipt.get('process_start'), str)
                or not receipt['process_start'].isdigit() or int(receipt['process_start']) <= 0
                or not isinstance(receipt.get('installed_version'), str)
                or not _owned_stage(stage)):
            raise UpdateInstallError('Windows returned an invalid updater staging receipt')
        if receipt['installed_version'] != running_version:
            raise UpdateInstallError('The running Beamer.exe does not report the version that offered this update')
        _sweep_stale_stages(root, stage)
        helper = stage / 'install.ps1'
        with helper.open('x', encoding='utf-8-sig') as stream:
            stream.write(_HELPER)
        return PreparedUpdate(stage, version, digest, executable, process_id,
                              receipt['process_start'], original_digest, receipt['installed_version'],
                              popen or subprocess.Popen)
    except Exception as exc:
        _remove_stage(stage)
        if isinstance(exc, UpdateInstallError):
            raise
        raise UpdateInstallError(str(exc)) from exc
