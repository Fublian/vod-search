# Lets the VOD Search extension start the companion, for this Windows user. No admin rights needed.
# Safe to run again, for example after moving the folder.
$ErrorActionPreference = 'Stop'
$name = 'com.vodsearch.launcher'
$root = Split-Path $PSScriptRoot -Parent
$venv = "$root\.venv\pyvenv.cfg"
if (-not (Test-Path $venv)) { throw "The Python environment is missing: $venv" }
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) { throw 'ffmpeg was not found. Install it with: winget install Gyan.FFmpeg' }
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
Write-Host "Done. Now load this folder in chrome://extensions: $root\extension"
