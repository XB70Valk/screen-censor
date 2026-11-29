<#
Installs the screen-censor keeper (needs admin rights once - Windows will ask you).

What it does:
  1. Copies keeper.py into C:\Program Files\screen-censor\ (only admins can change files there).
  2. Creates the scheduled task "screen-censor keeper": at sign-in and every minute it starts
     screen-censor if it isn't running and wasn't quit on purpose (see keeper.py). It runs as your
     normal account (no admin rights while running), in your session so the censor can draw.
     Your account may read and run the task but can't change, disable or delete it.

Run:   powershell -ExecutionPolicy Bypass -File "C:\Test Website\screen-censor\admin\install_keeper.ps1"
Undo:  the same with uninstall_keeper.ps1
#>
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$project = Split-Path -Parent $here

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Start-Process powershell.exe -Verb RunAs -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$($MyInvocation.MyCommand.Path)`"")
    exit
}

try {
    $dest = Join-Path $env:ProgramFiles 'screen-censor'
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $pythonw = Join-Path $project '.venv\Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $pythonw)) { throw "Python not found at $pythonw" }

    # 1. protected copy + where screen-censor is
    Copy-Item -LiteralPath (Join-Path $here 'keeper.py') -Destination $dest -Force
    @{ project = $project; pythonw = $pythonw } | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $dest 'keeper.json') -Encoding UTF8
    Write-Host "1. Keeper copied to $dest"

    # 2. the task: at sign-in + every minute, as you, in your session; only admins may change it
    $svc = New-Object -ComObject Schedule.Service
    $svc.Connect()
    $def = $svc.NewTask(0)
    $def.RegistrationInfo.Description = 'screen-censor: starts it again if it was ended without Quit, or at sign-in.'
    $user = "$env:USERDOMAIN\$env:USERNAME"
    $def.Principal.UserId = $user
    $def.Principal.LogonType = 3        # interactive: runs in your session, only while you're signed in
    $def.Principal.RunLevel = 0         # normal rights (not admin)
    $def.Settings.Enabled = $true
    $def.Settings.AllowDemandStart = $true
    $def.Settings.Hidden = $true
    $def.Settings.MultipleInstances = 2 # a run still going: skip the next
    $def.Settings.DisallowStartIfOnBatteries = $false
    $def.Settings.StopIfGoingOnBatteries = $false
    $def.Settings.ExecutionTimeLimit = 'PT1M'
    $logon = $def.Triggers.Create(9)    # at sign-in
    $logon.UserId = $user
    $logon.Delay = 'PT20S'              # the Startup shortcut usually starts it first
    $every = $def.Triggers.Create(1)    # every minute, from now on
    $every.StartBoundary = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ss')
    $every.Repetition.Interval = 'PT1M'
    $action = $def.Actions.Create(0)
    $action.Path = $pythonw
    $action.Arguments = "`"$dest\keeper.py`""
    $action.WorkingDirectory = $dest
    # Admins and SYSTEM: full control; signed-in users: read + run only.
    $sddl = 'D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;GRGX;;;AU)'
    $svc.GetFolder('\').RegisterTaskDefinition('screen-censor keeper', $def, 6, $null, $null, 3, $sddl) | Out-Null
    Write-Host '2. Scheduled task "screen-censor keeper" created (at sign-in, and every minute)'

    # 3. check it can decide
    $out = & $pythonw.Replace('pythonw.exe', 'python.exe') "$dest\keeper.py" --dry-run 2>&1
    Write-Host "3. Keeper tested: right now it would: $out"
    Write-Host "`nDone." -ForegroundColor Green
}
catch {
    Write-Host "`nInstall failed: $($_.Exception.Message)" -ForegroundColor Red
}
Read-Host "`nPress Enter to close"
