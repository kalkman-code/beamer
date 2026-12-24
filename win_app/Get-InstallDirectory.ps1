param([string]$OutputFile)

$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -ne 'Core') {
    $env:PSModulePath = "$PSHOME\Modules"
    $env:PATH = [Environment]::SystemDirectory + ';' + [Environment]::GetFolderPath('Windows')
}

function Get-BeamerRegisteredDirectory($Hive, $View) {
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey($Hive, $View)
    try {
        $key = $base.OpenSubKey('Software\Microsoft\Windows\CurrentVersion\Uninstall\{9A4E2B1F-4309-4E65-B86D-C7B9F4F64D01}_is1')
        if ($null -eq $key) { return }
        try {
            $directory = $key.GetValue('Inno Setup: App Path')
            if (-not $directory) { $directory = $key.GetValue('InstallLocation') }
            return $directory
        } finally { $key.Dispose() }
    } finally { $base.Dispose() }
}

function ConvertTo-BeamerDirectory([string]$Directory) {
    $windows = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
    if (-not [IO.Path]::IsPathRooted($Directory) -or
        ($windows -and $Directory -notmatch '^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+(?:[\\/]|$))')) {
        throw 'Registered Beamer directory is not absolute.'
    }
    $full = [IO.Path]::GetFullPath($Directory)
    $root = [IO.Path]::GetPathRoot($full)
    if ($full.Length -eq $root.Length) { return $root }
    return $full.TrimEnd('\', '/')
}

function Test-BeamerInsideDirectory([string]$Directory, [string]$Parent) {
    if (-not $Parent) { return $false }
    $parentFull = [IO.Path]::GetFullPath($Parent).TrimEnd('\', '/')
    return $Directory.StartsWith($parentFull + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or
        $Directory.StartsWith($parentFull + '/', [StringComparison]::OrdinalIgnoreCase)
}

function Get-BeamerShellExtensionDirectory {
    $base = [Microsoft.Win32.RegistryKey]::OpenBaseKey('CurrentUser', 'Registry64')
    try {
        $key = $base.OpenSubKey('Software\Classes\CLSID\{6AA7C967-4055-4387-B65E-21E0543C174E}\InprocServer32')
        if ($null -eq $key) { return }
        try { $library = [string]$key.GetValue('') } finally { $key.Dispose() }
    } finally { $base.Dispose() }
    if (-not $library -or -not [IO.Path]::IsPathRooted($library)) { return }
    return [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($library))
}

function Get-BeamerFileOwner([string]$Path) {
    return (Get-Acl -LiteralPath $Path).GetOwner([Security.Principal.SecurityIdentifier]).Value
}

function Get-BeamerCurrentSid {
    return [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
}

function Test-BeamerOwnDirectory([string]$Directory) {
    $exe = Join-Path $Directory 'Beamer.exe'
    if (-not [IO.File]::Exists($exe)) { return $false }
    $extension = Get-BeamerShellExtensionDirectory
    if ($extension -and [string]::Equals($extension.TrimEnd('\', '/'), $Directory.TrimEnd('\', '/'), [StringComparison]::OrdinalIgnoreCase)) { return $true }
    try { return (Get-BeamerFileOwner $exe) -eq (Get-BeamerCurrentSid) } catch { return $false }
}

function Test-BeamerPlainDirectory([string]$Directory) {
    $part = $Directory
    while ($part) {
        if ((Test-Path -LiteralPath $part) -and
            ((Get-Item -Force -LiteralPath $part).Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
        $part = [IO.Path]::GetDirectoryName($part)
    }
    return $true
}

function Test-BeamerDirectoryWritable([string]$Directory) {
    $probe = Join-Path $Directory ('beamer-' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        ([IO.FileStream]::new($probe, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None, 1, [IO.FileOptions]::DeleteOnClose)).Dispose()
        return $true
    } catch { return $false }
}

function Get-BeamerInstallDirectory {
    $user = @(foreach ($view in @('Registry32', 'Registry64')) {
        $directory = Get-BeamerRegisteredDirectory 'CurrentUser' $view
        if ($directory) { ConvertTo-BeamerDirectory $directory }
    })
    $unclaimed = @()
    $machine = @(foreach ($view in @('Registry32', 'Registry64')) {
        $directory = Get-BeamerRegisteredDirectory 'LocalMachine' $view
        if ($directory) {
            $directory = ConvertTo-BeamerDirectory $directory
            if (($user -contains $directory) -or (Test-BeamerInsideDirectory $directory $env:LOCALAPPDATA)) { $directory } else { $unclaimed += $directory }
        }
    })
    $directories = @(@($user) + @($machine) | Sort-Object -Unique)
    if ($directories.Count -eq 0) {
        $directories = @($unclaimed | Sort-Object -Unique | Where-Object { Test-BeamerOwnDirectory $_ })
        if ($directories.Count -eq 1 -and
            -not ((Test-BeamerPlainDirectory $directories[0]) -and (Test-BeamerDirectoryWritable $directories[0]))) {
            throw [InvalidOperationException]::new("Your earlier Beamer is in $($directories[0]), which Setup can no longer update. Uninstall Beamer from Settings > Apps, then run Setup again. No files were changed.")
        }
    }
    if ($directories.Count -gt 1) {
        throw 'Multiple Beamer installation directories are registered. No files were changed.'
    }
    if ($directories.Count -eq 1) { return $directories[0] }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required to locate Beamer.' }
    return Join-Path $env:LOCALAPPDATA 'Beamer'
}

if ($OutputFile) {
    try {
        $directory = Get-BeamerInstallDirectory
        if (-not (Test-BeamerPlainDirectory $directory)) {
            throw [InvalidOperationException]::new('Installer maintenance refuses redirected paths. No files were changed.')
        }
        [IO.File]::WriteAllText($OutputFile, $directory, [Text.Encoding]::UTF8)
    } catch [InvalidOperationException] {
        [IO.File]::WriteAllText($OutputFile, $_.Exception.Message, [Text.Encoding]::UTF8)
        exit 3
    }
}
