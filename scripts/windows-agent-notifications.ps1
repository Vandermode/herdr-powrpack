# Run with Windows PowerShell 5.1 (the Windows Runtime notification APIs).
param([switch]$Install)

$ErrorActionPreference = 'Stop'

function Install-NotificationLauncher($directory, $launcher) {
    $name = 'windows-notification-launcher.cs'
    $source = Join-Path $PSScriptRoot $name
    $installed = Join-Path $directory $name
    if ((Test-Path -LiteralPath $launcher -PathType Leaf) -and (Test-Path -LiteralPath $installed -PathType Leaf) -and
        (Get-FileHash -LiteralPath $source).Hash -eq (Get-FileHash -LiteralPath $installed).Hash) { return }
    $temporary = Join-Path $directory ("launcher-" + [Guid]::NewGuid().ToString('N') + ".exe")
    try {
        $compiler = Join-Path ([Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()) 'csc.exe'
        & $compiler /nologo /target:winexe "/out:$temporary" $source
        if ($LASTEXITCODE -ne 0) { throw 'Could not build the Herdr notification launcher.' }
        if (Test-Path -LiteralPath $launcher) {
            [IO.File]::Replace($temporary, $launcher, [NullString]::Value)
        } else { [IO.File]::Move($temporary, $launcher) }
        if ($source -ne $installed) { Copy-Item -LiteralPath $source -Destination $installed -Force }
    } finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary } }
}

function Install-HerdrNotifications {
    $directory = Join-Path $env:LOCALAPPDATA 'herdr-powrpack'
    $watcher = Join-Path $directory 'windows-agent-notifications.ps1'
    $opener = Join-Path $directory 'windows-notification-target.ps1'
    $launcher = Join-Path $directory 'HerdrNotificationOpen.exe'
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments = '-NoProfile -NonInteractive -WindowStyle Hidden -File "' + $watcher + '"'
    $startup = [Environment]::GetFolderPath('Startup')
    $linkPath = Join-Path $startup 'Herdr Agent Notifications.lnk'
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($linkPath)
    if ((Test-Path -LiteralPath $linkPath) -and ($link.TargetPath -ne $powershell -or $link.Arguments -ne $arguments)) {
        throw "Another shortcut already uses $linkPath"
    }
    $protocol = 'HKCU:\Software\Classes\herdr-agent-notification'
    $oldHandler = '"' + $powershell + '" -NoProfile -NonInteractive -WindowStyle Hidden -File "' + $opener + '" -Uri "%1"'
    $handler = '"' + $launcher + '" "%1"'
    if (Test-Path -LiteralPath $protocol) {
        $key = Get-Item -LiteralPath "$protocol\shell\open\command" -ErrorAction SilentlyContinue
        if (!$key -or $key.GetValue('') -notin $oldHandler, $handler) {
            throw 'The notification protocol already belongs to a different handler.'
        }
    }
    [void][IO.Directory]::CreateDirectory($directory)
    Install-NotificationLauncher $directory $launcher
    $openerSource = Join-Path $PSScriptRoot 'windows-notification-target.ps1'
    if ($openerSource -ne $opener) { Copy-Item -LiteralPath $openerSource -Destination $opener -Force }
    $hadWatcher = Test-Path -LiteralPath $watcher
    $updated = $hadWatcher -and ((Get-FileHash -LiteralPath $watcher).Hash -ne (Get-FileHash -LiteralPath $PSCommandPath).Hash)
    if (!$hadWatcher -or $updated) { Copy-Item -LiteralPath $PSCommandPath -Destination $watcher -Force }
    [void](New-Item -Path "$protocol\shell\open\command" -Force)
    Set-Item -LiteralPath $protocol -Value 'URL:Herdr agent notification'
    [void](New-ItemProperty -LiteralPath $protocol -Name 'URL Protocol' -Value '' -PropertyType String -Force)
    Set-Item -LiteralPath "$protocol\shell\open\command" -Value $handler
    $link.TargetPath = $powershell
    $link.Arguments = $arguments
    $link.Description = 'Show Windows notifications when a Herdr agent needs input or finishes.'
    $link.Save()
    if ($updated) {
        $session = [Diagnostics.Process]::GetCurrentProcess().SessionId
        $expected = '"' + $powershell + '" ' + $arguments
        Get-CimInstance Win32_Process -Filter "Name='powershell.exe' AND SessionId=$session" |
            Where-Object { $_.ExecutablePath -eq $powershell -and ([string]$_.CommandLine).Trim() -eq $expected } |
            ForEach-Object { $old = Get-Process -Id $_.ProcessId; $old.Kill(); $old.WaitForExit() }
    }
    Start-Process -FilePath $powershell -ArgumentList $arguments -WindowStyle Hidden
}

