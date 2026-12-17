#Requires -Version 5.1
<#
.SYNOPSIS
    Voice Bridge PC agent. Long-polls the Voice Bridge hub over Tailscale and controls media on this PC.
.DESCRIPTION
    Runs in the signed-in user's session (media control only works there), started at logon by the
    HKCU Run entry that Install-VoiceBridgeAgent.ps1 creates. Makes outbound requests only, and knows
    only the fixed actions in Invoke-Action.
    Config: %LOCALAPPDATA%\VoiceBridge\config.json   Log: %LOCALAPPDATA%\VoiceBridge\agent.log
.EXAMPLE
    .\VoiceBridgeAgent.ps1 -SelfTest
    Shows what the media session API reports, then exits. Presses nothing.
#>
[CmdletBinding()]
param(
    [string]$ConfigPath = (Join-Path $env:LOCALAPPDATA 'VoiceBridge\config.json'),
    [switch]$SelfTest
)

$AgentVersion = 2      # sent with every poll; the installer reads this line too

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$LogPath = Join-Path (Split-Path -Parent $ConfigPath) 'agent.log'

function Write-Log {
    param([string]$Message)
    try {
        if ((Test-Path -LiteralPath $LogPath) -and (Get-Item -LiteralPath $LogPath).Length -gt 1MB) {
            Move-Item -LiteralPath $LogPath -Destination "$LogPath.old" -Force
        }
        Add-Content -LiteralPath $LogPath -Value ('{0:yyyy-MM-dd HH:mm:ss} {1}' -f (Get-Date), $Message) -Encoding UTF8
    } catch { }
}

# One agent per user session
if (-not $SelfTest) {
    $createdNew = $false
    $mutex = New-Object System.Threading.Mutex($true, 'Local\VoiceBridgeAgent', [ref]$createdNew)
    if (-not $createdNew) { Write-Log 'another agent is already running, exiting'; return }
}

Add-Type -Namespace VoiceBridge -Name Keys -MemberDefinition @'
[DllImport("user32.dll")]
public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
[DllImport("user32.dll")]
public static extern bool LockWorkStation();
[DllImport("user32.dll")]
public static extern bool PostMessage(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);
[DllImport("powrprof.dll")]
public static extern byte IsPwrSuspendAllowed();
'@

# Windows virtual-key codes for the media keys
$VK = @{ Mute = 0xAD; VolumeDown = 0xAE; VolumeUp = 0xAF; Next = 0xB0; Previous = 0xB1; PlayPause = 0xB3 }

function Send-Key {
    param([int]$Code, [int]$Times = 1)
    for ($i = 0; $i -lt $Times; $i++) {
        [VoiceBridge.Keys]::keybd_event([byte]$Code, 0, 0, [UIntPtr]::Zero)   # key down
        [VoiceBridge.Keys]::keybd_event([byte]$Code, 0, 2, [UIntPtr]::Zero)   # key up
        Start-Sleep -Milliseconds 5
    }
}

