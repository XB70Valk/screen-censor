<#
Removes screen-censor's network block: takes the porn block out of the hosts file, deletes the
scheduled task and C:\Program Files\screen-censor\, and puts the browser policies back the way
they were before install.ps1. Needs admin rights (Windows will ask).

Run:   powershell -ExecutionPolicy Bypass -File "C:\Test Website\screen-censor\admin\uninstall.ps1"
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
    $dest = Join-Path $env:ProgramFiles 'screen-censor'
    $cfgFile = Join-Path $dest 'netblock.json'
    if (Test-Path $cfgFile) {
        $cfg = Get-Content -Raw -LiteralPath $cfgFile | ConvertFrom-Json
        '{"block": false}' | Set-Content -LiteralPath $cfg.request_file -Encoding UTF8
        & "$dest\netblock.ps1"
        Write-Host '1. Porn block removed from the hosts file'
    }

    $svc = New-Object -ComObject Schedule.Service
    $svc.Connect()
    try { $svc.GetFolder('\').DeleteTask('screen-censor network block', 0); Write-Host '2. Scheduled task deleted' }
    catch { Write-Host '2. (no scheduled task to delete)' }

    $savedFile = Join-Path $dest 'previous_policies.json'
    if (Test-Path $savedFile) {
        $saved = Get-Content -Raw -LiteralPath $savedFile | ConvertFrom-Json
        foreach ($prop in $saved.PSObject.Properties) {
            $key, $name = $prop.Name -split '\|', 2
            if ($null -eq $prop.Value) {
                Remove-ItemProperty -Path $key -Name $name -ErrorAction SilentlyContinue
            } else {
                Set-ItemProperty -Path $key -Name $name -Value $prop.Value
            }
            # Remove the policy key if it's now empty (it was only created for this).
            $item = Get-Item -LiteralPath $key -ErrorAction SilentlyContinue
            if ($item -and $item.Property.Count -eq 0 -and $item.SubKeyCount -eq 0) {
                Remove-Item -LiteralPath $key -ErrorAction SilentlyContinue
            }
        }
        Write-Host '3. Browser policies restored'
    }

    Remove-Item -LiteralPath $dest -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host "4. $dest removed"
    Write-Host "`nDone. Restart your browsers." -ForegroundColor Green
}
catch {
    Write-Host "`nUninstall failed: $($_.Exception.Message)" -ForegroundColor Red
}
Read-Host "`nPress Enter to close"
