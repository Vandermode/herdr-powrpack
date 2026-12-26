. (Join-Path $PSScriptRoot '..\scripts\windows-agent-notifications.ps1')

# Drive the same JSON frames as hc events without sending any Windows toasts.
Add-Type -AssemblyName System.Web.Extensions
$decoder = [Web.Script.Serialization.JavaScriptSerializer]::new()
$terminals = @{}
function Check-Frame($frame, $expectedCount, $expectedBody, $expectedTitle) {
    $result = @(Get-HerdrAgentAlert $terminals ($decoder.DeserializeObject($frame)))
    if ($result.Count -ne $expectedCount) { throw "Unexpected alert count for $frame" }
    if ($expectedBody -and $result[0].Body -cne $expectedBody) { throw "Unexpected location for $frame" }
    if ($expectedTitle -and $result[0].Title -cne $expectedTitle) { throw "Unexpected title for $frame" }
}

Check-Frame '{"terminals":[{"address":"t1","state":"live","status":{"state":"idle"},"labels":{"where":"faculty","Team":"a","team":"b"},"turn":2,"created_ms":11,"pid":100},{"address":"server/t1","state":"live","status":{"state":"working","app":"codex"},"labels":{"where":"LAFA"},"turn":1,"created_ms":12,"pid":200}]}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t1","data":{"status":{"state":"idle"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t1","data":{"status":{"state":"working","app":"codex"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t1","data":{"status":{"state":"idle","app":"codex"}}}}' 1 'This computer | faculty' 'Codex finished a turn'
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t1","data":{"status":{"state":"done"}}}}' 0
Check-Frame '{"method":"missed","params":{"terminals":[{"address":"server/t1","state":"live","status":{"state":"done","app":"codex"},"labels":{"where":"LAFA"},"turn":2,"created_ms":12,"pid":200}]}}' 1 'server | LAFA'
Check-Frame '{"method":"event","params":{"type":"created","terminal":"server/t1","data":{"address":"server/t1","state":"live","status":{"state":"done"},"turn":2,"created_ms":12,"pid":200}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"working"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"blocked","app":"codex"}}}}' 1 'server | server/t1' 'Codex needs input'
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"blocked","app":"codex"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"working"}}}}' 0
Check-Frame '{"method":"missed","params":{"terminals":[{"address":"server/t1","state":"live","status":{"state":"idle"},"turn":3,"created_ms":12,"pid":201}]}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"working"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"restarted","terminal":"server/t1","data":{"address":"server/t1","state":"live","status":{"state":"idle"},"turn":3,"created_ms":12,"pid":201}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"done","app":"codex"}}}}' 1 'server | server/t1'
Check-Frame '{"method":"event","params":{"type":"removed","terminal":"server/t1"}}' 0
if ($terminals.Count -ne 0) { throw 'Removed terminals should be forgotten.' }
$blockedSnapshot = '{"terminals":[{"address":"t2","state":"live","status":{"state":"blocked","app":"claude"},"labels":{"where":"faculty"},"turn":1,"created_ms":22,"pid":220}]}'
Check-Frame $blockedSnapshot 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t2","data":{"status":{"state":"working","app":"claude"}}}}' 0
Check-Frame ('{"method":"missed","params":' + $blockedSnapshot + '}') 1 'This computer | faculty' 'Claude Code needs input'
Check-Frame $blockedSnapshot 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t2","data":{"status":{"state":"working","app":"claude"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t2","data":{"status":{"state":"blocked","app":"claude"}}}}' 1 'This computer | faculty' 'Claude Code needs input'
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t2","data":{"status":{"state":"working","app":"claude"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t2","data":{"status":{"state":"done","app":"claude"}}}}' 1 'This computer | faculty' 'Claude Code finished a turn'
$createdBlocked = '{"method":"event","params":{"type":"created","terminal":"t3","data":{"address":"t3","state":"live","status":{"state":"blocked","app":"codex"},"created_ms":23,"pid":230}}}'
Check-Frame $createdBlocked 1 'This computer | t3' 'Codex needs input'
Check-Frame $createdBlocked 0
$target = @{ Address = 'server/t1'; Created = 12; ProcessId = 200; Agent = 'codex'; ForegroundId = 310; ForegroundName = 'codex' }
$record = @{ address = 'server/t1'; state = 'live'; created_ms = 12; pid = 200
    status = @{ app = 'codex' }; foreground = @{ pid = 310; name = 'codex' } }
