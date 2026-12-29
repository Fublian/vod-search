# Undoes install.ps1. Transcripts and settings in %LOCALAPPDATA%\vod-search are kept.
$key = 'HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.vodsearch.launcher'
if (Test-Path $key) { Remove-Item $key }
Remove-Item "$PSScriptRoot\host.json", "$PSScriptRoot\launcher.bat" -ErrorAction SilentlyContinue
Write-Host 'Removed'
