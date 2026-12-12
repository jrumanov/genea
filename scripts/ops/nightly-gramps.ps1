# Nightly Gramps Web -> tree repo snapshots (genea snapshot). Never merges anything.
# -Auto: started by the scheduled task. Runs at most once a day: skipped if an automatic run already
# finished successfully today (stamp file). Without -Auto (on demand) it always runs.
param([switch]$Auto)
$ErrorActionPreference = 'Continue'
$AutoStamp = 'D:\Foto DB\.genea\logs\nightly-gramps-last-auto.txt'
if ($Auto -and (Test-Path $AutoStamp) -and ((Get-Content $AutoStamp -Raw).Trim() -eq (Get-Date -Format yyyy-MM-dd))) {
    "$(Get-Date -Format s) nightly-gramps: automatic run already done today, skipped" | Add-Content 'D:\Foto DB\.genea\logs\nightly-gramps-auto-skips.log'
    exit 0
}
$GeneaRepo = 'C:\Users\jakub\orca\projects\genealogy-rag'
$Kb        = 'D:\Foto DB'
$TreeRepo  = 'D:\Foto DB\_family_trees\fam_tree_ged'
$Trees     = @('_family_trees/fam_tree_ged/latest_jrumanovsky.ged',
               '_family_trees/fam_tree_ged/latest_denisa.ged')
$PauseSec  = 15   # Gramps Web rate-limits logins (429)

New-Item -ItemType Directory -Force "$Kb\.genea\logs" | Out-Null
$Log = "$Kb\.genea\logs\nightly-gramps_$(Get-Date -Format yyyyMMdd).log"
function Log($m) { "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m" | Tee-Object -FilePath $Log -Append }

$failed = $false

# the tree repo must be on a clean, current main
Set-Location $TreeRepo
if ((git branch --show-current) -ne 'main') { git checkout main 2>&1 | Out-Null }
if (git status --porcelain) { Log 'ABORT: tree repo has uncommitted changes'; exit 1 }
git pull --ff-only 2>&1 | ForEach-Object { Log "git pull: $_" }
if ($LASTEXITCODE -ne 0) { Log 'ABORT: git pull failed'; exit 1 }

$open = gh pr list --state open --limit 100 --json title,files | ConvertFrom-Json

$first = $true
foreach ($ged in $Trees) {
    $name = Split-Path $ged -Leaf
    $pending = $open | Where-Object { $_.title -like 'Snapshot*' -and ($_.files.path -contains $ged.Substring('_family_trees/fam_tree_ged/'.Length)) }
    if ($pending) { Log "SKIP $name : snapshot PR still open ($($pending.title))"; continue }
    if (-not $first) { Start-Sleep -Seconds $PauseSec }
    $first = $false
    # a snapshot PR of the previous tree may have been merged meanwhile: snapshot needs a current main
    Set-Location $TreeRepo
    if ((git branch --show-current) -ne 'main') { git checkout -f main 2>&1 | Out-Null }
    git pull --ff-only 2>&1 | ForEach-Object { Log "git pull: $_" }
    if ($LASTEXITCODE -ne 0) { $failed = $true; Log "FAIL $name : git pull failed"; continue }
    Set-Location $GeneaRepo
    $out = uv run genea --kb $Kb snapshot $ged 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) { $failed = $true; Log "FAIL $name : $($out.Trim())" }
    else { Log "OK   $name : $($out.Trim())" }
    Set-Location $TreeRepo
    if ((git branch --show-current) -ne 'main') { git checkout -f main 2>&1 | Out-Null }
}
if ($failed) { exit 1 }   # a failed run leaves no stamp, so the next trigger retries
if ($Auto) { Get-Date -Format yyyy-MM-dd | Set-Content $AutoStamp }
