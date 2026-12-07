# AutoPack Clean Shutdown Script (Targeted PID, Command-Line Verification & Recursive Tree Termination)
param (
    [switch]$Force = $false
)

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  AUTOPACK SHUTDOWN CONTROLLER            " -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

$pidFile = ".\.autopack_pids.json"
$script:terminated = 0

function Stop-ProcessTreeVerified {
    param(
        [int]$ProcId,
        [string]$ExpectedName,
        [string]$ExpectedCmdSnippet
    )
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcId" -ErrorAction SilentlyContinue
    if (-not $cim) {
        return
    }
    if ($ExpectedName -and $ExpectedName -ne "unknown" -and $cim.Name -ne $ExpectedName) {
        Write-Host "Skipping PID $ProcId (process name '$($cim.Name)' != expected '$ExpectedName')." -ForegroundColor DarkYellow
        return
    }
    if ($ExpectedCmdSnippet -and $ExpectedCmdSnippet -ne "unknown" -and $cim.CommandLine) {
        $normActual = ($cim.CommandLine -replace '\s+', ' ').Trim()
        $normExpected = ($ExpectedCmdSnippet -replace '\s+', ' ').Trim()
        if ($normActual -ne $normExpected -and -not $normActual.Contains($normExpected)) {
            Write-Host "Skipping PID $ProcId (command line mismatch — protecting unrelated process)." -ForegroundColor DarkYellow
            return
        }
    }

    # Recursively terminate direct children spawned by this AutoPack parent process
    $children = Get-CimInstance Win32_Process -Filter "ParentProcessId = $ProcId" -ErrorAction SilentlyContinue
    foreach ($child in $children) {
        Stop-ProcessTreeVerified -ProcId $child.ProcessId -ExpectedName $null -ExpectedCmdSnippet $null
    }

    Write-Host "Terminating verified AutoPack PID $ProcId ($($cim.Name))..." -ForegroundColor Yellow
    Stop-Process -Id $ProcId -Force -ErrorAction SilentlyContinue
    $script:terminated++
}

if (Test-Path $pidFile) {
    try {
        $pids = Get-Content $pidFile -Raw | ConvertFrom-Json
        Write-Host "Found recorded AutoPack PIDs file ($pidFile)..." -ForegroundColor Yellow

        foreach ($service in @("customer", "operations", "backend", "firebase")) {
            $record = $pids.$service
            if ($record -and $record.pid) {
                $procId = [int]$record.pid
                $expectedName = $record.process_name
                $expectedCmd = $record.command
                $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
                if ($proc) {
                    Stop-ProcessTreeVerified -ProcId $procId -ExpectedName $expectedName -ExpectedCmdSnippet $expectedCmd
                } else {
                    Write-Host "Service $service (PID: $procId) already exited." -ForegroundColor Gray
                }
            }
        }
        Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
        Write-Host "Removed PID record file." -ForegroundColor Gray
    } catch {
        Write-Host "Error parsing ${pidFile}: $_" -ForegroundColor Red
    }
} else {
    Write-Host "No active .autopack_pids.json found (no processes killed by port)." -ForegroundColor Yellow
}

Write-Host "`nAutoPack shutdown complete ($($script:terminated) verified processes terminated)." -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Cyan
