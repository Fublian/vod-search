# Removes what install.ps1 registered.
$key = 'HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.vodsearch.phase0'
if (Test-Path $key) { Remove-Item $key }
Remove-Item "$PSScriptRoot\host.json", "$PSScriptRoot\launcher.bat" -ErrorAction SilentlyContinue
Write-Host 'Removed'