if (!(Test-HerdrTargetRecord $target $record)) { throw 'The exact live thread should match.' }
$record.foreground.pid = 400
if (Test-HerdrTargetRecord $target $record) { throw 'A new agent running in the same shell must not match.' }
$record.foreground.pid = 310
$record.address = 't1'
if (Test-HerdrTargetRecord $target $record) { throw 'An address on another machine must not match.' }
& {
    function Get-PersistentInstance($core, $target) { return $core.Instance }
    $current = @{ Instance = '123456abcdef:%45:310:107' }
    $record.address = $target.Address
    $target.ForegroundName = $record.foreground.name = 'tmux: client'
    if (Test-HerdrTargetRecord $target $record $current) { throw 'Missing tmux identity accepted.' }
    $target.Instance = $current.Instance
    if (!(Test-HerdrTargetRecord $target $record $current)) { throw 'Original tmux target rejected.' }
    $current.Instance = '123456abcdef:%45:310:109'
    if (Test-HerdrTargetRecord $target $record $current) { throw 'Reused tmux PID accepted.' }
}
Write-Output 'Windows input and completion event checks passed.'

$scratch = Join-Path ([IO.Path]::GetTempPath()) ("Herdr notification " + [Guid]::NewGuid().ToString('N'))
[void][IO.Directory]::CreateDirectory($scratch)
$launcher = Join-Path $scratch 'HerdrNotificationOpen.exe'
$opener = Join-Path $scratch 'windows-notification-target.ps1'
$result = Join-Path $scratch 'result.txt'
try {
    Install-NotificationLauncher $scratch $launcher
    $pe = [IO.File]::ReadAllBytes($launcher)
    $header = [BitConverter]::ToInt32($pe, 0x3c)
    if ([BitConverter]::ToUInt16($pe, $header + 24 + 68) -ne 2) { throw 'Protocol launcher must use the Windows GUI subsystem.' }
    @'
param([string]$Uri)
Add-Type -Name Window -Namespace Probe -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("kernel32.dll")] public static extern System.IntPtr GetConsoleWindow();
[System.Runtime.InteropServices.DllImport("user32.dll")] public static extern bool IsWindowVisible(System.IntPtr hwnd);
"@
$visible = [Probe.Window]::IsWindowVisible([Probe.Window]::GetConsoleWindow())
[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'result.txt'), "$Uri|$visible")
'@ | Set-Content -LiteralPath $opener -Encoding UTF8
    $uri = 'herdr-agent-notification://open/' + [Guid]::NewGuid().ToString('N')
    $rejected = Start-Process -FilePath $launcher -ArgumentList "$uri extra" -WindowStyle Hidden -PassThru -Wait
    if ($rejected.ExitCode -ne 2 -or (Test-Path $result)) { throw 'Unexpected arguments must not run the opener.' }
    $accepted = Start-Process -FilePath $launcher -ArgumentList $uri -WindowStyle Hidden -PassThru -Wait
    if ($accepted.ExitCode -ne 0 -or [IO.File]::ReadAllText($result) -cne "$uri|False") {
        throw 'The opener must receive the exact URI with no visible console.'
    }
} finally {
    foreach ($file in $launcher, $opener, $result, (Join-Path $scratch 'windows-notification-launcher.cs')) { [IO.File]::Delete($file) }
    [IO.Directory]::Delete($scratch)
}
Write-Output 'Windowless protocol launcher checks passed.'
