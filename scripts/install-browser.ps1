param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-p]{32}$')]
    [string]$ExtensionId,
    [ValidateSet('Chrome', 'Edge')]
    [string]$Browser = 'Chrome'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (!(Test-Path -LiteralPath $python)) {
    & py -3.12 -m venv (Join-Path $root '.venv')
    if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12 for Windows, including the Python Launcher.' }
}
& $python -m pip install -r (Join-Path $root 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }

$hostName = 'com.automation_cheers.bot'
$hostDir = Join-Path $root '.browser-host'
New-Item -ItemType Directory -Force -Path $hostDir | Out-Null
$launcher = Join-Path $hostDir 'launch.cmd'
$dataDir = Join-Path $env:LOCALAPPDATA 'AutomationCheersBot\data'
@'
@echo off
setlocal
cd /d "%~dp0.."
if errorlevel 1 exit /b 1
"%~dp0..\.venv\Scripts\python.exe" -m cheers_bot.native --data-dir "%LOCALAPPDATA%\AutomationCheersBot\data"
'@ | Set-Content -LiteralPath $launcher -Encoding Ascii

$manifestPath = Join-Path $hostDir "$Browser.json"
$manifest = @{
    name = $hostName
    description = 'Hearthstone Twitch predictions'
    path = $launcher
    type = 'stdio'
    allowed_origins = @("chrome-extension://$ExtensionId/")
}
$json = ConvertTo-Json -InputObject $manifest
[IO.File]::WriteAllText($manifestPath, $json, [Text.UTF8Encoding]::new($false))

$vendor = if ($Browser -eq 'Edge') { 'Microsoft\Edge' } else { 'Google\Chrome' }
$key = "HKCU:\Software\$vendor\NativeMessagingHosts\$hostName"
New-Item -Path $key -Force | Out-Null
Set-Item -Path $key -Value $manifestPath
Write-Host "Registered $hostName for $Browser. Local data: $dataDir"