function New-AgentAlert($entry, $address) {
    $machine = if ($address.Contains('/')) { $address.Split('/')[0] } else { 'This computer' }
    $app = switch ($entry.App) {
        'codex' { 'Codex' }
        { $_ -in 'claude', 'claude-code' } { 'Claude Code' }
        { $_ -in 'agy', 'antigravity', 'antigravity-cli' } { 'Antigravity' }
        default { if ($entry.App) { $entry.App } else { 'Agent' } }
    }
    $where = if ($entry.Where) { $entry.Where } else { $address }
    $title = if ($entry.State -eq 'blocked') { "$app needs input" } else { "$app finished a turn" }
    [pscustomobject]@{ Title = $title; Body = "$machine | $where"
        Target = @{ Address = $address; Created = $entry.Created; ProcessId = $entry.ProcessId
            ForegroundId = $entry.ForegroundId; ForegroundName = $entry.ForegroundName; Agent = $entry.App } }
}

function Get-PersistentInstance($core, $target) {
    # The same tmux client can switch away from its original session. Resolve
    # its verified inner process without attaching, typing, or reading titles.
    if ($target.ForegroundName -cne 'tmux: client' -or !$target.ForegroundId -or
        $target.Address -cnotmatch '\A([A-Za-z0-9][A-Za-z0-9_.-]{0,63})/(t[0-9a-z]+)\z') { return }
    $machine = $Matches[1]
    $terminal = $Matches[2]
    $arguments = @($core.Arguments) + @('exec','--on',$machine,'--timeout','3','--','.local/bin/herdr-status','targets')
    try {
        $raw = & $core.File @arguments 2>$null | Out-String
        if ($LASTEXITCODE -ne 0 -or !$raw -or $raw.Length -gt 262144) { return }
        $rows = @((ConvertFrom-Json -InputObject $raw) | Where-Object {
            $_.address -ceq $terminal -and $_.client -eq $target.ForegroundId -and $_.app -ceq $target.Agent
        })
        if ($rows.Count -eq 1 -and $rows[0].instance -cmatch '\A[0-9a-f]{12}:%[0-9]+:[0-9]+:[0-9]+\z') {
            return [string]$rows[0].instance
        }
    } catch { return }
}

function Test-HerdrTargetRecord($target, $record, $core) {
    if ($record.state -ne 'live' -or $record.address -cne $target.Address -or
        $record.created_ms -ne $target.Created -or $record.pid -ne $target.ProcessId) { return $false }
    if ($target.Agent -and $target.Agent -ne $record.status.app) { return $false }
    # A single terminal shell can successively run different agent sessions.
    # Its root PID alone does not identify the agent that sent the notification.
    if (!$target.ForegroundId -or $target.ForegroundId -ne $record.foreground.pid -or
        $target.ForegroundName -ne $record.foreground.name) { return $false }
    if ($target.ForegroundName -ceq 'tmux: client' -and $target.Address.Contains('/')) {
        return ($target.Instance -and $target.Instance -ceq (Get-PersistentInstance $core $target))
    }
    return $true
}

function Update-TerminalRecord($terminals, $record, [switch]$NewTerminal) {
    $address = $record.address
    if (!$address) { return }
    if ($record.state -ne 'live') { $terminals.Remove($address); return }
    $old = $terminals[$address]
    $entry = @{ State = $record.status.state; App = $record.status.app; Where = $record.labels.where
        ForegroundId = $record.foreground.pid; ForegroundName = $record.foreground.name
        Created = $record.created_ms; ProcessId = $record.pid; Turn = $record.turn; Announced = $record.status.state -eq 'done' }
    $terminals[$address] = $entry
    if ($entry.State -eq 'blocked') {
        if (($NewTerminal -and !$old) -or ($old -and $entry.Created -eq $old.Created -and
            $entry.ProcessId -eq $old.ProcessId -and $old.State -ne 'blocked')) {
            New-AgentAlert $entry $address
        }
        return
    }
    if (!$old -or !$old.Created -or $entry.Created -ne $old.Created -or !$old.ProcessId -or $old.ProcessId -ne $entry.ProcessId) { return }
    if ($old.State -eq 'working' -and $entry.State -in 'idle', 'done' -and $entry.Turn -gt $old.Turn) {
        $entry.Announced = $true
        New-AgentAlert $entry $address
    } elseif ($entry.State -eq 'idle') { $entry.Announced = $old.Announced }
}

