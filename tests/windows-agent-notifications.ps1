. (Join-Path $PSScriptRoot '..\scripts\windows-agent-notifications.ps1')

# Drive the same JSON frames as hc events without sending any Windows toasts.
Add-Type -AssemblyName System.Web.Extensions
$decoder = [Web.Script.Serialization.JavaScriptSerializer]::new()
$terminals = @{}
function Check-Frame($frame, $expectedCount, $expectedBody) {
    $result = @(Get-HerdrCompletion $terminals ($decoder.DeserializeObject($frame)))
    if ($result.Count -ne $expectedCount) { throw "Unexpected completion count for $frame" }
    if ($expectedBody -and $result[0].Body -cne $expectedBody) { throw "Unexpected location for $frame" }
}

Check-Frame '{"terminals":[{"address":"t1","state":"live","status":{"state":"idle"},"labels":{"where":"faculty","Team":"a","team":"b"},"turn":2,"created_ms":11,"pid":100},{"address":"server/t1","state":"live","status":{"state":"working","app":"codex"},"labels":{"where":"LAFA"},"turn":1,"created_ms":12,"pid":200}]}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t1","data":{"status":{"state":"idle"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t1","data":{"status":{"state":"working","app":"codex"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t1","data":{"status":{"state":"idle","app":"codex"}}}}' 1 'This computer | faculty'
Check-Frame '{"method":"event","params":{"type":"status","terminal":"t1","data":{"status":{"state":"done"}}}}' 0
Check-Frame '{"method":"missed","params":{"terminals":[{"address":"server/t1","state":"live","status":{"state":"done","app":"codex"},"labels":{"where":"LAFA"},"turn":2,"created_ms":12,"pid":200}]}}' 1 'server | LAFA'
Check-Frame '{"method":"event","params":{"type":"created","terminal":"server/t1","data":{"address":"server/t1","state":"live","status":{"state":"done"},"turn":2,"created_ms":12,"pid":200}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"working"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"blocked"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"working"}}}}' 0
Check-Frame '{"method":"missed","params":{"terminals":[{"address":"server/t1","state":"live","status":{"state":"idle"},"turn":3,"created_ms":12,"pid":201}]}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"working"}}}}' 0
Check-Frame '{"method":"event","params":{"type":"restarted","terminal":"server/t1","data":{"address":"server/t1","state":"live","status":{"state":"idle"},"turn":3,"created_ms":12,"pid":201}}}' 0
Check-Frame '{"method":"event","params":{"type":"status","terminal":"server/t1","data":{"status":{"state":"done","app":"codex"}}}}' 1 'server | server/t1'
Check-Frame '{"method":"event","params":{"type":"removed","terminal":"server/t1"}}' 0
if ($terminals.Count -ne 0) { throw 'Removed terminals should be forgotten.' }
$target = @{ Address = 'server/t1'; Created = 12; ProcessId = 200; Agent = 'codex'; ForegroundId = 310; ForegroundName = 'codex' }
$record = @{ address = 'server/t1'; state = 'live'; created_ms = 12; pid = 200
    status = @{ app = 'codex' }; foreground = @{ pid = 310; name = 'codex' } }
if (!(Test-HerdrTargetRecord $target $record)) { throw 'The exact live thread should match.' }
$record.foreground.pid = 400
if (Test-HerdrTargetRecord $target $record) { throw 'A new agent running in the same shell must not match.' }
$record.foreground.pid = 310
$record.address = 't1'
if (Test-HerdrTargetRecord $target $record) { throw 'An address on another machine must not match.' }
Write-Output 'Windows completion event checks passed.'
