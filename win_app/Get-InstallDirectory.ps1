param([string]$OutputFile)

$ErrorActionPreference = 'Stop'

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

function Get-BeamerInstallDirectory {
    $directories = @(
        foreach ($hive in @('CurrentUser', 'LocalMachine')) {
            foreach ($view in @('Registry32', 'Registry64')) {
                $directory = Get-BeamerRegisteredDirectory $hive $view
                if ($directory) {
                    $windows = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
                    if (-not [IO.Path]::IsPathRooted($directory) -or
                        ($windows -and $directory -notmatch '^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+(?:[\\/]|$))')) {
                        throw 'Registered Beamer directory is not absolute.'
                    }
                    $full = [IO.Path]::GetFullPath($directory)
                    $root = [IO.Path]::GetPathRoot($full)
                    if ($full.Length -eq $root.Length) { $root } else { $full.TrimEnd('\', '/') }
                }
            }
        }
    ) | Sort-Object -Unique
    if (@($directories).Count -gt 1) {
        throw 'Multiple Beamer installation directories are registered. No files were changed.'
    }
    if (@($directories).Count -eq 1) { return $directories }
    if (-not $env:LOCALAPPDATA) { throw 'LOCALAPPDATA is required to locate Beamer.' }
    return Join-Path $env:LOCALAPPDATA 'Beamer'
}

if ($OutputFile) {
    [IO.File]::WriteAllText($OutputFile, (Get-BeamerInstallDirectory), [Text.Encoding]::UTF8)
}
