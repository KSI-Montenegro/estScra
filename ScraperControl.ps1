# Property Scraper control panel.
#  - Activate / Pause the daily 11:00-20:00 (Belgrade) Task Scheduler job.
#  - Shows every run from the local logs (logs\run-*.log, logs\test-*.log): result, each stage with what it did,
#    and the error text for failed stages. Older runs whose log was cleaned up come from logs\history.csv.
# Pausing only disables the scheduled job; a run already in progress is not stopped.
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$taskName = 'estScra Daily Scraper'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$logDir = Join-Path $root 'logs'
$script:runs = @()
$script:logStamp = ''

# ---------------------------------------------------------------- log parsing
function Get-StageDetail($name, $text) {
    function Last($pattern) { $m = [regex]::Matches($text, $pattern); if ($m.Count) { $m[$m.Count - 1].Groups } else { $null } }
    switch -Regex ($name) {
        '^discover' {
            $c = Last '"captured_listings": (\d+)'; $w = Last '"warnings": (\d+)'; $e = Last '"errors": (\d+)'
            if ($c) { return "captured $($c[1].Value) new listings, $($w[1].Value) warnings, $($e[1].Value) errors" }
        }
        '^contacts' {
            $k = Last '"listings_checked": (\d+)'; $t = Last '"total_listings": (\d+), "with_phone": (\d+)'
            if ($t) { return ("checked $(if ($k) { $k[1].Value } else { '?' }) listings; total $($t[1].Value), with phone $($t[2].Value)") }
        }
        '^queue-photos' {
            $q = Last '"photo_properties": (\d+), "pending_properties": (\d+)'
            if ($q) { return "$($q[2].Value) of $($q[1].Value) properties waiting for photo processing" }
        }
        '^prune' {
            $d = Last 'delete: (\d+) folders, (\d+) files, ([\d.]+) GB'
            if ($d) { return "removed $($d[1].Value) old snapshots ($($d[3].Value) GB)" }
        }
        '^photos' {
            $p = Last '"images_processed": (\d+)'; $cl = Last '"cleaned": (\d+)'; $r = Last '"ready_images": (\d+), "held_images": (\d+)'
            if ($p) { return ("processed $($p[1].Value) images, cleaned $(if ($cl) { $cl[1].Value } else { 0 }), ready $(if ($r) { $r[1].Value } else { '?' }), held $(if ($r) { $r[2].Value } else { '?' })") }
        }
        '^publish' {
            $t = Last '"total_listings": (\d+), "with_phone": (\d+)'
            if ($t) { return "published feed: $($t[1].Value) listings, $($t[2].Value) with phone" }
        }
    }
    return ''
}

function Get-ErrorText($lines) {
    $hit = @($lines | Where-Object { $_ -match '(Error|Exception|Failure|STOP:|error:|Traceback)' -and $_ -notmatch '^\s*File "' })
    if ($hit.Count) { return $hit[-1].Trim() }
    $plain = @($lines | Where-Object { $_.Trim() -and $_ -notmatch '^\{"event"' })
    if ($plain.Count) { return $plain[-1].Trim() }
    return 'failed (no message)'
}

# One-line text for a step: what it did, or the error if it failed.
function Get-StageSummary($s) {
    $text = $s.Lines -join "`n"
    $did = Get-StageDetail $s.Name $text
    if ($null -eq $s.Exit -or $s.Exit -eq 0) { return $did }
    if ($did) {
        # step finished but reported problems (e.g. discovery exit 2 = completed_with_errors)
        $st = [regex]::Matches($text, '"status": "([^"]+)"'); $lim = [regex]::Matches($text, '"limits_reached": \[([^\]]*)\]')
        $extra = @()
        if ($st.Count) { $extra += $st[$st.Count - 1].Groups[1].Value }
        if ($lim.Count -and $lim[$lim.Count - 1].Groups[1].Value) { $extra += 'limit: ' + ($lim[$lim.Count - 1].Groups[1].Value -replace '"', '') }
        if ($text -match '"code": "no_listings_captured"') { $extra += 'no new listings captured' }
        return "$did  [" + ($extra -join '; ') + ']'
    }
    return Get-ErrorText $s.Lines
}

