param([switch]$Dry, [switch]$NoOpen, [switch]$Auto)   # -NoOpen: do not open the log in Notepad at the end
# -Auto: started by the scheduled task. Runs at most once a day: it is skipped if an automatic run already
# finished successfully today (stamp file below). Without -Auto (on demand) it always runs.
$autoStamp = "C:\Scripts\logs\last-auto-run.txt"
if ($Auto -and -not $Dry -and (Test-Path $autoStamp) -and ((Get-Content $autoStamp -Raw).Trim() -eq (Get-Date -Format yyyy-MM-dd))) {
    "$(Get-Date -Format s) pi-sync: automatic run already done today, skipped" | Add-Content "C:\Scripts\logs\pi-sync-auto-skips.log"
    exit 0
}
$log ="C:\Scripts\logs\pi-sync-$(Get-Date -Format yyyyMMdd-HHmm).log"
$hostName = "v0yag3r.local"

# Step 1: write the dates from the filenames into the JPEGs, so the sync below carries them to the Pi and Immich.
# A failure here is logged and reflected in the exit code, but never stops the sync.
$repo        = "C:\Users\jakub\orca\projects\genealogy-rag"
$datesScript = Join-Path $repo "scripts\dates_from_filenames.py"
$datesRc     = $null
$datesKeep   = @()
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv -and (Test-Path "$env:USERPROFILE\.local\bin\uv.exe")) { $uv = "$env:USERPROFILE\.local\bin\uv.exe" }
if ($uv -and (Test-Path $datesScript)) {
    "== $(Get-Date -Format s) dates_from_filenames$(if ($Dry) { ' (dry run)' })" | Tee-Object -FilePath $log
    $dArgs = @("run", "--project", $repo, "python", $datesScript)
    if ($Dry) { $dArgs += "--dry-run" }
    Push-Location "C:\Scripts\logs"   # the script writes its own full log (dates_from_filenames_*.log) into the current folder
    try { $datesOut = @(& $uv @dArgs 2>&1 | ForEach-Object { "$_" }); $datesRc = $LASTEXITCODE } finally { Pop-Location }
    # Keep only the lines that say what happened; the full output is in the script's own log.
    $datesKeep = @($datesOut | Where-Object { $_ -match ' (ERROR|WARNING) | updated | would update ' })
    $datesKeep | Tee-Object -FilePath $log -Append
    "dates_from_filenames exit $datesRc" | Tee-Object -FilePath $log -Append
} else {
    "WARNING: dates_from_filenames skipped (uv or $datesScript not found)" | Tee-Object -FilePath $log
    $datesRc = 1
}
$tailscaleIp = "100.76.41.110"   # v0yag3r on the tailnet (stable)

# Windows resolves .local (mDNS); the WSL distro cannot, so resolve here and pass the IP in.
# Right after logon or wake the network may not be up yet: retry for up to ~10 minutes.
$ip = $null
for ($try = 1; $try -le 20 -and -not $ip; $try++) {
    try {
        # The name can resolve to several addresses (some stale): use the first that accepts SSH.
        $cands = @()
        try {
            $cands = @([System.Net.Dns]::GetHostAddresses($hostName) |
                Where-Object { $_.AddressFamily -eq 'InterNetwork' } | ForEach-Object { $_.IPAddressToString })
        } catch { }   # away from home .local does not resolve: fall through to Tailscale
        $cands += $tailscaleIp   # last resort: works from anywhere while Tailscale is connected
        foreach ($c in $cands) {
            $tcp = New-Object System.Net.Sockets.TcpClient
            try {
                $iar = $tcp.BeginConnect($c, 22, $null, $null)
                if ($iar.AsyncWaitHandle.WaitOne(3000) -and $tcp.Connected) { $ip = $c; break }
            } catch { } finally { $tcp.Close() }
        }
        if (-not $ip -and $cands.Count -gt 0) { "No SSH on any of: $($cands -join ', ') (try $try)" | Tee-Object -FilePath $log -Append }
    } catch { $ip = $null }
    if (-not $ip) { Start-Sleep -Seconds 30 }
}
if (-not $ip) {
    "ABORT: cannot resolve $hostName after 10 minutes (Pi off or not on the network?)" | Tee-Object -FilePath $log -Append
    if (-not $NoOpen) { Start-Process notepad.exe -ArgumentList "`"$log`"" }
    exit 2
}
"Pi $hostName = $ip" | Tee-Object -FilePath $log -Append

$wslArgs = @("-d", "Alpine", "-e", "/bin/sh", "/mnt/c/Scripts/pi-sync.sh", $ip)
if ($Dry) { $wslArgs += "dry" }
& wsl @wslArgs *>&1 | Tee-Object -FilePath $log -Append
$rc = $LASTEXITCODE

# After a successful (non-dry) sync, ask Immich to rescan the external library.
$libraryId = "bd81a87f-830d-4dbb-9960-72cbad6123d6"
$keyFile   = "C:\Scripts\immich.key"      # API key with library.update permission only
if ($rc -eq 0 -and -not $Dry) {
    if (Test-Path $keyFile) {
        try {
            Invoke-RestMethod -Method Post -Uri "http://${ip}:2283/api/libraries/$libraryId/scan" `
                -Headers @{ "x-api-key" = (Get-Content $keyFile -Raw).Trim() } -TimeoutSec 30 | Out-Null
            "Immich library scan triggered" | Tee-Object -FilePath $log -Append
        } catch {
            "WARNING: Immich scan trigger FAILED: $($_.Exception.Message)" | Tee-Object -FilePath $log -Append
            $rc = 3
        }
    } else {
        "No $keyFile, skipping Immich scan" | Tee-Object -FilePath $log -Append
    }
}

