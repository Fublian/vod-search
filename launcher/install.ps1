# Tells Chrome where the launcher is, for this Windows user only. setup.ps1 runs this.
# Run it again after moving the folder.
$ErrorActionPreference = 'Stop'
$name = 'com.vodsearch.launcher'
$venv = "$(Split-Path $PSScriptRoot -Parent)\.venv\pyvenv.cfg"
if (-not (Test-Path $venv)) { throw 'The Python environment is missing. Run setup.ps1 first.' }
$pythonHome = ((Get-Content $venv | Where-Object { $_ -match '^home\s*=' }) -split '=', 2)[1].Trim()

# The launcher uses the base Python: the venv's python.exe adds a job object of its own.
$bat = "@echo off`r`n`"$pythonHome\python.exe`" -I `"%~dp0launcher.py`"`r`n"
[IO.File]::WriteAllText("$PSScriptRoot\launcher.bat", $bat, [Text.Encoding]::Default)

$manifest = [ordered]@{
    name            = $name
    description     = 'Starts the VOD Search companion'
    path            = "$PSScriptRoot\launcher.bat"
    type            = 'stdio'
    allowed_origins = @('chrome-extension://gkkmkhblfgenmiginhkllfidiendpiih/')
} | ConvertTo-Json
[IO.File]::WriteAllText("$PSScriptRoot\host.json", $manifest)

$key = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$name"
New-Item -Path $key -Force | Out-Null
Set-ItemProperty -Path $key -Name '(default)' -Value "$PSScriptRoot\host.json"
Write-Host 'Done'
