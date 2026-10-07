# k2eta background tasks: the slice watcher and the print logger, started at logon without a window.
#   .\background.ps1 status     what is running, and whether the logon shortcuts exist
#   .\background.ps1 stop       stop both now (they come back at the next logon)
#   .\background.ps1 start      start both now
#   .\background.ps1 disable    stop, and remove the logon shortcuts
#   .\background.ps1 enable     recreate the logon shortcuts and start
# Output of the tasks: k2eta.log (watcher) and logger.log (logger) in this folder.
param([ValidateSet("status", "start", "stop", "enable", "disable")][string]$action = "status")

$pw = Join-Path (Split-Path (Get-Command py).Source) "..\Python\pythoncore-3.12-64\pythonw.exe" | Resolve-Path -ErrorAction SilentlyContinue
if (-not $pw) { $pw = "$env:LOCALAPPDATA\Python\pythoncore-3.12-64\pythonw.exe" }
$d = $PSScriptRoot
$startup = [Environment]::GetFolderPath("Startup")
$tasks = @{ "k2eta watch" = "`"$d\k2eta.py`" watch"; "k2eta logger" = "`"$d\logger.py`" http://192.168.1.50:7125" }

function Running { Get-CimInstance Win32_Process | Where-Object { $_.Name -eq "pythonw.exe" -and ($_.CommandLine -like "*$d\k2eta.py*watch*" -or $_.CommandLine -like "*$d\logger.py*") } }

switch ($action) {
    "status" {
        $r = @(Running)
        if ($r) { $r | ForEach-Object { "running  pid $($_.ProcessId)  $($_.CommandLine)" } } else { "nothing running" }
        foreach ($n in $tasks.Keys) { "{0,-9} {1}" -f $(if (Test-Path "$startup\$n.lnk") { "at logon" } else { "no logon" }), $n }
    }
    "stop" { Running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; "stopped pid $($_.ProcessId)" } }
    "start" {
        Running | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
        foreach ($n in $tasks.Keys) { Start-Process -FilePath $pw -ArgumentList $tasks[$n] -WorkingDirectory $d -WindowStyle Hidden; "started $n" }
    }
    "disable" {
        & $PSCommandPath stop
        foreach ($n in $tasks.Keys) { Remove-Item "$startup\$n.lnk" -ErrorAction SilentlyContinue; "removed logon shortcut $n" }
    }
    "enable" {
        $sh = New-Object -ComObject WScript.Shell
        foreach ($n in $tasks.Keys) {
            $lnk = $sh.CreateShortcut("$startup\$n.lnk")
            $lnk.TargetPath = "$pw"; $lnk.Arguments = $tasks[$n]; $lnk.WorkingDirectory = $d; $lnk.WindowStyle = 7; $lnk.Save()
            "logon shortcut $n"
        }
        & $PSCommandPath start
    }
}
