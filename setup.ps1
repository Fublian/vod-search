# Installs VOD Search for this Windows user, or updates it. No administrator rights needed. Safe to run again.
#   powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = "$root\.venv\Scripts\python.exe"

function Write-Step($text) { Write-Host "`n$text" -ForegroundColor Cyan }

function Invoke-Checked($what, [scriptblock]$command) {
    & $command
    if ($LASTEXITCODE) { throw "$what failed. The reason is in the lines above." }
}

# A normal 64-bit Windows build of Python 3.12 or 3.13. The one from MSYS2, for example, cannot install the packages.
function Find-Python {
    $test = 'import sys, sysconfig; print(sys.executable if sysconfig.get_platform() == ''win-amd64'' and sys.version_info[:2] in ((3, 12), (3, 13)) else '''')'
    foreach ($try in @('py', '-3.13'), @('py', '-3.12'), @('python')) {
        if (-not (Get-Command $try[0] -ErrorAction SilentlyContinue)) { continue }
        $options = @($try | Select-Object -Skip 1)
        try { $found = & $try[0] @options -c $test 2>$null } catch { continue }
        if ($found) { return "$found" }
    }
}

Write-Step '1/5  Checking what is needed'
$missing = @()
$base = if (Test-Path $python) { $python } else { Find-Python }
if (-not $base) { $missing += 'Python 3.13    winget install Python.Python.3.13' }
if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { $missing += 'Node.js        winget install OpenJS.NodeJS.LTS' }
if (-not (Get-Command ffmpeg.exe -ErrorAction SilentlyContinue)) { $missing += 'ffmpeg         winget install Gyan.FFmpeg' }
if ($missing) {
    Write-Host "`nThis is missing:" -ForegroundColor Yellow
    $missing | ForEach-Object { Write-Host "  $_" }
    Write-Host "`nInstall it, open a new PowerShell window and run setup.ps1 again."
    exit 1
}
if (-not (Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue)) {
    Write-Warning 'No NVIDIA graphics card was found. Only YouTube videos with captions can be searched on this PC.'
}

# Files that are in use cannot be replaced. What was being transcribed goes on the next time.
$token = "$(if ($env:VOD_SEARCH_DATA) { $env:VOD_SEARCH_DATA } else { "$env:LOCALAPPDATA\vod-search" })\token.txt"
if (Test-Path $token) {
    try {
        $headers = @{ Authorization = "Bearer $((Get-Content $token -Raw).Trim())" }
        Invoke-RestMethod 'http://127.0.0.1:8765/v1/stop' -Method Post -Headers $headers -TimeoutSec 20 | Out-Null
        Start-Sleep 3
    } catch { }  # it was not running
}

Write-Step '2/5  Python packages (about 2 GB the first time)'
if (-not (Test-Path $python)) { Invoke-Checked 'Creating the Python environment' { & $base -m venv "$root\.venv" } }
Invoke-Checked 'Installing the Python packages' {
    & $python -m pip install --disable-pip-version-check --quiet --upgrade --upgrade-strategy only-if-needed -r "$root\companion\requirements.txt"
}

Write-Step '3/5  Building the extension'
Push-Location "$root\extension"
try {
    Invoke-Checked 'npm ci' { npm.cmd ci --no-audit --no-fund --loglevel=error }
    Invoke-Checked 'The build' { npm.cmd run --silent build }
} finally { Pop-Location }

Write-Step '4/5  Letting Chrome start the program'
& "$root\launcher\install.ps1"

Write-Step '5/5  Ready. In Chrome:'
Write-Host @"
  First time   Open chrome://extensions, switch on Developer mode (top right),
               press Load unpacked and choose this folder:
               $root\extension
  Update       Press the reload arrow of VOD Search in chrome://extensions,
               then close the panel and open it again.
"@
