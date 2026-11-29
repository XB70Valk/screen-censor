<#
Installs screen-censor's network block (needs admin rights once - Windows will ask you).

What it does:
  1. Copies netblock.ps1 and the porn domain list into C:\Program Files\screen-censor\
     (only admins can change files there, so nothing else can alter what runs with admin rights).
  2. Creates the scheduled task "screen-censor network block", which runs that helper with admin
     rights. Your normal account may start it (that's how screen-censor switches the block on and
     off) but cannot change it.
  3. Turns off the browsers' built-in "secure DNS" (Chrome, Brave, Edge, Firefox) with policies, so
     they use the hosts file instead of going around it. Browsers then show "Managed by your
     organization". Any policy values you already had are saved and put back by uninstall.ps1.
  4. Makes sure the block starts switched off.

Run:   powershell -ExecutionPolicy Bypass -File "C:\Test Website\screen-censor\admin\install.ps1"
Undo:  the same with uninstall.ps1
#>
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$project = Split-Path -Parent $here

# --- ask for admin rights (the Windows prompt) if we don't have them
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Start-Process powershell.exe -Verb RunAs -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$($MyInvocation.MyCommand.Path)`"")
    exit
}

try {
    $dest = Join-Path $env:ProgramFiles 'screen-censor'
    $logs = Join-Path $project 'logs'
    New-Item -ItemType Directory -Force -Path $dest, $logs | Out-Null

    # 1. protected copies + where to find the request/status files
    Copy-Item -LiteralPath (Join-Path $here 'netblock.ps1') -Destination $dest -Force
    Copy-Item -LiteralPath (Join-Path $project 'blocklists\porn_domains.txt') -Destination $dest -Force
    $cfgFile = Join-Path $dest 'netblock.json'
    @{ request_file = (Join-Path $logs 'netblock_request.json'); status_file = (Join-Path $logs 'netblock_status.json') } |
        ConvertTo-Json | Set-Content -LiteralPath $cfgFile -Encoding UTF8
    $n = (Get-Content -LiteralPath (Join-Path $dest 'porn_domains.txt')).Count
    Write-Host "1. Helper and $n blocked domains copied to $dest"

    # 2. scheduled task: runs the helper with admin rights; your account may start it, not change it
    $svc = New-Object -ComObject Schedule.Service
    $svc.Connect()
    $def = $svc.NewTask(0)
    $def.RegistrationInfo.Description = 'screen-censor: switches the porn block in the hosts file on/off (gaming mode).'
    $def.Principal.UserId = "$env:USERDOMAIN\$env:USERNAME"
    $def.Principal.LogonType = 2        # S4U: runs hidden, no password stored
    $def.Principal.RunLevel = 1         # highest (admin)
    $def.Settings.Enabled = $true
    $def.Settings.AllowDemandStart = $true
    $def.Settings.Hidden = $true
    $def.Settings.MultipleInstances = 1 # queue: quick on/off changes are all applied, in order
    $def.Settings.DisallowStartIfOnBatteries = $false
    $def.Settings.StopIfGoingOnBatteries = $false
    $def.Settings.ExecutionTimeLimit = 'PT2M'
    $action = $def.Actions.Create(0)
    $action.Path = "$env:WINDIR\System32\WindowsPowerShell\v1.0\powershell.exe"
    $action.Arguments = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$dest\netblock.ps1`""
    # Admins and SYSTEM: full control; signed-in users: read + run only.
    $sddl = 'D:(A;;FA;;;BA)(A;;FA;;;SY)(A;;GRGX;;;AU)'
    $svc.GetFolder('\').RegisterTaskDefinition('screen-censor network block', $def, 6, $null, $null, 2, $sddl) | Out-Null
    Write-Host '2. Scheduled task "screen-censor network block" created'

    # 3. browsers: no built-in secure DNS (so they use the hosts file)
    $saved = @{}
    $policies = @(
        @{ Key = 'HKLM:\SOFTWARE\Policies\Google\Chrome'; Name = 'DnsOverHttpsMode'; Value = 'off'; Type = 'String' },
        @{ Key = 'HKLM:\SOFTWARE\Policies\BraveSoftware\Brave'; Name = 'DnsOverHttpsMode'; Value = 'off'; Type = 'String' },
        @{ Key = 'HKLM:\SOFTWARE\Policies\Microsoft\Edge'; Name = 'DnsOverHttpsMode'; Value = 'off'; Type = 'String' },
        @{ Key = 'HKLM:\SOFTWARE\Policies\Mozilla\Firefox\DNSOverHTTPS'; Name = 'Enabled'; Value = 0; Type = 'DWord' },
        @{ Key = 'HKLM:\SOFTWARE\Policies\Mozilla\Firefox\DNSOverHTTPS'; Name = 'Locked'; Value = 1; Type = 'DWord' }
    )
    foreach ($p in $policies) {
        # Create the key only if it's missing: New-Item -Force on an existing registry key
        # deletes and recreates it, which would wipe any other policies already in it.
        if (-not (Test-Path -LiteralPath $p.Key)) { New-Item -Path $p.Key -Force | Out-Null }
        $old = (Get-ItemProperty -Path $p.Key -Name $p.Name -ErrorAction SilentlyContinue).($p.Name)
        $saved["$($p.Key)|$($p.Name)"] = $old
        New-ItemProperty -Path $p.Key -Name $p.Name -Value $p.Value -PropertyType $p.Type -Force | Out-Null
    }
    $savedFile = Join-Path $dest 'previous_policies.json'
    if (-not (Test-Path $savedFile)) { $saved | ConvertTo-Json | Set-Content -LiteralPath $savedFile -Encoding UTF8 }
    Write-Host '3. Browser "secure DNS" turned off by policy (Chrome, Brave, Edge, Firefox)'

    # 4. check the helper works. On a first install the block starts off; on a re-install it
    #    keeps whatever screen-censor last asked for (so re-running mid-game doesn't unblock).
    $reqFile = Join-Path $logs 'netblock_request.json'
    if (-not (Test-Path -LiteralPath $reqFile)) { '{"block": false}' | Set-Content -LiteralPath $reqFile -Encoding UTF8 }
    & "$dest\netblock.ps1"
    $st = Get-Content -Raw -LiteralPath (Join-Path $logs 'netblock_status.json') | ConvertFrom-Json
    if ($st.error) { throw "helper test failed: $($st.error)" }
    Write-Host "4. Helper tested: block is $(if ($st.blocked) { "on ($($st.domains) domains)" } else { 'off' })"
    Write-Host "`nDone. Restart screen-censor (tray > Quit, then the desktop shortcut) and restart your browsers." -ForegroundColor Green
}
catch {
    Write-Host "`nInstall failed: $($_.Exception.Message)" -ForegroundColor Red
}
Read-Host "`nPress Enter to close"
