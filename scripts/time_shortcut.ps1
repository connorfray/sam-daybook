# Acceptance item 1: time from double-clicking a desktop shortcut (Start-Process on the .lnk,
# the same shell action) until the Edge app window shows the day header (UI Automation sees
# the h1 text, for example "Wed, Nov 4, 2026"). Then a second click: one listener, same PID.
# Windows are matched on their exact title, -Title, "SAM Daybook (acceptance)" by default. The real
# profile's window is titled "SAM Daybook", so it never matches, and -Title "SAM Daybook" is refused.
# Closes only the windows with that title that it opened (WindowPattern.Close), never one that was
# open before it started; never kills msedge.exe.
# Each run stops the server first with POST /api/quit, so run it only against the acceptance profile.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\time_shortcut.ps1 -Out timing.json
param(
    [string]$Lnk = (Join-Path ([Environment]::GetFolderPath("Desktop")) "SAM Daybook (acceptance).lnk"),
    [string]$Header = (Get-Date).ToString("ddd, MMM d, yyyy", [Globalization.CultureInfo]::InvariantCulture),
    [string]$Title = "SAM Daybook (acceptance)",
    [int]$Port = 8766,
    [int]$Runs = 3,
    [string]$Out = ""
)
if (-not (Test-Path -LiteralPath $Lnk)) { throw "Shortcut not found: $Lnk" }
if ($Port -eq 8765 -or $Port -eq 8770) { throw "Port $Port is not the acceptance profile; refusing to quit it." }
# A test profile's window title is "SAM Daybook (<profile>)". Never the real window ("SAM Daybook")
# and never a stopped screen ("SAM Daybook (stopped)", "SAM Daybook (<profile>, stopped)").
if ($Title -cnotmatch '^SAM Daybook \([^(),]+\)$' -or $Title -ceq "SAM Daybook (stopped)") {
    throw "Title '$Title' is not a test profile's window title (expected 'SAM Daybook (<profile>)'); refusing to match it."
}
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$AE = [System.Windows.Automation.AutomationElement]
$root = $AE::RootElement
$scopeChildren = [System.Windows.Automation.TreeScope]::Children
$scopeDesc = [System.Windows.Automation.TreeScope]::Descendants
# exact, case-sensitive match on the window name
$titleCond = New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, $Title)
$headerCond = New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, $Header)

# Windows titled $Title that were open before this script started are never timed and never closed.
$preexisting = @{}
foreach ($w in @($root.FindAll($scopeChildren, $titleCond))) { $preexisting[[int]$w.Current.NativeWindowHandle] = $true }
function Get-AppWindows {
    $mine = @()
    foreach ($w in @($root.FindAll($scopeChildren, $titleCond))) {
        try { if (-not $preexisting.ContainsKey([int]$w.Current.NativeWindowHandle)) { $mine += $w } } catch { }
    }
    return ,$mine
}
function Close-AppWindows {
    foreach ($w in Get-AppWindows) {
        try { $w.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close() } catch { }
    }
    Start-Sleep -Milliseconds 400
}
function Get-Listener {
    # always an array (a single result would otherwise unroll into one object with no Count)
    return ,@(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}
function Stop-Server {
    if ((Get-Listener).Count -gt 0) {
        try {
            Invoke-WebRequest -UseBasicParsing -Method Post -Uri "http://127.0.0.1:$Port/api/quit" `
                -Headers @{ "X-Daybook" = "1" } -Body "{}" -ContentType "application/json" -TimeoutSec 10 | Out-Null
        } catch { Write-Warning "POST /api/quit failed: $($_.Exception.Message)" }
        $deadline = (Get-Date).AddSeconds(15)
        while ((Get-Listener).Count -gt 0 -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 100 }
    }
}

$results = @()
for ($i = 0; $i -lt $Runs; $i++) {
    Close-AppWindows
    Stop-Server
    if ((Get-Listener).Count -gt 0) { throw "port $Port still busy before run $i" }
    Start-Sleep -Seconds 2
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    Start-Process -FilePath $Lnk
    $tWindow = $null; $tHeader = $null; $win = $null
    while ($sw.Elapsed.TotalSeconds -lt 15) {
        if (-not $win) {
            $ws = Get-AppWindows
            if ($ws.Count -gt 0) { $win = $ws[0]; $tWindow = $sw.Elapsed.TotalSeconds }
        }
        if ($win) {
            $h = $null
            try { $h = $win.FindFirst($scopeDesc, $headerCond) } catch { $win = $null }
            if ($h) { $tHeader = $sw.Elapsed.TotalSeconds; break }
        }
        Start-Sleep -Milliseconds 20
    }
    $ls = Get-Listener; $srv = $(if ($ls.Count -gt 0) { $ls[0].OwningProcess } else { $null })
    $results += [pscustomobject]@{ run = $i; window_s = $tWindow; today_s = $tHeader; server_pid = $srv }
    "run {0}: window {1:N2} s, Today header {2:N2} s, server pid {3}" -f $i, $tWindow, $tHeader, $srv
}

# second click while the server from the last run is still up
$before = Get-Listener
$pidBefore = $(if ($before.Count -gt 0) { $before[0].OwningProcess } else { $null })
$nBefore = (Get-AppWindows).Count
$sw2 = [System.Diagnostics.Stopwatch]::StartNew()
Start-Process -FilePath $Lnk
while ((Get-AppWindows).Count -le $nBefore -and $sw2.Elapsed.TotalSeconds -lt 10) { Start-Sleep -Milliseconds 50 }
$tSecond = $sw2.Elapsed.TotalSeconds
Start-Sleep -Seconds 2
$after = Get-Listener
$pidAfter = $(if ($after.Count -gt 0) { $after[0].OwningProcess } else { $null })
$second = [pscustomobject]@{
    windows_before = $nBefore; windows_after = (Get-AppWindows).Count; second_window_s = $tSecond
    listeners_before = $before.Count; listeners_after = $after.Count
    server_pid_before = $pidBefore; server_pid_after = $pidAfter
}
"second click: windows {0} -> {1} in {2:N2} s; listeners on {3}: {4} -> {5}; server pid {6} -> {7}" -f `
    $second.windows_before, $second.windows_after, $second.second_window_s, $Port, `
    $second.listeners_before, $second.listeners_after, $second.server_pid_before, $second.server_pid_after
Close-AppWindows
if ($Out) {
    [pscustomobject]@{ title = $Title; windows_open_before_start = $preexisting.Count; runs = $results; second_click = $second } |
        ConvertTo-Json -Depth 4 | Out-File -Encoding utf8 $Out
}
