param(
    [switch]$RunFixture,
    [string]$BuildDirectory,
    [string]$RuntimeDirectory,
    [string]$LogPath
)

$ErrorActionPreference = 'Stop'
$gst = Join-Path $env:LOCALAPPDATA 'Programs\gstreamer\1.0\msvc_x86_64'
$exe = Join-Path $BuildDirectory 'headless-viewer-smoke.exe'
$dll = Join-Path $BuildDirectory 'headless-viewer.dll'
if ($RuntimeDirectory) { $dll = Join-Path $RuntimeDirectory 'headless-viewer.dll' }
$ffmpeg = (Get-Command ffmpeg.exe -ErrorAction Stop).Source

if ($RunFixture) {
    if ($RuntimeDirectory) {
        $runtimeBin = Join-Path $RuntimeDirectory 'gst-bin'
        $runtimePlugins = Join-Path $RuntimeDirectory 'gst-plugins'
        $systemPath = @($env:PATH -split ';' | Where-Object {
            $_ -and $_ -notmatch '(?i)\\gstreamer\\1\.0\\msvc_x86_64\\bin$'
        })
        $env:PATH = (@($runtimeBin, $runtimePlugins) + $systemPath) -join ';'
        $env:GST_PLUGIN_PATH = $runtimePlugins
        $env:GST_PLUGIN_SYSTEM_PATH = $runtimePlugins
        $env:GST_PLUGIN_SCANNER = Join-Path $runtimeBin 'gst-plugin-scanner.exe'
        Remove-Item Env:GST_PLUGIN_PATH_1_0, Env:GST_PLUGIN_SYSTEM_PATH_1_0,
                    Env:GST_PLUGIN_SCANNER_1_0 -ErrorAction SilentlyContinue
        $env:GST_REGISTRY = Join-Path $env:TEMP "beamer-headless-viewer-staged-registry-$PID.bin"
        $env:GST_DEBUG = '2'
        $env:GST_DEBUG_FILE = "$LogPath.gstreamer.log"
        $gstBin = $runtimeBin
    } else {
        $env:PATH = (Join-Path $gst 'bin') + ';' + $env:PATH
        $gstBin = Join-Path $gst 'bin'
    }
    "fixture_start=$(Get-Date -Format o)" | Set-Content -Path $LogPath -Encoding utf8
    $stderr = "$LogPath.stderr"
    $argumentLine = '"{0}" "{1}" "{2}"' -f $dll, $gstBin, $ffmpeg
    $process = Start-Process -FilePath $exe -ArgumentList $argumentLine -WorkingDirectory $BuildDirectory `
        -PassThru -NoNewWindow -RedirectStandardOutput $LogPath -RedirectStandardError $stderr
    if (-not $process.WaitForExit(40000)) {
        "fixture_timeout pid=$($process.Id)" | Add-Content -Path $LogPath
        & taskkill.exe /PID $process.Id /T /F 2>$null | Out-Null
        if (-not $process.WaitForExit(2000)) { throw 'The timed-out fixture process tree did not exit after termination.' }
        if (Test-Path $stderr) { Get-Content $stderr | Add-Content -Path $LogPath }
        if ($env:GST_DEBUG_FILE -and (Test-Path $env:GST_DEBUG_FILE)) {
            Get-Content $env:GST_DEBUG_FILE -Tail 80 | Add-Content -Path $LogPath
        }
        exit 124
    }
    if (Test-Path $stderr) { Get-Content $stderr | Add-Content -Path $LogPath }
    if ($env:GST_DEBUG_FILE -and (Test-Path $env:GST_DEBUG_FILE)) {
        Get-Content $env:GST_DEBUG_FILE -Tail 80 | Add-Content -Path $LogPath
    }
    exit $process.ExitCode
}

$taskName = 'Beamer-Headless-Viewer-Synthetic-Qualification'
$log = Join-Path $env:TEMP 'beamer-headless-viewer-synthetic.log'
Remove-Item $log -Force -ErrorAction SilentlyContinue
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$pwsh = (Get-Command pwsh.exe).Source
$arguments = '-NoProfile -WindowStyle Hidden -File "' + $PSCommandPath +
    '" -RunFixture -BuildDirectory "' + $BuildDirectory + '" -RuntimeDirectory "' +
    $RuntimeDirectory + '" -LogPath "' + $log + '"'
$action = New-ScheduledTaskAction -Execute $pwsh -Argument $arguments
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable
Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal `
    -Settings $settings -Force | Out-Null
try {
    $before = (Get-ScheduledTaskInfo -TaskName $taskName).LastRunTime
    Start-ScheduledTask -TaskName $taskName
    $deadline = (Get-Date).AddSeconds(45)
    $started = $false
    do {
        Start-Sleep -Milliseconds 250
        $task = Get-ScheduledTask -TaskName $taskName
        $info = Get-ScheduledTaskInfo -TaskName $taskName
        $started = $started -or $task.State -eq 'Running' -or $info.LastRunTime -gt $before
    } while ((-not $started -or $task.State -eq 'Running') -and (Get-Date) -lt $deadline)
    if (-not $started) { throw 'The attended native fixture did not start within 45 seconds.' }
    if ($task.State -eq 'Running') { throw 'The attended native fixture exceeded 45 seconds.' }
    $result = (Get-ScheduledTaskInfo -TaskName $taskName).LastTaskResult
    if (Test-Path $log) { Get-Content $log }
    if ($result -ne 0) { throw "The synthetic viewer fixture exited with $result." }
} finally {
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($task -and $task.State -eq 'Running') {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        $stopDeadline = (Get-Date).AddSeconds(5)
        do {
            Start-Sleep -Milliseconds 200
            $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        } while ($task -and $task.State -eq 'Running' -and (Get-Date) -lt $stopDeadline)
    }
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
}