# Talks to the Windows media sessions (Windows 10 1809 and later), which works whichever window is in
# front. Runs in its own runspace so that a stuck call can be abandoned. Outputs lines for the log.
$MediaWork = {
    param($Action, $State)
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $managerType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager, Windows.Media.Control, ContentType=WindowsRuntime]
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1

    function Wait-Operation {
        param($Operation, $ResultType)
        $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
        if (-not $task.Wait(1500)) { throw 'timed out' }
        $task.Result
    }

    $manager = Wait-Operation ($managerType::RequestAsync()) $managerType
    $sessions = New-Object System.Collections.ArrayList
    foreach ($s in $manager.GetSessions()) { [void]$sessions.Add($s) }
    $current = $manager.GetCurrentSession()

    if ($Action -eq 'list') {
        if ($sessions.Count -eq 0) { 'no media sessions' }
        foreach ($s in $sessions) {
            $info = $s.GetPlaybackInfo()
            $can = $info.Controls
            '{0}: {1}; enabled: play={2} pause={3} next={4} previous={5}' -f $s.SourceAppUserModelId,
                $info.PlaybackStatus, $can.IsPlayEnabled, $can.IsPauseEnabled, $can.IsNextEnabled, $can.IsPreviousEnabled
        }
        if ($null -ne $current) { 'current session: {0}' -f $current.SourceAppUserModelId }
        return
    }

    if ($sessions.Count -eq 0) { $State.UseKey = 'no media session'; return }

    $playing = New-Object System.Collections.ArrayList
    $paused = New-Object System.Collections.ArrayList
    foreach ($s in $sessions) {
        $status = 0
        try { $status = [int]$s.GetPlaybackInfo().PlaybackStatus } catch { }      # that app is just closing
        if ($status -eq 4) { [void]$playing.Add($s) }      # 4 = Playing, 5 = Paused
        if ($status -eq 5) { [void]$paused.Add($s) }
    }

    $targets = New-Object System.Collections.ArrayList
    if ($Action -eq 'pause') {
        if ($playing.Count -eq 0) { 'pause: nothing is playing, left alone'; return }
        $targets = $playing
    } elseif ($Action -eq 'play') {
        if ($playing.Count -gt 0) { 'play: something is already playing, left alone'; return }
        if ($null -ne $current) { [void]$targets.Add($current) }
        elseif ($paused.Count -gt 0) { [void]$targets.Add($paused[0]) }
    } else {
        if ($playing.Count -gt 0) { [void]$targets.Add($playing[0]) }
        elseif ($null -ne $current) { [void]$targets.Add($current) }
    }
    if ($targets.Count -eq 0) {
        if ($Action -eq 'play_pause') { $State.UseKey = 'no usable media session' }
        else { '{0}: no session to send it to' -f $Action }
        return
    }

    foreach ($s in $targets) {
        $app = $s.SourceAppUserModelId
        $State.Asked = $true      # from here on the app may have acted, so an error must not add a key press
        try {
            if ($Action -eq 'pause') { $operation = $s.TryPauseAsync() }
            elseif ($Action -eq 'play') { $operation = $s.TryPlayAsync() }
            elseif ($Action -eq 'next') { $operation = $s.TrySkipNextAsync() }
            elseif ($Action -eq 'previous') { $operation = $s.TrySkipPreviousAsync() }
            else { $operation = $s.TryTogglePlayPauseAsync() }
            $accepted = Wait-Operation $operation ([bool])
            '{0}: session {1} returned {2}' -f $Action, $app, $accepted
            if (-not $accepted -and $sessions.Count -eq 1) { $State.UseKey = 'the only session refused' }
        } catch {
            '{0}: session {1} failed: {2}' -f $Action, $app, $_.Exception.GetBaseException().Message
        }
    }
}

function Invoke-MediaWork {
    param([string]$Action, $State)
    $ps = [powershell]::Create()
    [void]$ps.AddScript($MediaWork.ToString()).AddArgument($Action).AddArgument($State)
    $job = $ps.BeginInvoke()
    if (-not $job.AsyncWaitHandle.WaitOne(5000)) {
        [void]$ps.BeginStop($null, $null)      # not Stop or Dispose: both would wait for the stuck call
        throw 'no reply within 5 seconds'
    }
    try { $ps.EndInvoke($job) } finally { $ps.Dispose() }
}

function Invoke-Media {
    param([string]$Action, [int]$Key)
    $state = [hashtable]::Synchronized(@{ Asked = $false; UseKey = '' })
    try {
        foreach ($line in @(Invoke-MediaWork $Action $state)) { Write-Log $line }
    } catch {
        Write-Log ('{0}: media session API failed: {1}' -f $Action, $_.Exception.GetBaseException().Message)
        if (-not $state.Asked) { $state.UseKey = 'media session API unavailable' }
    }
    if ($state.UseKey) {
        Send-Key $Key
        Write-Log ('{0}: pressed the media key ({1})' -f $Action, $state.UseKey)
    }
}

function Start-PCSleep {
    Write-Log 'going to sleep'
    Start-Sleep -Seconds 2
    if ([VoiceBridge.Keys]::IsPwrSuspendAllowed() -ne 0) {
        Add-Type -AssemblyName System.Windows.Forms
        # Suspend, not hibernate; not forced; wake events left on. Returns once the PC is awake again.
        if (-not [System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)) {
            throw 'Windows refused to sleep'
        }
    } else {
        # Modern Standby PCs have no S1-S3, and SetSuspendState would hibernate them or do nothing.
        # They enter standby when the display goes off: WM_SYSCOMMAND, SC_MONITORPOWER, 2 = off, to all windows.
        [void][VoiceBridge.Keys]::PostMessage([IntPtr]0xFFFF, 0x0112, [IntPtr]0xF170, [IntPtr]2)
        Write-Log 'sleep: no S1-S3 on this PC, so turned the display off to enter Modern Standby'
    }
}

