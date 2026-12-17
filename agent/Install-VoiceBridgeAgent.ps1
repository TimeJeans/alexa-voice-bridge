#Requires -Version 5.1
<#
.SYNOPSIS
    Installs, updates or removes the Voice Bridge PC agent for the current Windows user. No admin needed.
.EXAMPLE
    .\Install-VoiceBridgeAgent.ps1 -Url https://myserver.example.ts.net:8449 -Name pc -TokenFrom ubuntu@myserver
.EXAMPLE
    .\Install-VoiceBridgeAgent.ps1 -Update
    Puts this folder's agent over the installed one, keeping its address, name and token.
.EXAMPLE
    .\Install-VoiceBridgeAgent.ps1 -Uninstall
#>
[CmdletBinding(DefaultParameterSetName = 'Install')]
param(
    [Parameter(Mandatory, ParameterSetName = 'Install')][string]$Url,
    [Parameter(Mandatory, ParameterSetName = 'Install')][ValidateSet('laptop', 'pc')][string]$Name,
    # Fetch the token over SSH instead of asking for it
    [Parameter(ParameterSetName = 'Install')][string]$TokenFrom,
    [Parameter(Mandatory, ParameterSetName = 'Update')][switch]$Update,
    [Parameter(Mandatory, ParameterSetName = 'Uninstall')][switch]$Uninstall
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Dir = Join-Path $env:LOCALAPPDATA 'VoiceBridge'
$Script = Join-Path $Dir 'VoiceBridgeAgent.ps1'
$ConfigPath = Join-Path $Dir 'config.json'
$Source = Join-Path $PSScriptRoot 'VoiceBridgeAgent.ps1'
$RunKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$RunName = 'VoiceBridgeAgent'

function Stop-Agent {
    Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
        Where-Object {      # not this installer, whose own file name also ends in VoiceBridgeAgent.ps1
            $_.ProcessId -ne $PID -and $_.CommandLine -and
            $_.CommandLine -like '*VoiceBridgeAgent.ps1*' -and $_.CommandLine -notlike '*Install-VoiceBridgeAgent*'
        } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

# The version of this PC's agent that the hub can see: 0 = not online, 1 = the first agent
function Get-OnlineVersion {
    $health = Invoke-RestMethod -Uri "$Url/healthz" -TimeoutSec 5 -UseBasicParsing
    if (@($health.devices_online) -notcontains $Name) { return 0 }
    if ($health.PSObject.Properties['agent_versions']) {
        $entry = $health.agent_versions.PSObject.Properties[$Name]
        if ($entry) { return [int]$entry.Value }
    }
    return 1
}

if ($Uninstall) {
    Stop-Agent
    Remove-ItemProperty -Path $RunKey -Name $RunName -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $Dir) { Remove-Item -LiteralPath $Dir -Recurse -Force }
    Write-Host 'Voice Bridge agent removed.'
    return
}

$wanted = 0
if ((Get-Content -LiteralPath $Source -Raw) -match '(?m)^\$AgentVersion = (\d+)') { $wanted = [int]$Matches[1] }
if ($wanted -lt 1) { throw "No agent version found in $Source" }

if ($Update) {
    if (-not (Test-Path -LiteralPath $ConfigPath)) {
        throw 'The agent was never installed for this Windows user, so there is nothing to update. Run this again with -Url, -Name and -TokenFrom.'
    }
    $cfg = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
    $Url = $cfg.Url
    $Name = $cfg.Name
}
$Url = $Url.TrimEnd('/')
try {
    $health = Invoke-RestMethod -Uri "$Url/healthz" -TimeoutSec 10 -UseBasicParsing
    Write-Host "Hub reachable: status $($health.status)"
} catch {
    Write-Warning "Could not reach $Url/healthz ($($_.Exception.Message)). Is Tailscale connected on this PC? Installing anyway; the agent keeps retrying."
}

if ($Update) {
    Write-Host "Updating '$Name' to agent version $wanted"
} elseif ($TokenFrom) {
    Write-Host "Fetching the agent token from $TokenFrom"
    $plain = "$(& ssh.exe $TokenFrom 'sudo sed -n s/^AGENT_TOKEN=//p /etc/voice-bridge.env')".Trim()
    if ($plain -notmatch '^[0-9A-Za-z_-]{32,}$') { throw 'Could not read the token over SSH; nothing was installed.' }
    $secure = ConvertTo-SecureString $plain -AsPlainText -Force
    $plain = $null
} else {
    $secure = Read-Host -AsSecureString 'Paste AGENT_TOKEN from /etc/voice-bridge.env'
    if ($secure.Length -lt 32) { throw 'That token is too short; nothing was installed.' }
}

New-Item -ItemType Directory -Path $Dir -Force | Out-Null
Copy-Item -LiteralPath $Source -Destination $Script -Force
if (-not $Update) {
    # ConvertFrom-SecureString without a key uses DPAPI: only this Windows user on this PC can decrypt it
    [ordered]@{ Url = $Url; Name = $Name; Token = (ConvertFrom-SecureString $secure) } |
        ConvertTo-Json | Set-Content -LiteralPath $ConfigPath -Encoding UTF8
}

$command = 'powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}"' -f $Script
Set-ItemProperty -Path $RunKey -Name $RunName -Value $command

Stop-Agent
# The hub lists an agent for 10 seconds after its last poll. Let the old one drop off first, so that it
# cannot be mistaken for the new one below.
for ($i = 0; $i -lt 15; $i++) {
    try { if ((Get-OnlineVersion) -eq 0) { break } } catch { break }
    Start-Sleep -Seconds 1
}
Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -ArgumentList @(
    '-NoProfile', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass', '-File', "`"$Script`"")

$found = 0
for ($i = 0; $i -lt 10 -and $found -lt $wanted; $i++) {
    Start-Sleep -Seconds 1
    try { $found = Get-OnlineVersion } catch { }
}
if ($found -ge $wanted) { Write-Host "WORKING: '$Name' is connected with agent version $found. It starts by itself at every logon." }
elseif ($found -gt 0) { Write-Warning "'$Name' is connected, but the hub reports agent version $found, not $wanted. Has the server been updated? Recent log lines:" }
else { Write-Warning "Installed, but '$Name' has not connected yet. Recent log lines:" }
Get-Content -LiteralPath (Join-Path $Dir 'agent.log') -Tail 5 -ErrorAction SilentlyContinue