function Get-HerdrAgentAlert($terminals, $message) {
    # The first snapshot seeds state silently. Later snapshots can confirm the
    # end of a turn already in progress before a disconnect or a missed event.
    if ($message.method -eq 'missed') { $message = $message.params }
    if ($null -ne $message.terminals) {
        $seen = @{}
        foreach ($record in $message.terminals) {
            $seen[$record.address] = $true
            Update-TerminalRecord $terminals $record
        }
        foreach ($key in @($terminals.Keys)) { if (!$seen.ContainsKey($key)) { $terminals.Remove($key) } }
        return
    }
    if ($message.method -ne 'event') { return }
    $eventData = $message.params
    $address = $eventData.terminal
    if (!$address) { return }
    $data = $eventData.data
    switch ($eventData.type) {
        'created' { Update-TerminalRecord $terminals $data -NewTerminal }
        'restarted' { $terminals.Remove($address); Update-TerminalRecord $terminals $data -NewTerminal }
        'turn' { if ($terminals.ContainsKey($address)) { $terminals[$address].Turn = $data.turn } }
        'foreground' {
            if ($terminals.ContainsKey($address)) {
                $terminals[$address].ForegroundId = $data.pid
                $terminals[$address].ForegroundName = $data.name
            }
        }
        { $_ -in 'removed', 'finished', 'lost' } { $terminals.Remove($address) }
        'labels' {
            if ($terminals.ContainsKey($address)) { $terminals[$address].Where = $data.labels.where }
        }
        'status' {
            if (!$terminals.ContainsKey($address)) { $terminals[$address] = @{} }
            $entry = $terminals[$address]
            $before = $entry.State
            $after = $data.status.state
            $entry.State = $after
            if ($data.status.app) { $entry.App = $data.status.app }
            if (!$after) { $entry.App = $null; $entry.Announced = $false; return }
            if ($after -in 'working', 'blocked', 'error') {
                $entry.Announced = $false
                if ($after -eq 'blocked' -and $before -ne 'blocked') { New-AgentAlert $entry $address }
                return
            }
            if (!$entry.Announced -and ($after -eq 'done' -or ($before -eq 'working' -and $after -eq 'idle'))) {
                $entry.Announced = $true
                New-AgentAlert $entry $address
            }
        }
    }
}

function Show-HerdrNotification($notifier, $completion) {
    $xml = [Windows.Data.Xml.Dom.XmlDocument,Windows.Data.Xml.Dom.XmlDocument,ContentType=WindowsRuntime]::new()
    $xml.LoadXml('<toast><visual><binding template="ToastGeneric"><text/><text/></binding></visual></toast>')
    if ($completion.Target -and $completion.Target.Created -and $completion.Target.ProcessId) {
        $directory = Join-Path $env:LOCALAPPDATA 'herdr-powrpack\notification-targets'
        [void][IO.Directory]::CreateDirectory($directory)
        $cutoff = [DateTime]::UtcNow.AddDays(-3)
        Get-ChildItem -LiteralPath $directory -Filter '*.json' -File |
            Where-Object { $_.BaseName -cmatch '^[a-f0-9]{32}$' -and $_.LastWriteTimeUtc -lt $cutoff } |
            ForEach-Object { [IO.File]::Delete($_.FullName) }
        $token = [Guid]::NewGuid().ToString('N')
        [IO.File]::WriteAllText((Join-Path $directory "$token.json"), ($completion.Target | ConvertTo-Json -Compress))
        $xml.DocumentElement.SetAttribute('activationType', 'protocol')
        $xml.DocumentElement.SetAttribute('launch', "herdr-agent-notification://open/$token")
    }
    $nodes = $xml.GetElementsByTagName('text')
    $index = 0
    foreach ($value in $completion.Title, $completion.Body) {
        $clean = ([string]$value -replace '[\p{Cc}\p{Cf}]', ' ').Trim()
        $text = $clean.Substring(0, [Math]::Min(160, $clean.Length))
        [void]$nodes.Item($index).AppendChild($xml.CreateTextNode($text))
        $index++
    }
    $toast = [Windows.UI.Notifications.ToastNotification,Windows.UI.Notifications,ContentType=WindowsRuntime]::new($xml)
    $toast.ExpirationTime = [DateTimeOffset]::Now.AddDays(3)
    $notifier.Show($toast)
}