function Read-Runs {
    $result = @()
    $files = Get-ChildItem $logDir -Filter '*.log' -ErrorAction SilentlyContinue | Sort-Object Name
    foreach ($f in $files) {
        $run = $null; $stage = $null
        foreach ($line in [System.IO.File]::ReadAllLines($f.FullName, [System.Text.Encoding]::UTF8)) {
            $l = $line.TrimStart([char]0xFEFF)
            if ($l -match '^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)$') {
                $ts = [datetime]::ParseExact($Matches[1], 'yyyy-MM-dd HH:mm:ss', $null); $msg = $Matches[2]
                if ($msg -like 'Start (*') {
                    $run = [pscustomobject]@{ Start = $ts; End = $null; File = $f.FullName
                        Type = $(if ($f.Name -like 'test-*') { 'test' } else { 'daily' }); Result = 'Incomplete'
                        Failed = ''; Notes = New-Object System.Collections.ArrayList; Stages = New-Object System.Collections.ArrayList; Settings = $msg }
                    $result += $run; $stage = $null; continue
                }
                if (-not $run) { continue }
                if ($msg -match '^=== (\S+) exit=(-?\d+) ===$') {
                    if ($stage -and $stage.Name -eq $Matches[1]) { $stage.End = $ts; $stage.Exit = [int]$Matches[2] }
                    $stage = $null; continue
                }
                if ($msg -match '^=== (\S+) ===$') {
                    $stage = [pscustomobject]@{ Name = $Matches[1]; Start = $ts; End = $null; Exit = $null; Lines = New-Object System.Collections.ArrayList }
                    [void]$run.Stages.Add($stage); continue
                }
                if ($msg -like 'Finished OK*') { $run.End = $ts; $run.Result = 'OK'; continue }
                if ($msg -match '^Finished with failed stages: (.*)$') { $run.End = $ts; $run.Result = 'FAILED'; $run.Failed = $Matches[1]; continue }
                [void]$run.Notes.Add($msg); continue
            }
            if ($stage) { [void]$stage.Lines.Add($l) }
        }
    }
    # runs whose full log was already cleaned up: summary line from history.csv
    $hist = Join-Path $logDir 'history.csv'
    if (Test-Path $hist) {
        $have = @{}; foreach ($r in $result) { $have[$r.Start.ToString('yyyy-MM-dd HH:mm')] = 1 }
        foreach ($h in Import-Csv $hist) {
            $s = [datetime]::ParseExact($h.Started, 'yyyy-MM-dd HH:mm:ss', $null)
            if ($have.ContainsKey($s.ToString('yyyy-MM-dd HH:mm'))) { continue }
            $result += [pscustomobject]@{ Start = $s; End = [datetime]::ParseExact($h.Finished, 'yyyy-MM-dd HH:mm:ss', $null)
                File = $null; Type = $h.Type; Result = $h.Result; Failed = $h.FailedStages; Notes = @('(full log no longer kept)')
                Stages = @(); Settings = '' }
        }
    }
    return @($result | Sort-Object Start -Descending)
}

function Fmt-Duration($a, $b) {
    if (-not $a -or -not $b) { return '' }
    $t = $b - $a
    if ($t.TotalHours -ge 1) { return '{0}h {1:00}m' -f [int][math]::Floor($t.TotalHours), $t.Minutes }
    return '{0}m {1:00}s' -f [int][math]::Floor($t.TotalMinutes), $t.Seconds
}