# Ask Immich to re-read the metadata of the files rsync changed tonight (a scan alone can leave old dates).
$idsFile = "C:\Scripts\logs\changed-asset-ids.txt"
if ($rc -eq 0 -and -not $Dry -and (Test-Path $keyFile) -and (Test-Path $idsFile)) {
    $ids = @(Get-Content $idsFile | Where-Object { $_ -match '^[0-9a-f\-]{36}$' })
    if ($ids.Count -gt 0) {
        try {
            # The library scan just started; Immich rejects the refresh (400) while it is still importing, so wait first and retry.
            Start-Sleep -Seconds 90
            for ($i = 0; $i -lt $ids.Count; $i += 200) {
                $chunk = @($ids[$i..([Math]::Min($i + 199, $ids.Count - 1))])
                $body = @{ assetIds = $chunk; name = "refresh-metadata" } | ConvertTo-Json -Compress
                foreach ($try in 1..4) {
                    try {
                        Invoke-RestMethod -Method Post -Uri "http://${ip}:2283/api/assets/jobs" `
                            -Headers @{ "x-api-key" = (Get-Content $keyFile -Raw).Trim() } `
                            -ContentType "application/json" -Body $body -TimeoutSec 60 | Out-Null
                        break
                    } catch {
                        if ($try -eq 4) { throw }
                        Start-Sleep -Seconds 60
                    }
                }
            }
            "Immich metadata refresh requested for $($ids.Count) assets" | Tee-Object -FilePath $log -Append
        } catch {
            "WARNING: Immich metadata refresh FAILED: $($_.Exception.Message)" | Tee-Object -FilePath $log -Append
            $rc = 3
        }
    }
}
if ($rc -eq 0 -and $datesRc) { $rc = 3 }   # the sync worked but the dates step did not

# Summary of what changed in this run, appended to the log, then the log is opened.
$changedFile = "C:\Scripts\logs\changed-files.txt"
$changed = @()
if (-not $Dry -and (Test-Path $changedFile)) { $changed = @(Get-Content $changedFile -Encoding UTF8 | Where-Object { $_ }) }
$datesUpdated = @($datesKeep | Where-Object { $_ -match ' INFO (updated|would update) .* -> ' })   # one line per file: "updated OLD -> NEW: path"
$cap = 200
$summary = @("", "================ WHAT CHANGED ================")
$summary += "Dates from filenames: $($datesUpdated.Count) file(s) $(if ($Dry) { 'would be ' })updated (exit $datesRc)"
$summary += $datesUpdated | Select-Object -First $cap
if ($datesUpdated.Count -gt $cap) { $summary += "... and $($datesUpdated.Count - $cap) more (see the dates_from_filenames_*.log in C:\Scripts\logs)" }
$datesProblems = @($datesKeep | Where-Object { $_ -match ' (ERROR|WARNING) ' })
if ($datesProblems.Count) { $summary += "Problems in the dates step: $($datesProblems.Count) (listed above)" }
if ($Dry) {
    $summary += "Files copied to the Pi: not listed in a dry run"
} else {
    $summary += "Files copied to the Pi: $($changed.Count)"
    $summary += $changed | Select-Object -First $cap | ForEach-Object { "  $_" }
    if ($changed.Count -gt $cap) { $summary += "  ... and $($changed.Count - $cap) more (full list: $changedFile)" }
}
$summary += "Exit code: $rc$(if ($rc -eq 3) { ' (a step failed, see WARNING/ERROR lines above)' })"
$summary | Tee-Object -FilePath $log -Append | Out-Null
if ($Auto -and -not $Dry -and $rc -eq 0) { Get-Date -Format yyyy-MM-dd | Set-Content $autoStamp }   # a failed run is retried at the next trigger
if (-not $NoOpen) { Start-Process notepad.exe -ArgumentList "`"$log`"" }
exit $rc
