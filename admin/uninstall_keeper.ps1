<#
Removes the screen-censor keeper (needs admin rights - Windows will ask you): the scheduled task
"screen-censor keeper" and its files in C:\Program Files\screen-censor (the network block's files
there are left alone).

Run:   powershell -ExecutionPolicy Bypass -File "C:\Test Website\screen-censor\admin\uninstall_keeper.ps1"
#>
$ErrorActionPreference = 'Stop'
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Start-Process powershell.exe -Verb RunAs -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$($MyInvocation.MyCommand.Path)`"")
    exit
}
try {
    $svc = New-Object -ComObject Schedule.Service
    $svc.Connect()
    try { $svc.GetFolder('\').DeleteTask('screen-censor keeper', 0); Write-Host 'Task removed' }
    catch { Write-Host 'Task was not installed' }
    $dest = Join-Path $env:ProgramFiles 'screen-censor'
    foreach ($f in 'keeper.py', 'keeper.json') {
        Remove-Item -LiteralPath (Join-Path $dest $f) -Force -ErrorAction SilentlyContinue
    }
    Write-Host 'Keeper files removed' -ForegroundColor Green
}
catch {
    Write-Host "`nUninstall failed: $($_.Exception.Message)" -ForegroundColor Red
}
Read-Host "`nPress Enter to close"