# ---------------------------------------------------------------- UI
$form = New-Object System.Windows.Forms.Form
$form.Text = 'Property Scraper'
$form.ClientSize = New-Object System.Drawing.Size(860, 700)
$form.MinimumSize = New-Object System.Drawing.Size(760, 600)
$form.StartPosition = 'CenterScreen'
$form.Font = New-Object System.Drawing.Font('Segoe UI', 9.5)

$status = New-Object System.Windows.Forms.Label
$status.Location = '16,10'; $status.Size = '420,38'
$status.Font = New-Object System.Drawing.Font('Segoe UI', 18, [System.Drawing.FontStyle]::Bold)
$form.Controls.Add($status)

$info = New-Object System.Windows.Forms.Label
$info.Location = '18,50'; $info.Size = '420,60'
$form.Controls.Add($info)

function New-Button($text, $x, $y, $w, $h) {
    $b = New-Object System.Windows.Forms.Button
    $b.Text = $text; $b.Location = "$x,$y"; $b.Size = "$w,$h"; $b.Anchor = 'Top,Right'
    $form.Controls.Add($b); return $b
}
$btnOn = New-Button 'Activate' 484 12 175 44
$btnOff = New-Button 'Pause' 669 12 175 44
$btnRefresh = New-Button 'Refresh' 484 66 110 30
$btnLog = New-Button 'Open full log' 604 66 120 30
$btnFolder = New-Button 'Logs folder' 734 66 110 30
$btnBd = New-Button 'Change Bright Data key' 484 106 175 32
$btnR2 = New-Button 'Change R2 keys' 669 106 175 32

# Bright Data / R2 health, as reported by the newest run's checks (BRIGHTDATA ... / R2 ... lines)
$conn = New-Object System.Windows.Forms.Label
$conn.Location = '18,112'; $conn.Size = '460,36'
$form.Controls.Add($conn)

$py = Join-Path $root '.venv\Scripts\python.exe'
$envFile = Join-Path $root '.env'

