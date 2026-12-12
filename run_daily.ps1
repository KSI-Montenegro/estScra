# Local equivalent of .github/workflows/daily-property-scrape.yml (the 07:17 UTC full run).
# Run by Windows Task Scheduler (see register_task.ps1). Safe to run by hand too.
# Every stage runs even if an earlier one fails (like the workflow's `if: always()`);
# the exit code is non-zero if any stage failed.
#
# -Test: tiny bounded run, everything stays local (state, caches, exports). NOTHING is uploaded to R2
#        and nothing is published, even though R2 credentials are loaded.
param([switch]$Test, [int]$Listings = 3)
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

# Windows differences from the Linux/WSL setup in LOCAL_SETUP.md
$env:PYTHONUTF8 = '1'                                   # repo reads/writes UTF-8 without explicit encodings
$env:PYTHONPATH = Join-Path $root 'windows_compat'      # fcntl.flock shim (native Windows has no fcntl)
$env:OMP_THREAD_LIMIT = '1'
$env:OPENBLAS_NUM_THREADS = '1'
foreach ($dir in @('C:\Program Files\Tesseract-OCR', "$env:LOCALAPPDATA\Programs\Tesseract-OCR")) {
    if (Test-Path (Join-Path $dir 'tesseract.exe')) { $env:PATH = "$dir;$env:PATH" }
}

# Load .env (KEY=VALUE, '#' comments, empty values ignored)
$envFile = Join-Path $root '.env'
if (Test-Path $envFile) {
    foreach ($line in Get-Content $envFile -Encoding UTF8) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$' -and $line -notmatch '^\s*#') {
            $val = $Matches[2].Trim('"').Trim("'")
            if ($val -ne '') { Set-Item -Path "Env:$($Matches[1])" -Value $val }
        }
    }
}
Remove-Item Env:AWS_PROFILE, Env:AWS_DEFAULT_PROFILE -ErrorAction SilentlyContinue

$py = Join-Path $root '.venv\Scripts\python.exe'
$logDir = Join-Path $root 'logs'
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("{0}-{1:yyyy-MM-dd}.log" -f $(if ($Test) { 'test' } else { 'run' }), (Get-Date))
# keep 90 days of full logs; logs\history.csv (one line per run) is kept forever
Get-ChildItem $logDir -Filter '*.log' | Where-Object LastWriteTime -lt (Get-Date).AddDays(-90) | Remove-Item -Force

function Log($msg) { ("[{0:yyyy-MM-dd HH:mm:ss}] {1}" -f (Get-Date), $msg) | Out-File -FilePath $log -Append -Encoding utf8 }

$failed = @()
$runStart = Get-Date
# Log the end of the run, append it to logs\history.csv, and exit (1 if any stage failed).
function Finish {
    if ($script:failed.Count -gt 0) { Log ("Finished with failed stages: " + ($script:failed -join ', ')) } else { Log 'Finished OK' }
    $end = Get-Date
    [pscustomobject]@{
        Started      = $runStart.ToString('yyyy-MM-dd HH:mm:ss')
        Finished     = $end.ToString('yyyy-MM-dd HH:mm:ss')
        Minutes      = [math]::Round(($end - $runStart).TotalMinutes, 1)
        Type         = $(if ($Test) { 'test' } else { 'daily' })
        Result       = $(if ($script:failed.Count -gt 0) { 'FAILED' } else { 'OK' })
        FailedStages = ($script:failed -join ' ')
        Log          = (Split-Path -Leaf $log)
    } | Export-Csv -Path (Join-Path $logDir 'history.csv') -Append -NoTypeInformation -Encoding UTF8
    if ($script:failed.Count -gt 0) { exit 1 } else { exit 0 }
}
function Stage($name, $pyArgs) {
    Log "=== $name ==="
    $cmd = "`"$py`" $pyArgs >> `"$log`" 2>&1"
    cmd.exe /c $cmd
    $code = $LASTEXITCODE
    Log "=== $name exit=$code ==="
    if ($code -ne 0) { $script:failed += $name }
}

