# Carlink PC copy: the daily Windows scheduled task (infra/pc-backup/README.md).
# Run once in PowerShell as yourself (no admin needed):
#   powershell -ExecutionPolicy Bypass -File install_task.ps1            # daily at 13:00
#   powershell -ExecutionPolicy Bypass -File install_task.ps1 -At 20:30
#   powershell -ExecutionPolicy Bypass -File install_task.ps1 -Remove    # turn it off
# The task runs only while you are signed in to Windows (so no password is
# stored), and a run missed because the PC was off starts when it is next on.
param([string]$At = "13:00", [switch]$Remove)
$ErrorActionPreference = "Stop"
$Name = "Carlink PC backup"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $Name -Confirm:$false
    Write-Output "Removed the task '$Name'. The copies in $env:USERPROFILE\carlink-backups stay."
    exit 0
}

$Bin = Join-Path $env:USERPROFILE "carlink-backups\bin"
$Bash = "C:\Program Files\Git\bin\bash.exe"
if (-not (Test-Path $Bash)) { throw "Git Bash is not at $Bash" }
foreach ($f in "pull_backup.sh", "server_part.sh") {
    if (-not (Test-Path (Join-Path $Bin $f))) { throw "Copy $f into $Bin first (README step 1)." }
}

# wscript starts bash with no window flashing up, and hands its exit code to
# Task Scheduler ("Last Run Result": 0x0 good, 0x1 failed). The folder is
# named explicitly, so a different HOME in Git Bash can't send it elsewhere.
$Root = Join-Path $env:USERPROFILE "carlink-backups"
function ConvertTo-MsysPath([string]$p) { "/" + $p.Substring(0, 1).ToLower() + ($p.Substring(2) -replace "\\", "/") }
$RootMsys = ConvertTo-MsysPath $Root
$Run = "CARLINK_PC_BACKUP_DIR='$RootMsys' bash '$RootMsys/bin/pull_backup.sh'"
$Vbs = Join-Path $Bin "run-hidden.vbs"
$Line = 'WScript.Quit CreateObject("WScript.Shell").Run("""' + $Bash + '"" -lc ""' + $Run + '""", 0, True)'
Set-Content -Path $Vbs -Value $Line -Encoding ASCII

$Me = "$env:USERDOMAIN\$env:USERNAME"
$Action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument ('"' + $Vbs + '"')
$Trigger = New-ScheduledTaskTrigger -Daily -At $At
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$Principal = New-ScheduledTaskPrincipal -UserId $Me -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $Name -Action $Action -Trigger $Trigger -Settings $Settings `
    -Principal $Principal -Force `
    -Description "Copies Carlink's newest nightly backup and the case photos/PDFs to $env:USERPROFILE\carlink-backups (infra/pc-backup)." |
    Out-Null
Write-Output "Task '$Name' set: daily at $At (or when the PC is next on). Check: bash ~/carlink-backups/bin/pull_backup.sh --status"