function Invoke-Action {
    param([string]$Action, [int]$Value = -1)
    switch ($Action) {
        'pause'       { Invoke-Media 'pause' $VK.PlayPause; return }      # these log their own route
        'play'        { Invoke-Media 'play' $VK.PlayPause; return }
        'play_pause'  { Invoke-Media 'play_pause' $VK.PlayPause; return }
        'next'        { Invoke-Media 'next' $VK.Next; return }
        'previous'    { Invoke-Media 'previous' $VK.Previous; return }
        'lock'        { if (-not [VoiceBridge.Keys]::LockWorkStation()) { throw 'Windows refused to lock' } }
        'sleep'       { Start-PCSleep }
        'mute'        { Send-Key $VK.Mute }
        'volume_up'   { Send-Key $VK.VolumeUp 5 }      # each press moves Windows volume by 2
        'volume_down' { Send-Key $VK.VolumeDown 5 }
        'volume_set'  {
            if ($Value -lt 0 -or $Value -gt 100) { Write-Log "ignored volume_set $Value"; return }
            Send-Key $VK.VolumeDown 50                 # down to zero, then up to the target
            Send-Key $VK.VolumeUp ([int][math]::Round($Value / 2))
        }
        default       { Write-Log "ignored unknown action '$Action'"; return }
    }
    Write-Log ("did {0}{1}" -f $Action, $(if ($Value -ge 0) { " $Value" } else { '' }))
}

if ($SelfTest) {
    Write-Host ('agent version {0}, PowerShell {1}, Windows {2}' -f $AgentVersion, $PSVersionTable.PSVersion, [Environment]::OSVersion.Version)
    try {
        $lines = @(Invoke-MediaWork 'list' $null)
        Write-Host 'media session API: working'
        foreach ($line in $lines) { Write-Host "  $line" }
    } catch {
        Write-Host ('media session API: FAILED: {0}' -f $_.Exception.GetBaseException().Message)
    }
    if ([VoiceBridge.Keys]::IsPwrSuspendAllowed() -ne 0) { Write-Host 'sleep: ordinary sleep (S1-S3)' }
    else { Write-Host 'sleep: no S1-S3, will turn the display off to enter Modern Standby' }
    return
}

try {
    $cfg = Get-Content -LiteralPath $ConfigPath -Raw | ConvertFrom-Json
    foreach ($p in 'Url', 'Name', 'Token') {
        if (-not $cfg.PSObject.Properties[$p] -or -not $cfg.$p) { throw "config is missing '$p'" }
    }
    # Token is DPAPI-encrypted for this Windows user by the installer
    $token = (New-Object System.Net.NetworkCredential('', (ConvertTo-SecureString $cfg.Token))).Password
} catch {
    Write-Log "cannot load ${ConfigPath}: $($_.Exception.Message)"
    return
}

$uri = '{0}/agent/poll?name={1}&v={2}' -f $cfg.Url.TrimEnd('/'), [uri]::EscapeDataString($cfg.Name), $AgentVersion
$headers = @{ Authorization = "Bearer $token" }
$delay = 1
$failing = $false
Write-Log "started as '$($cfg.Name)' (version $AgentVersion) against $($cfg.Url)"

while ($true) {
    try {
        # The hub holds the request open for up to 25 seconds and answers the moment there is a command
        $reply = Invoke-RestMethod -Uri $uri -Headers $headers -TimeoutSec 40 -UseBasicParsing
        if ($failing) { Write-Log 'connected again'; $failing = $false }
        $delay = 1
        if ($reply -and $reply.PSObject.Properties['commands']) {
            foreach ($c in @($reply.commands)) {
                if (-not $c -or -not $c.PSObject.Properties['action']) { continue }
                $value = if ($c.PSObject.Properties['value']) { [int]$c.value } else { -1 }
                try { Invoke-Action -Action ([string]$c.action) -Value $value }
                catch { Write-Log "action failed: $($_.Exception.Message)" }
            }
        }
    } catch {
        if (-not $failing) { Write-Log "poll failed: $($_.Exception.Message)"; $failing = $true }
        Start-Sleep -Seconds $delay
        $delay = [math]::Min($delay * 2, 60)
    }
}
