<#
screen-censor installer. Double-click install.bat (it runs this). Safe to run again: anything already
done is skipped, so it also repairs or finishes an install.

  1. Python 3.11 (offers to install it with winget if it's missing)
  2. a private Python environment (.venv) with the packages from requirements.txt
  3. the detection models (tools\get_models.py, ~260 MB)
  4. faster half-precision copies of them for the graphics card (tools\make_fp16.py)
  5. your settings file (config.toml, from config.example.toml)
  6. a desktop shortcut, and starting with Windows
  7. optional, needs admin: the keeper and the network block (each asks Windows for permission)
  then starts screen-censor (a red dot in the system tray).

Options (for scripts / testing): -Yes (no questions, defaults), -NoShortcuts, -NoStart, -NoAdmin,
-SkipFp16
#>
param([switch]$Yes, [switch]$NoShortcuts, [switch]$NoStart, [switch]$NoAdmin, [switch]$SkipFp16)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $root

function Ask([string]$question, [bool]$default) {
    if ($Yes) { return $default }
    $hint = if ($default) { 'Y/n' } else { 'y/N' }
    $a = Read-Host "$question [$hint]"
    if (-not $a) { return $default }
    return $a -match '^[yY]'
}
function Step([int]$n, [string]$text) { Write-Host "`n[$n/7] $text" -ForegroundColor Cyan }
function Run([string]$exe, [string[]]$arguments) {
    & $exe @arguments
    if ($LASTEXITCODE -ne 0) { throw "'$exe $($arguments -join ' ')' failed (exit code $LASTEXITCODE)" }
}
function Find-Python311 {
    try {
        $p = & py -3.11 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $p) { return $p.Trim() }
    } catch {}
    $default = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'
    if (Test-Path -LiteralPath $default) { return $default }
    return $null
}

try {
    Write-Host "screen-censor installer  ($root)" -ForegroundColor Green

    Step 1 'Python 3.11'
    $py = Find-Python311
    if (-not $py) {
        Write-Host 'Python 3.11 is not installed.'
        if (-not (Ask 'Install Python 3.11 now (winget, from python.org)?' $true)) {
            throw 'Python 3.11 is needed: https://www.python.org/downloads/release/python-3119/'
        }
        Run 'winget' @('install', '--id', 'Python.Python.3.11', '-e', '--source', 'winget',
                       '--accept-package-agreements', '--accept-source-agreements')
        $py = Find-Python311
        if (-not $py) { throw 'Python 3.11 was installed, but not found. Close this window and run install.bat again.' }
    }
    Write-Host "  using $py"

    Step 2 'Python environment and packages'
    $vpy = Join-Path $root '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $vpy)) { Run $py @('-m', 'venv', '.venv') }
    Run $vpy @('-m', 'pip', 'install', '--disable-pip-version-check', '-q', '--upgrade', 'pip')
    # --no-deps: NudeNet and RapidOCR would pull in the CPU-only onnxruntime, which clashes with the
    # graphics-card build pinned in requirements.txt
    Run $vpy @('-m', 'pip', 'install', '--disable-pip-version-check', '-q', '--no-deps', '-r', 'requirements.txt')
    Write-Host '  packages installed'

    Step 3 'Detection models (~260 MB the first time)'
    Run $vpy @('tools\get_models.py')

    Step 4 'Faster models for the graphics card'
    if ($SkipFp16) {
        Write-Host '  skipped'
    } else {
        Run $vpy @('-m', 'pip', 'install', '--disable-pip-version-check', '-q', 'onnx', 'onnxconverter-common')
        $need = Get-ChildItem -LiteralPath (Join-Path $root 'models\hotscreen') -Filter '*-fp32.onnx' |
            Where-Object { -not (Test-Path -LiteralPath ($_.FullName -replace '-fp32\.onnx$', '-fp16.onnx')) }
        if ($need) { Run $vpy @('tools\make_fp16.py') } else { Write-Host '  already made' }
    }

    Step 5 'Settings'
    if (Test-Path -LiteralPath 'config.toml') {
        Write-Host '  config.toml already there - kept as it is'
    } else {
        Copy-Item -LiteralPath 'config.example.toml' -Destination 'config.toml'
        Write-Host '  config.toml created (open it from the tray menu: Open settings)'
    }

    Step 6 'Desktop shortcut and starting with Windows'
    if ($NoShortcuts) {
        Write-Host '  skipped'
    } else {
        Run $vpy @('-m', 'censor.background', '--desktop-shortcut')
        if (Ask 'Start screen-censor with Windows?' $true) {
            Run $vpy @('-c', 'from censor import background; background.set_startup(True); print("  starts with Windows")')
        }
    }

    Step 7 'Optional extras (need admin rights - Windows will ask)'
    if ($NoAdmin) {
        Write-Host '  skipped'
    } else {
        if (Ask 'Install the keeper (starts screen-censor again if it is ended, and at sign-in)?' $false) {
            Start-Process powershell.exe -Wait -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                "`"$(Join-Path $root 'admin\install_keeper.ps1')`"")
        }
        if (Ask 'Install the network block (blocks porn sites PC-wide while gaming mode is on)?' $false) {
            Start-Process powershell.exe -Wait -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                "`"$(Join-Path $root 'admin\install.ps1')`"")
        }
    }

    if (-not $NoStart) {
        Start-Process -FilePath (Join-Path $root '.venv\Scripts\pythonw.exe') -ArgumentList '-m', 'censor' -WorkingDirectory $root
        Write-Host "`nDone. screen-censor is running: look for the red dot in the system tray (bottom right)." -ForegroundColor Green
    } else {
        Write-Host "`nDone." -ForegroundColor Green
    }
}
catch {
    Write-Host "`nInstall stopped: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host 'Fix that and run install.bat again - it picks up where it stopped.'
    if (-not $Yes) { Read-Host "`nPress Enter to close" }
    exit 1
}
if (-not $Yes) { Read-Host "`nPress Enter to close" }