function Get-HerdrCoreCommand {
    $settings = Get-Content -LiteralPath (Join-Path $env:USERPROFILE '.config\herdr-app\settings.json') -Raw | ConvertFrom-Json
    if (!$settings.wsl) { return @{ File = (Find-HerdrWindowsCore $settings.core); Arguments = @() } }
    $wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
    $linuxHome = & $wsl --distribution $settings.wsl --exec /usr/bin/printenv HOME
    if ($LASTEXITCODE -ne 0 -or !$linuxHome) { throw 'WSL is unavailable.' }
    @{ File = $wsl; Arguments = @('--distribution', $settings.wsl, '--exec', "$linuxHome/.local/bin/hc") }
}

function Find-HerdrWindowsCore($configured) {
    if ($configured) { return $configured }
    foreach ($name in 'hc.exe', 'herdr-core.exe') {
        $installed = Join-Path $env:LOCALAPPDATA "Programs\herdr-core\$name"
        if (Test-Path -LiteralPath $installed -PathType Leaf) { return $installed }
    }
    $onPath = Get-Command hc.exe,herdr-core.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($onPath) { return $onPath.Source }
    throw 'Cannot find the Windows Herdr core.'
}

function Watch-HerdrAgents {
    $created = $false
    $mutex = [Threading.Mutex]::new($true, 'Local\Herdr.PowrPack.AgentNotifications', [ref]$created)
    if (!$created) { $mutex.Dispose(); return }
    try {
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        # Windows PowerShell's ConvertFrom-Json rejects case-distinct keys in
        # terminal labels and document events; the core permits both.
        Add-Type -AssemblyName System.Web.Extensions
        $json = [Web.Script.Serialization.JavaScriptSerializer]::new()
        $json.MaxJsonLength = 64MB
        $terminals = @{}
        while ($true) {
            try {
                $appId = (Get-StartApps -Name Herdr | Where-Object Name -eq 'Herdr' | Select-Object -First 1).AppID
                if (!$appId) { throw 'Herdr has no Start menu entry.' }
                $notifier = [Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]::CreateToastNotifier($appId)
                $core = Get-HerdrCoreCommand
                $arguments = $core.Arguments
                & $core.File @arguments events --json | ForEach-Object {
                    try {
                        $message = $json.DeserializeObject($_)
                        foreach ($completion in (Get-HerdrAgentAlert $terminals $message)) {
                            # A very fast first turn can precede the core's first
                            # foreground-process sample (about twice per second).
                            $target = $completion.Target
                            if (!$target.ForegroundId) {
                                Start-Sleep -Milliseconds 550
                                $raw = & $core.File @arguments get $target.Address 2>$null | Out-String
                                if ($LASTEXITCODE -eq 0 -and $raw) {
                                    $latest = $json.DeserializeObject($raw)
                                    if ($latest.created_ms -eq $target.Created -and $latest.pid -eq $target.ProcessId -and $latest.status.app -eq $target.Agent) {
                                        $target.ForegroundId = $latest.foreground.pid
                                        $target.ForegroundName = $latest.foreground.name
                                    }
                                }
                            }
                            if ($target.ForegroundName -ceq 'tmux: client' -and $target.Address.Contains('/')) {
                                $target.Instance = Get-PersistentInstance $core $target
                                if (!$target.Instance) { $completion.Target = $null }
                            }
                            Show-HerdrNotification $notifier $completion
                        }
                    } catch {
                        Write-Warning 'Could not process a Herdr notification event.'
                    }
                }
            } catch { Write-Warning $_.Exception.Message }
            Start-Sleep -Seconds 5
        }
    } finally { $mutex.Dispose() }
}

if ($MyInvocation.InvocationName -ne '.') {
    if ($Install) { Install-HerdrNotifications } else { Watch-HerdrAgents }
}
