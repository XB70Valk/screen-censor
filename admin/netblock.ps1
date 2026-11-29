<#
screen-censor network block helper. Installed by install.ps1 into C:\Program Files\screen-censor\
(admin-only folder) and run with admin rights by the scheduled task "screen-censor network block".

It does exactly one thing: make the porn-block section of the Windows hosts file match the request.
  * The request comes from screen-censor (normal user) as JSON {"block": true|false}. Nothing else in
    the request is used, so no program can make this helper write anything else.
  * Blocked domains come only from porn_domains.txt next to this script (protected copy), and each
    must be a well-formed domain; it is written as "0.0.0.0 <domain>" (block only, never redirect).
  * Only the lines between the two markers below are ever changed; the rest of the hosts file is
    kept exactly as it was.
After a change it clears Windows' DNS cache and writes a status file.

Parameters exist only for testing on copies; the scheduled task passes none.
#>
param(
    [string]$HostsPath = "$env:WINDIR\System32\drivers\etc\hosts",
    [string]$ConfigPath = (Join-Path $PSScriptRoot 'netblock.json'),
    [string]$DomainsPath = (Join-Path $PSScriptRoot 'porn_domains.txt'),
    [switch]$NoFlush
)
$ErrorActionPreference = 'Stop'
$Begin = '# >>> screen-censor porn block (managed automatically - do not edit) >>>'
$End   = '# <<< screen-censor porn block <<<'

$cfg = Get-Content -Raw -LiteralPath $ConfigPath | ConvertFrom-Json
$status = [ordered]@{ blocked = $null; domains = 0; at = (Get-Date).ToString('s'); error = $null }

try {
    # --- the request: only a true/false is accepted
    $want = $false
    if (Test-Path -LiteralPath $cfg.request_file) {
        $req = Get-Content -Raw -LiteralPath $cfg.request_file | ConvertFrom-Json
        if ($req.block -isnot [bool]) { throw 'request must be {"block": true} or {"block": false}' }
        $want = $req.block
    }

    # --- the hosts file, byte for byte (Latin-1 maps every byte to one character and back)
    $enc = [Text.Encoding]::GetEncoding(28591)
    $text = if (Test-Path -LiteralPath $HostsPath) { $enc.GetString([IO.File]::ReadAllBytes($HostsPath)) } else { '' }

    # Remove our section exactly as it was inserted: CRLF + Begin ... End + CRLF.
    $section = '\r\n' + [regex]::Escape($Begin) + '.*?' + [regex]::Escape($End) + '\r\n'
    $clean = [regex]::Replace($text, $section, '', 'Singleline')

    # --- our section, if blocking (appended after everything else)
    $count = 0
    $new = $clean
    if ($want) {
        $domainRx = [regex]'^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$'
        $sb = [Text.StringBuilder]::new()
        [void]$sb.Append("`r`n$Begin`r`n")
        foreach ($d in [IO.File]::ReadAllLines($DomainsPath)) {
            $d = $d.Trim().ToLowerInvariant()
            if ($domainRx.IsMatch($d)) { [void]$sb.Append("0.0.0.0 $d`r`n"); $count++ }
        }
        [void]$sb.Append("$End`r`n")
        $new = $clean + $sb.ToString()
    }

    # --- write only if something changes, then refresh DNS
    if ($new -ne $text) {
        $tmp = "$HostsPath.screen-censor.tmp"
        [IO.File]::WriteAllBytes($tmp, $enc.GetBytes($new))
        Copy-Item -LiteralPath $tmp -Destination $HostsPath -Force
        Remove-Item -LiteralPath $tmp -Force
        if (-not $NoFlush) { Clear-DnsClientCache }
    }
    $status.blocked = [bool]$want
    $status.domains = $count
}
catch {
    $status.error = $_.Exception.Message
}
$status | ConvertTo-Json | Set-Content -LiteralPath $cfg.status_file -Encoding UTF8