$hasR2 = $env:R2_ACCESS_KEY_ID -and $env:R2_SECRET_ACCESS_KEY -and $env:R2_ENDPOINT_URL -and $env:R2_BUCKET_NAME -and $env:R2_PUBLIC_BASE_URL
$hasTess = [bool](Get-Command tesseract -ErrorAction SilentlyContinue)
# Is the Bright Data account usable (active, has credits, zones match .env)? If not, run without it tonight:
# Patuljak/Estitor/Oglasi still scrape directly, Realitica is skipped. Switch keys with the control app
# ("Change Bright Data key") or: python brightdata_setup.py --key NEW_KEY
$bdLines = @()
if ($env:BRIGHTDATA_API_KEY) {
    $bdLines =& cmd.exe /c "`"$py`" brightdata_setup.py --check --no-test 2>&1"
    $bdOk = ($LASTEXITCODE -eq 0)
    if (-not $bdOk) { Remove-Item Env:BRIGHTDATA_API_KEY }
}
$mode = if ($env:BRIGHTDATA_API_KEY) { 'auto' } else { 'direct' }
Log "Start (mode=$mode, R2 configured=$hasR2, tesseract=$hasTess, test=$($Test.IsPresent))"
# after Start, so the control app files these lines under this run
foreach ($l in @($bdLines)) { if ($l) { Log $l } }
if ($bdLines -and -not $bdOk) { Log 'BRIGHTDATA UNUSABLE: running without Bright Data tonight (direct requests only, Realitica skipped)' }

if ($Test) {
    foreach ($src in @('patuljak', 'estitor', 'oglasi', 'realitica')) {
        Stage "discover-$src" "daily_scraper\daily_scraper.py --mode $mode --sources $src --max-pages 1 --max-listings $Listings --max-api-requests 5 --max-runtime-seconds 120"
    }
    Stage 'contacts' "daily_scraper\contact_enrichment.py --collect --max-listings $Listings --max-reveals $Listings --max-api-requests 5 --max-runtime-seconds 240"
    Stage 'queue-photos' "daily_scraper\photo_queue.py"
    if ($hasTess) {
        # no --upload: images are downloaded/checked/cleaned into local caches only
        Stage 'photos-local' "daily_scraper\process_photos.py --execute --max-properties 2 --max-images 10 --max-clean-images 5 --max-image-api-requests 3 --max-runtime-seconds 600"
    }
    Log 'TEST MODE: no R2 upload, no publish.'
    Finish
}

# One discovery run per portal so a blocked portal can't abort the others (upstream crashes on an
# empty page). Realitica refuses direct requests, so it only runs when BRIGHTDATA_API_KEY is set.
# State is shared (and locked), so this is equivalent to a single --sources-less run.
foreach ($src in @('patuljak', 'estitor', 'oglasi', 'realitica')) {
    if ($src -eq 'realitica' -and -not $env:BRIGHTDATA_API_KEY) {
        Log 'SKIPPED discover-realitica: needs a working Bright Data key (see BRIGHTDATA line above)'
        continue
    }
    # Realitica sits behind an AWS WAF challenge, so every page goes through the Bright Data browser (~15 s/page)
    # Estitor is paced at 1.5 s/request (it rate-limits at 0.7 s), so its 300 ads need ~10 minutes.
    $secs = if ($src -eq 'realitica') { 1200 } elseif ($src -eq 'estitor') { 700 } else { 400 }
    Stage "discover-$src" "daily_scraper\daily_scraper.py --mode $mode --sources $src --max-pages 10 --max-listings 300 --max-api-requests 100 --max-runtime-seconds $secs"
}
Stage 'contacts' "daily_scraper\contact_enrichment.py --collect --max-listings 300"
Stage 'queue-photos' "daily_scraper\photo_queue.py"

if ($hasR2) {
    $r2Lines = & cmd.exe /c "`"$py`" r2_check.py 2>&1"
    $r2Ok = ($LASTEXITCODE -eq 0)
    foreach ($l in $r2Lines) { Log $l }
    if (-not $r2Ok) {
        $script:failed += 'r2-keys'
        Log 'SKIPPED prune-snapshots + photos + publish: R2 keys not usable (see R2 line above). Scraped data stays local and is published on the first night R2 works again.'
        Finish
    }
}

if ($hasR2 -and $hasTess) {
    # Free space before uploading: every publish adds a new ~0.1 GB snapshot under graden-imports/ and the
    # code refuses to write once the bucket passes 15 GB (8 GB until 2026-12-01, 10 GB until 2026-12-03).
    # Deletes only old feed snapshot folders; keeps live + 3 newest + referenced snapshots. Never touches ad photos.
    # Re-enabled 2026-12-03 with the owner's OK (was paused 2026-11-30).
    # Ads the owner confirmed sold/rented (GRADEN CRM list, see daily_scraper\owner_removed.py) are dropped from
    # every feed automatically; their photos are deleted only by hand: daily_scraper\delete_owner_removed.py --apply
    Stage 'prune-snapshots' "prune_snapshots.py --apply"
    # The run starts 11:00 and must be done by 20:00: photos get all the time left until 19:30 (they overrun
    # their limit by ~5 min, publish takes ~10 min), at least 10 minutes on a late start. The count caps are
    # high so time is the limit; Bright Data image requests stay capped at 100.
    $photoSecs = [math]::Max(600, [int]((Get-Date -Hour 19 -Minute 30 -Second 0) - (Get-Date)).TotalSeconds)
    Log "Photo time budget: $photoSecs s (until 19:30)"
    Stage 'photos' "daily_scraper\process_photos.py --execute --upload --max-properties 400 --max-images 4000 --max-clean-images 4000 --max-runtime-seconds $photoSecs --max-image-api-requests 100"
    Stage 'publish' "daily_scraper\contact_enrichment.py --publish"
} else {
    Log "SKIPPED photos + publish: needs R2_* values in .env and Tesseract installed (R2 ok=$hasR2, tesseract ok=$hasTess)"
}

Finish
