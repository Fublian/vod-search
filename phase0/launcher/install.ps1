# Registers the Phase 0 launcher with Chrome for this Windows user. No admin rights needed.
$ErrorActionPreference = 'Stop'
$name = 'com.vodsearch.phase0'
$venv = Join-Path $PSScriptRoot '..\..\.venv\pyvenv.cfg'
$pythonHome = ((Get-Content $venv | Where-Object { $_ -match '^home\s*=' }) -split '=', 2)[1].Trim()

# The launcher uses the base Python: the venv's python.exe adds a job object of its own.
$bat = "@echo off`r`n`"$pythonHome\python.exe`" -I `"%~dp0launcher.py`"`r`n"
[IO.File]::WriteAllText("$PSScriptRoot\launcher.bat", $bat, [Text.Encoding]::Default)

$manifest = [ordered]@{
    name            = $name
    description     = 'VOD Search Phase 0 launcher'
    path            = "$PSScriptRoot\launcher.bat"
    type            = 'stdio'
    allowed_origins = @('chrome-extension://lgpiifpllnabmjkdhdnneloofpkiccbd/')
} | ConvertTo-Json
[IO.File]::WriteAllText("$PSScriptRoot\host.json", $manifest)

$key = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\$name"
New-Item -Path $key -Force | Out-Null
Set-ItemProperty -Path $key -Name '(default)' -Value "$PSScriptRoot\host.json"
Write-Host "Registered $name"
