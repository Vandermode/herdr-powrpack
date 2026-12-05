# Windows opens this protocol when the body of a Herdr toast is clicked.
[CmdletBinding(PositionalBinding=$false)]
param([Parameter(Mandatory)][ValidatePattern('\Aherdr-agent-notification://open/[a-f0-9]{32}\z')][string]$Uri)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'windows-agent-notifications.ps1')
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$token = $Uri.Substring($Uri.LastIndexOf('/') + 1)
$path = Join-Path $env:LOCALAPPDATA "herdr-powrpack\notification-targets\$token.json"
if (!(Test-Path -LiteralPath $path -PathType Leaf)) { return }
if ((Get-Item -LiteralPath $path).LastWriteTimeUtc -lt [DateTime]::UtcNow.AddDays(-3)) { return }
$target = [IO.File]::ReadAllText($path) | ConvertFrom-Json
if ($target.Address -cnotmatch '\A(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,63}/)?t[0-9a-z]+\z' -or !$target.Created -or !$target.ProcessId) { return }

function Show-StatusNotice($title, $body) {
    $id = (Get-StartApps -Name Herdr | Where-Object Name -eq 'Herdr' | Select-Object -First 1).AppID
    $notifier = [Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]::CreateToastNotifier($id)
    Show-HerdrNotification $notifier @{ Title = $title; Body = $body }
}

function Test-OriginalTerminal($core, $json) {
    $arguments = $core.Arguments
    # Check the original process before resolving the current tab, including
    # after a machine reconnect or a terminal address being reused.
    $raw = & $core.File @arguments get $target.Address 2>$null | Out-String
    if ($LASTEXITCODE -ne 0 -or !$raw) { return $false }
    $record = $json.DeserializeObject($raw)
    return (Test-HerdrTargetRecord $target $record)
}

function Open-Thread {
    $app = Join-Path $env:LOCALAPPDATA 'Programs\herdr-app\herdr-app.exe'
    $core = Get-HerdrCoreCommand
    $json = New-Object -TypeName System.Web.Script.Serialization.JavaScriptSerializer
    $json.MaxJsonLength = 64MB
    if (!(Test-OriginalTerminal $core $json)) { return $false }
    $desktop = Get-Process -Name herdr-app -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $app -and $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if (!$desktop) { Start-Process -FilePath $app }
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    do {
        # Piping GUI executables makes Windows PowerShell wait for their CLI output.
        $raw = & $app ls 2>$null | Out-String
        if ($LASTEXITCODE -eq 0 -and $raw) {
            $spaces = $json.DeserializeObject($raw).spaces
            foreach ($space in $spaces) {
                foreach ($tab in $space.tabs) {
                    foreach ($pane in $tab.terminals) {
                        $isPane = $pane.terminal -ceq $target.Address
                        $isChild = @($pane.sub_agents | Where-Object { $_ -ceq $target.Address -or $_.address -ceq $target.Address }).Count -gt 0
                        if (!$isPane -and !$isChild) { continue }
                        if (!(Test-OriginalTerminal $core $json)) { return $false }
                        & $app do space.select --id $space.id | Out-Null
                        if ($LASTEXITCODE -ne 0) { return $false }
                        & $app do tab.select --id $tab.id | Out-Null
                        if ($LASTEXITCODE -ne 0) { return $false }
                        if ($isPane) { & $app do pane.focus --terminal $target.Address | Out-Null }
                        else { & $app do agent.focus --terminal $target.Address | Out-Null }
                        if ($LASTEXITCODE -ne 0) { return $false }
                        $desktop = Get-Process -Name herdr-app | Where-Object { $_.Path -eq $app -and $_.MainWindowHandle -ne 0 } | Select-Object -First 1
                        if (!$desktop) { return $false }
                        Add-Type -Namespace Herdr -Name NotificationWindow -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool IsIconic(System.IntPtr h);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool ShowWindowAsync(System.IntPtr h, int state);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool SetForegroundWindow(System.IntPtr h);
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern System.IntPtr GetForegroundWindow();
'@
                        $hwnd = $desktop.MainWindowHandle
                        if ([Herdr.NotificationWindow]::IsIconic($hwnd)) { [void][Herdr.NotificationWindow]::ShowWindowAsync($hwnd, 9) }
                        [void][Herdr.NotificationWindow]::SetForegroundWindow($hwnd)
                        if ([Herdr.NotificationWindow]::GetForegroundWindow() -ne $hwnd) {
                            [void](New-Object -ComObject WScript.Shell).AppActivate($desktop.Id)
                            Start-Sleep -Milliseconds 150
                        }
                        if ([Herdr.NotificationWindow]::GetForegroundWindow() -eq $hwnd) { return $true }
                        Show-StatusNotice 'Thread selected in Herdr' 'Select Herdr on the taskbar to see the finished thread.'
                        return $true
                    }
                }
            }
        }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    return $false
}

Add-Type -AssemblyName System.Web.Extensions
try { $opened = Open-Thread } catch { $opened = $false }
if (!$opened) { Show-StatusNotice 'Herdr session unavailable' 'The original agent session has closed, changed, or its machine is offline.' }