# Replace KEY=value lines in .env (append if missing); other lines are kept. Values are never displayed.
function Set-EnvValues([hashtable]$pairs) {
    $lines = if (Test-Path $envFile) { [System.Collections.ArrayList]@(Get-Content $envFile -Encoding UTF8) } else { New-Object System.Collections.ArrayList }
    $done = @{}
    for ($i = 0; $i -lt $lines.Count; $i++) {
        if ($lines[$i] -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=' -and $pairs.ContainsKey($Matches[1]) -and $lines[$i] -notmatch '^\s*#') {
            $lines[$i] = "$($Matches[1])=$($pairs[$Matches[1]])"; $done[$Matches[1]] = 1
        }
    }
    foreach ($k in $pairs.Keys) { if (-not $done.ContainsKey($k)) { [void]$lines.Add("$k=$($pairs[$k])") } }
    [System.IO.File]::WriteAllLines($envFile, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
}

function Run-Py([string[]]$pyArgs) {
    $form.Cursor = 'WaitCursor'
    try {
        $out = & $py @pyArgs 2>&1 | ForEach-Object { "$_" }
        return [pscustomobject]@{ Ok = ($LASTEXITCODE -eq 0); Text = ($out -join "`r`n") }
    } finally { $form.Cursor = 'Default' }
}

function Ask($title, $prompt) {
    Add-Type -AssemblyName Microsoft.VisualBasic
    return [Microsoft.VisualBasic.Interaction]::InputBox($prompt, $title, '').Trim()
}

function Refresh-Connections {
    $newest = $script:runs | Where-Object { $_.Type -eq 'daily' -and $_.Notes } | Select-Object -First 1
    $bd = 'not checked yet'; $r2 = 'not checked yet'; $bad = $false
    if ($newest) {
        $b = @($newest.Notes | Where-Object { $_ -like 'BRIGHTDATA ERROR*' -or $_ -like 'BRIGHTDATA account*' })
        # run_daily.ps1 tries the main account, then the fallback: the last 'using'/'UNUSABLE' line says which one ran
        $u = @($newest.Notes | Where-Object { $_ -like 'BRIGHTDATA using *' -or $_ -like 'BRIGHTDATA UNUSABLE*' })
        $e = @($b | Where-Object { $_ -like 'BRIGHTDATA ERROR*' })
        if ($u.Count -and $u[-1] -like 'BRIGHTDATA using fallback*') { $bd = 'OK - using the FALLBACK account (main account not usable)' }
        elseif ($u.Count -and $u[-1] -like 'BRIGHTDATA using main*') { $bd = 'OK' }
        elseif ($u.Count -and $e.Count) { $bd = 'NOT USABLE - ' + ($e[0] -replace '^BRIGHTDATA ERROR ', '' -replace ' - usually', ', usually' -replace '\. Top up.*$', ''); $bad = $true }
        elseif ($b.Count) {
            if ($b[0] -like 'BRIGHTDATA ERROR*') { $bd = 'NOT USABLE - ' + ($b[0] -replace '^BRIGHTDATA ERROR ', '' -replace ' - usually', ', usually' -replace '\. Top up.*$', ''); $bad = $true }
            else { $bd = 'OK' }
        }
        $r = @($newest.Notes | Where-Object { $_ -like 'R2 *' })
        if ($r.Count) {
            if ($r[0] -like 'R2 OK*') { $r2 = 'OK' } else { $r2 = 'NOT USABLE - ' + ($r[0] -replace '^R2 ERROR ', '' -replace ' - the R2 API.*$', ''); $bad = $true }
        }
    }
    $conn.Text = "Bright Data: $bd`nR2 storage: $r2"
    $conn.ForeColor = $(if ($bad) { $red } else { [System.Drawing.SystemColors]::ControlText })
}

$lblRuns = New-Object System.Windows.Forms.Label
$lblRuns.Text = 'Runs (newest first)'; $lblRuns.Location = '16,152'; $lblRuns.AutoSize = $true
$form.Controls.Add($lblRuns)

$runsView = New-Object System.Windows.Forms.ListView
$runsView.View = 'Details'; $runsView.FullRowSelect = $true; $runsView.HideSelection = $false; $runsView.MultiSelect = $false
$runsView.Location = '16,172'; $runsView.Size = '828,170'; $runsView.Anchor = 'Top,Left,Right'
[void]$runsView.Columns.Add('Started', 140)
[void]$runsView.Columns.Add('Type', 55)
[void]$runsView.Columns.Add('Result', 90)
[void]$runsView.Columns.Add('Duration', 75)
[void]$runsView.Columns.Add('Failed stages / notes', 450)
$form.Controls.Add($runsView)

$lblStages = New-Object System.Windows.Forms.Label
$lblStages.Text = 'Steps of the selected run'; $lblStages.Location = '16,350'; $lblStages.AutoSize = $true
$form.Controls.Add($lblStages)

$stagesView = New-Object System.Windows.Forms.ListView
$stagesView.View = 'Details'; $stagesView.FullRowSelect = $true; $stagesView.HideSelection = $false; $stagesView.MultiSelect = $false
$stagesView.Location = '16,370'; $stagesView.Size = '828,175'; $stagesView.Anchor = 'Top,Left,Right'
[void]$stagesView.Columns.Add('Step', 150)
[void]$stagesView.Columns.Add('Result', 75)
[void]$stagesView.Columns.Add('Duration', 75)
[void]$stagesView.Columns.Add('What it did / error', 505)
$form.Controls.Add($stagesView)

$details = New-Object System.Windows.Forms.TextBox
$details.Multiline = $true; $details.ReadOnly = $true; $details.ScrollBars = 'Both'; $details.WordWrap = $false
$details.Font = New-Object System.Drawing.Font('Consolas', 9)
$details.BackColor = [System.Drawing.Color]::White
$details.Location = '16,553'; $details.Size = '828,135'; $details.Anchor = 'Top,Bottom,Left,Right'
$form.Controls.Add($details)

$green = [System.Drawing.Color]::SeaGreen; $red = [System.Drawing.Color]::Firebrick
$gray = [System.Drawing.Color]::Gray; $orange = [System.Drawing.Color]::DarkOrange

function Refresh-Status {
    $t = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if (-not $t) {
        $status.Text = 'Task missing'; $status.ForeColor = $red
        $info.Text = 'Run register_task.ps1 first.'; $btnOn.Enabled = $false; $btnOff.Enabled = $false; return
    }
    $i = $t | Get-ScheduledTaskInfo
    $isOn = $t.State -ne 'Disabled'; $running = $t.State -eq 'Running'
    if ($isOn) { $status.Text = $(if ($running) { 'ACTIVE - running now' } else { 'ACTIVE' }); $status.ForeColor = $green }
    else { $status.Text = $(if ($running) { 'PAUSED - finishing a run' } else { 'PAUSED' }); $status.ForeColor = $orange }
    $next = if ($isOn -and $i.NextRunTime -gt (Get-Date).AddYears(-1)) { $i.NextRunTime.ToString('ddd dd MMM, HH:mm') } else { '-' }
    $last = if ($i.LastRunTime -gt (Get-Date).AddYears(-1)) { $i.LastRunTime.ToString('ddd dd MMM, HH:mm') + $(if ($i.LastTaskResult -eq 0) { ' (OK)' } elseif ($i.LastTaskResult -eq 267009) { ' (running)' } else { ' (some steps failed)' }) } else { 'never' }
    $info.Text = "Schedule: every day 11:00, done by 20:00 (Belgrade)`nNext run: $next`nLast scheduled run: $last"
    $btnOn.Enabled = -not $isOn; $btnOff.Enabled = $isOn
}

function Show-Stages($run) {
    $stagesView.BeginUpdate(); $stagesView.Items.Clear()
    foreach ($s in $run.Stages) {
        $res = if ($null -eq $s.Exit) { 'running' } elseif ($s.Exit -eq 0) { 'OK' } else { "FAILED ($($s.Exit))" }
        $what = Get-StageSummary $s
        $it = New-Object System.Windows.Forms.ListViewItem($s.Name)
        [void]$it.SubItems.Add($res); [void]$it.SubItems.Add((Fmt-Duration $s.Start $s.End)); [void]$it.SubItems.Add($what)
        $it.ForeColor = $(if ($res -eq 'OK') { $green } elseif ($res -eq 'running') { $orange } else { $red })
        $it.Tag = $s
        [void]$stagesView.Items.Add($it)
    }
    foreach ($n in $run.Notes) {
        if ($n -like 'BRIGHTDATA ERROR*' -or $n -like 'R2 ERROR*' -or $n -like 'BRIGHTDATA UNUSABLE*') {
            $it = New-Object System.Windows.Forms.ListViewItem($(if ($n -like 'R2*') { 'R2 storage' } else { 'Bright Data' }))
            [void]$it.SubItems.Add('PROBLEM'); [void]$it.SubItems.Add(''); [void]$it.SubItems.Add(($n -replace '^(BRIGHTDATA|R2) (ERROR )?', ''))
            $it.ForeColor = $red; [void]$stagesView.Items.Add($it); continue
        }
        if ($n -like 'SKIPPED*' -or $n -like 'TEST MODE*') {
            $it = New-Object System.Windows.Forms.ListViewItem(($n -split '[ :]')[1])
            if ($n -like 'TEST MODE*') { $it.Text = 'test mode' }
            [void]$it.SubItems.Add('skipped'); [void]$it.SubItems.Add(''); [void]$it.SubItems.Add($n)
            $it.ForeColor = $gray; [void]$stagesView.Items.Add($it)
        }
    }
    $stagesView.EndUpdate()
    $txt = @("Run started $($run.Start.ToString('yyyy-MM-dd HH:mm:ss'))   type: $($run.Type)   result: $($run.Result)")
    if ($run.Settings) { $txt += $run.Settings }
    if ($run.File) { $txt += "Log file: $($run.File)" }
    foreach ($s in $run.Stages) { if ($s.Exit -and $s.Exit -ne 0) { $txt += ''; $txt += "--- $($s.Name) failed (exit $($s.Exit)): $(Get-StageSummary $s)" } }
    foreach ($n in $run.Notes) { $txt += $n }
    $txt += ''; $txt += 'Click a step above to see its log output.'
    $details.Text = $txt -join "`r`n"
}

function Refresh-Runs([switch]$Force) {
    $files = Get-ChildItem $logDir -Filter '*.*' -ErrorAction SilentlyContinue
    $stamp = ($files | ForEach-Object { "$($_.Name):$($_.Length):$($_.LastWriteTime.Ticks)" }) -join '|'
    if (-not $Force -and $stamp -eq $script:logStamp) { return }
    $script:logStamp = $stamp
    $keep = if ($runsView.SelectedIndices.Count) { $runsView.SelectedIndices[0] } else { 0 }
    $script:runs = Read-Runs
    $runsView.BeginUpdate(); $runsView.Items.Clear()
    foreach ($r in $script:runs) {
        $it = New-Object System.Windows.Forms.ListViewItem($r.Start.ToString('ddd dd MMM  HH:mm'))
        [void]$it.SubItems.Add($r.Type)
        $res = if ($r.Result -eq 'Incomplete' -and $r -eq $script:runs[0] -and ((Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue).State -eq 'Running')) { 'Running' } else { $r.Result }
        [void]$it.SubItems.Add($res)
        [void]$it.SubItems.Add((Fmt-Duration $r.Start $r.End))
        $notes = if ($r.Failed) { $r.Failed } else { (@($r.Notes | Where-Object { $_ -like 'SKIPPED*' }) | ForEach-Object { ($_ -split ':')[0] }) -join '; ' }
        [void]$it.SubItems.Add($notes)
        $it.ForeColor = $(switch ($res) { 'OK' { $green } 'FAILED' { $red } 'Running' { $orange } default { $gray } })
        [void]$runsView.Items.Add($it)
    }
    $runsView.EndUpdate()
    Refresh-Connections
    if ($runsView.Items.Count) {
        $idx = [math]::Min($keep, $runsView.Items.Count - 1)
        $runsView.Items[$idx].Selected = $true; $runsView.Items[$idx].Focused = $true
        Show-Stages $script:runs[$idx]
    } else {
        $stagesView.Items.Clear(); $details.Text = "No runs logged yet in $logDir"
    }
}

$runsView.Add_SelectedIndexChanged({ if ($runsView.SelectedIndices.Count) { Show-Stages $script:runs[$runsView.SelectedIndices[0]] } })
$stagesView.Add_SelectedIndexChanged({
    if (-not $stagesView.SelectedItems.Count) { return }
    $s = $stagesView.SelectedItems[0].Tag
    if (-not $s) { $details.Text = $stagesView.SelectedItems[0].SubItems[3].Text; return }
    # collapse the per-property progress spam, keep everything else
    $lines = @($s.Lines | Where-Object { $_ -notmatch '^\{"event": "property_photos_processed"' })
    $spam = $s.Lines.Count - $lines.Count
    $tail = if ($lines.Count -gt 300) { @("... ($($lines.Count - 300) earlier lines, see full log) ...") + $lines[-300..-1] } else { $lines }
    $head = "=== $($s.Name)   $($s.Start.ToString('HH:mm:ss')) - $(if ($s.End) { $s.End.ToString('HH:mm:ss') } else { 'running' })   exit=$($s.Exit)"
    if ($spam) { $head += "   ($spam photo progress lines hidden)" }
    $details.Text = (@($head, '') + $tail) -join "`r`n"
    $details.SelectionStart = $details.Text.Length; $details.ScrollToCaret()
})
$btnOn.Add_Click({
    try { Enable-ScheduledTask -TaskName $taskName -ErrorAction Stop | Out-Null }
    catch { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Could not activate') | Out-Null }
    Refresh-Status
})
$btnOff.Add_Click({
    try { Disable-ScheduledTask -TaskName $taskName -ErrorAction Stop | Out-Null }
    catch { [System.Windows.Forms.MessageBox]::Show($_.Exception.Message, 'Could not pause') | Out-Null }
    Refresh-Status
})
$btnRefresh.Add_Click({ Refresh-Status; Refresh-Runs -Force })
$btnLog.Add_Click({
    $r = if ($runsView.SelectedIndices.Count) { $script:runs[$runsView.SelectedIndices[0]] } else { $null }
    if ($r -and $r.File -and (Test-Path $r.File)) { Start-Process notepad.exe $r.File }
    else { [System.Windows.Forms.MessageBox]::Show('No log file for this run.', 'Property Scraper') | Out-Null }
})
$btnFolder.Add_Click({ New-Item -ItemType Directory -Force $logDir | Out-Null; Start-Process explorer.exe $logDir })
$btnBd.Add_Click({
    $key = Ask 'Change Bright Data key' ("Paste the new Bright Data API key.`n`nIt is tested first (creates the two zones the scraper needs if the account has none, then makes one test request) and saved to .env only if it works.`n`nLeave empty to just re-check the current key.")
    $res = if ($key) { Run-Py @('brightdata_setup.py', '--key', $key) } else { Run-Py @('brightdata_setup.py', '--check') }
    $title = if ($res.Ok) { 'Bright Data OK' } else { 'Bright Data NOT usable' }
    $msg = $res.Text + $(if (-not $res.Ok -and $key) { "`r`n`r`nNothing was saved; the scraper keeps the previous key." } else { '' })
    [System.Windows.Forms.MessageBox]::Show($msg, $title) | Out-Null
})
$btnR2.Add_Click({
    $id = Ask 'Change R2 keys (1 of 2)' "Cloudflare R2 API token: paste the Access Key ID.`n(Cloudflare > R2 > Manage API tokens; permission Object Read & Write on graden-property-photos)"
    if (-not $id) { $res = Run-Py @('r2_check.py'); [System.Windows.Forms.MessageBox]::Show($res.Text, 'R2 check') | Out-Null; return }
    $secret = Ask 'Change R2 keys (2 of 2)' 'Paste the Secret Access Key.'
    if (-not $secret) { return }
    # test the new pair before saving: r2_check.py prefers values already in the environment over .env
    $old = @{ id = $env:R2_ACCESS_KEY_ID; secret = $env:R2_SECRET_ACCESS_KEY }
    $env:R2_ACCESS_KEY_ID = $id; $env:R2_SECRET_ACCESS_KEY = $secret
    try { $res = Run-Py @('r2_check.py') } finally { $env:R2_ACCESS_KEY_ID = $old.id; $env:R2_SECRET_ACCESS_KEY = $old.secret }
    if ($res.Ok) { Set-EnvValues @{ R2_ACCESS_KEY_ID = $id; R2_SECRET_ACCESS_KEY = $secret }; $res.Text += "`r`n`r`nSaved to .env. Tonight's run will upload and publish again." }
    else { $res.Text += "`r`n`r`nNothing was saved." }
    [System.Windows.Forms.MessageBox]::Show($res.Text, $(if ($res.Ok) { 'R2 OK' } else { 'R2 NOT usable' })) | Out-Null
})

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 10000
$timer.Add_Tick({ Refresh-Status; Refresh-Runs })
$timer.Start()

Refresh-Status
Refresh-Runs -Force
[void]$form.ShowDialog()
