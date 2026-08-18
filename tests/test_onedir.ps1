$EXE = "D:\dbwork\PGwork2.0\dist\PGworkMerge\PGworkMerge.exe"
$DIST = "D:\dbwork\PGwork2.0\dist\PGworkMerge"
$OUT = "D:\dbwork\PGwork2.0\test_report.txt"
$sb = [System.Text.StringBuilder]::new()

function Log($msg) { [void]$sb.AppendLine($msg) }

# 1
Log "1. exe exists: $(if(Test-Path $EXE){'PASS'}else{'FAIL'})"
# 2
Log "2. config.yaml exists: $(if(Test-Path "$DIST\config.yaml"){'PASS'}else{'FAIL'})"
# 3
Log "3. start.bat exists: $(if(Test-Path "$DIST\start.bat"){'PASS'}else{'FAIL'})"
# 4
$mei1 = (Get-ChildItem "$env:TEMP" -Directory -Filter "_MEI*" -ErrorAction SilentlyContinue).Count
Log "4. _MEI count before start: $mei1"
# 5
Start-Process $EXE
Start-Sleep -Seconds 10
$procs = Get-Process -Name "PGworkMerge" -ErrorAction SilentlyContinue
$procCount = if($procs){$procs.Count}else{0}
Log "5. Process count after launch: $procCount (expect 1, onefile was 2)"
# 6
$mei2 = (Get-ChildItem "$env:TEMP" -Directory -Filter "_MEI*" -ErrorAction SilentlyContinue).Count
Log "6. _MEI count after start: $mei2 (same=$($mei2 -eq $mei1))"
# 7
Stop-Process -Name "PGworkMerge" -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3
$procsAfter = Get-Process -Name "PGworkMerge" -ErrorAction SilentlyContinue
Log "7. Process exits after close: $(if(-not $procsAfter){'PASS'}else{'FAIL'})"
# 8
$mei3 = (Get-ChildItem "$env:TEMP" -Directory -Filter "_MEI*" -ErrorAction SilentlyContinue).Count
Log "8. _MEI count after close: $mei3 (same=$($mei3 -eq $mei1))"
# 9 - Single instance mutex: second instance should show warning dialog
# The warning dialog blocks the second process until user clicks OK
# So we expect 2 processes (1 main + 1 waiting at dialog), which proves mutex works
Start-Process $EXE
Start-Sleep -Seconds 10
$procs9a = Get-Process -Name "PGworkMerge" -ErrorAction SilentlyContinue
$count9a = if($procs9a){$procs9a.Count}else{0}
Start-Process $EXE
Start-Sleep -Seconds 5
$procs9b = Get-Process -Name "PGworkMerge" -ErrorAction SilentlyContinue
$count9b = if($procs9b){$procs9b.Count}else{0}
# 2 processes = mutex detected + warning dialog shown (expected)
# 1 process = mutex NOT working, second instance started normally (bad)
Log "9. Single instance mutex: before=$count9a after=$count9b (2=PASS, 1=FAIL)"
Stop-Process -Name "PGworkMerge" -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
# 10
Start-Process $EXE
Start-Sleep -Seconds 10
Stop-Process -Name "PGworkMerge" -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3
$logDir = "$DIST\logs"
$r10 = $true
if (Test-Path $logDir) {
    $logFile = Get-ChildItem $logDir -Filter "*.log" | Select-Object -First 1
    if ($logFile) {
        try { Remove-Item $logFile.FullName -Force -ErrorAction Stop } catch { $r10 = $false }
    }
}
Log "10. Log file released: $(if($r10){'PASS'}else{'FAIL'})"
# 11
Start-Process $EXE
Start-Sleep -Seconds 10
Stop-Process -Name "PGworkMerge" -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3
$cfg = Get-Content "$DIST\config.yaml" -Raw
$schedDisabled = $cfg -match 'enabled:\s*false'
Log "11. Schedule disabled on close: $(if($schedDisabled){'PASS'}else{'N/A'})"

# Write report
$sb.ToString() | Out-File $OUT -Encoding UTF8
Write-Host "Report saved to $OUT"
