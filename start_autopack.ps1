# AutoPack Startup Orchestrator (Dependency-Ordered Readiness Verification & Exact PID Tracking)
param (
    [switch]$NoBrowser = $false,
    [switch]$WithFirebase = $true
)

$ErrorActionPreference = "Continue"

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  AUTOPACK DIGITAL-TWIN PRODUCTION SYSTEM " -ForegroundColor Cyan
Write-Host "  Hardened Startup Script (v1.0.0)        " -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

$pidRecord = @{
    backend = $null
    customer = $null
    operations = $null
    firebase = $null
    started_at = (Get-Date).ToString("o")
}

function Test-HttpReady {
    param(
        [string]$Url,
        [int]$TimeoutSec = 2
    )
    try {
        $resp = Invoke-WebRequest -Uri $Url -Method Get -TimeoutSec $TimeoutSec -UseBasicParsing -ErrorAction Stop
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 400)
    } catch {
        return $false
    }
}

function Get-ProcMeta {
    param([int]$ProcId)
    $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcId" -ErrorAction SilentlyContinue
    if ($cim) {
        return @{
            pid = $ProcId
            process_name = $cim.Name
            command = $cim.CommandLine
        }
    }
    return @{
        pid = $ProcId
        process_name = "unknown"
        command = "unknown"
    }
}

# 1. Clean previous run if recorded
$pidFile = ".\.autopack_pids.json"
if (Test-Path $pidFile) {
    Write-Host "Cleaning up previous recorded AutoPack processes..." -ForegroundColor Yellow
    & .\stop_autopack.ps1
}

# Ensure emulator environment defaults for local run when .env.local uses autopack-demo
if (-not $env:AUTOPACK_FIREBASE_USE_EMULATOR) { $env:AUTOPACK_FIREBASE_USE_EMULATOR = "true" }
if (-not $env:AUTOPACK_FIREBASE_PROJECT_ID) { $env:AUTOPACK_FIREBASE_PROJECT_ID = "autopack-demo" }
if (-not $env:FIRESTORE_EMULATOR_HOST) { $env:FIRESTORE_EMULATOR_HOST = "127.0.0.1:8080" }
if (-not $env:FIREBASE_AUTH_EMULATOR_HOST) { $env:FIREBASE_AUTH_EMULATOR_HOST = "127.0.0.1:9099" }

# 2. Check / Start Firebase Emulator Suite (Auth 9099, Firestore 8080, UI 4000)
if ($WithFirebase -or (Test-Path ".\firebase.json")) {
    Write-Host "`n[Step 1/4] Verifying Firebase Emulator Suite..." -ForegroundColor Yellow
    $fsReady = Test-HttpReady -Url "http://127.0.0.1:8080/"
    $authReady = Test-HttpReady -Url "http://127.0.0.1:9099/"

    if ($fsReady -and $authReady) {
        Write-Host "✓ Firebase Auth (9099) & Firestore (8080) Emulators already healthy." -ForegroundColor Green
    } else {
        $firebaseCli = Get-Command "firebase.cmd" -ErrorAction SilentlyContinue
        if (-not $firebaseCli) {
            $firebaseCli = Get-Command "firebase" -ErrorAction SilentlyContinue
        }
        if (-not $firebaseCli) {
            Write-Host "✗ ERROR: Firebase CLI not found in PATH and emulators are not running." -ForegroundColor Red
            exit 1
        }
        Write-Host "Starting Firebase Emulators (project: autopack-demo, ports: 9099/8080/4000)..." -ForegroundColor Yellow
        $fbProc = Start-Process -FilePath $firebaseCli.Source `
            -ArgumentList "emulators:start --project autopack-demo --only auth,firestore" `
            -PassThru -NoNewWindow
        if ($fbProc) {
            $pidRecord.firebase = Get-ProcMeta -ProcId $fbProc.Id
            $waited = 0
            while ($waited -lt 35) {
                Start-Sleep -Seconds 1
                $waited++
                if ($fbProc.HasExited) {
                    Write-Host "✗ ERROR: Firebase emulator process exited prematurely (code $($fbProc.ExitCode))." -ForegroundColor Red
                    $pidRecord | ConvertTo-Json -Depth 3 | Set-Content $pidFile -Encoding UTF8
                    exit 1
                }
                $fsReady = Test-HttpReady -Url "http://127.0.0.1:8080/"
                $authReady = Test-HttpReady -Url "http://127.0.0.1:9099/"
                if ($fsReady -and $authReady) { break }
            }
            if (-not ($fsReady -and $authReady)) {
                Write-Host "✗ ERROR: Firebase Emulators did not become ready on 8080/9099 within 35s." -ForegroundColor Red
                $pidRecord | ConvertTo-Json -Depth 3 | Set-Content $pidFile -Encoding UTF8
                exit 1
            }
            Write-Host "✓ Firebase Emulators ready (Auth: http://127.0.0.1:9099, Firestore: http://127.0.0.1:8080)." -ForegroundColor Green
        }
    }
}

# 3. Start Backend (FastAPI on 127.0.0.1:8000) and verify /health HTTP 200
Write-Host "`n[Step 2/4] Starting AutoPack Backend (FastAPI on 127.0.0.1:8000)..." -ForegroundColor Yellow
$pyExe = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $pyExe)) {
    $pyExe = "python.exe"
}
$backendProc = Start-Process -FilePath $pyExe `
    -ArgumentList "-m uvicorn backend.src.main:app --host 127.0.0.1 --port 8000 --log-level info" `
    -PassThru -NoNewWindow
if (-not $backendProc) {
    Write-Host "✗ ERROR: Failed to spawn backend process." -ForegroundColor Red
    exit 1
}
$pidRecord.backend = Get-ProcMeta -ProcId $backendProc.Id

$backendReady = $false
$waited = 0
while ($waited -lt 25) {
    Start-Sleep -Seconds 1
    $waited++
    if ($backendProc.HasExited) {
        Write-Host "✗ ERROR: Backend exited prematurely with code $($backendProc.ExitCode)." -ForegroundColor Red
        $pidRecord | ConvertTo-Json -Depth 3 | Set-Content $pidFile -Encoding UTF8
        exit 1
    }
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -Method Get -TimeoutSec 2 -ErrorAction Stop
        if ($health.status -eq "healthy") {
            $backendReady = $true
            break
        }
    } catch {}
}
if (-not $backendReady) {
    Write-Host "✗ ERROR: Backend /health did not return healthy within 25s." -ForegroundColor Red
    $pidRecord | ConvertTo-Json -Depth 3 | Set-Content $pidFile -Encoding UTF8
    exit 1
}
Write-Host "✓ Backend healthy at http://127.0.0.1:8000/health" -ForegroundColor Green

# 4. Start Customer Portal (127.0.0.1:3000)
Write-Host "`n[Step 3/4] Starting Customer Portal (127.0.0.1:3000)..." -ForegroundColor Yellow
$custProc = Start-Process -FilePath "cmd.exe" `
    -ArgumentList "/c npm.cmd --prefix apps/customer run dev -- --host 127.0.0.1 --port 3000" `
    -PassThru -NoNewWindow
if ($custProc) {
    $pidRecord.customer = Get-ProcMeta -ProcId $custProc.Id
}
$custReady = $false
$waited = 0
while ($waited -lt 20) {
    Start-Sleep -Seconds 1
    $waited++
    if (Test-HttpReady -Url "http://127.0.0.1:3000/") {
        $custReady = $true
        break
    }
}
if (-not $custReady) {
    Write-Host "✗ ERROR: Customer Portal did not respond HTTP 200 on http://127.0.0.1:3000/ within 20s." -ForegroundColor Red
    $pidRecord | ConvertTo-Json -Depth 3 | Set-Content $pidFile -Encoding UTF8
    exit 1
}
Write-Host "✓ Customer Portal ready at http://127.0.0.1:3000" -ForegroundColor Green

# 5. Start Operations Console (127.0.0.1:3001)
Write-Host "`n[Step 4/4] Starting Operations Console (127.0.0.1:3001)..." -ForegroundColor Yellow
$opsProc = Start-Process -FilePath "cmd.exe" `
    -ArgumentList "/c npm.cmd --prefix apps/operations run dev -- --host 127.0.0.1 --port 3001" `
    -PassThru -NoNewWindow
if ($opsProc) {
    $pidRecord.operations = Get-ProcMeta -ProcId $opsProc.Id
}
$opsReady = $false
$waited = 0
while ($waited -lt 20) {
    Start-Sleep -Seconds 1
    $waited++
    if (Test-HttpReady -Url "http://127.0.0.1:3001/") {
        $opsReady = $true
        break
    }
}
if (-not $opsReady) {
    Write-Host "✗ ERROR: Operations Console did not respond HTTP 200 on http://127.0.0.1:3001/ within 20s." -ForegroundColor Red
    $pidRecord | ConvertTo-Json -Depth 3 | Set-Content $pidFile -Encoding UTF8
    exit 1
}
Write-Host "✓ Operations Console ready at http://127.0.0.1:3001" -ForegroundColor Green

# Save verified PID Record
$pidRecord | ConvertTo-Json -Depth 4 | Set-Content $pidFile -Encoding UTF8
Write-Host "`n✓ All AutoPack services verified and running. PID metadata saved to $pidFile" -ForegroundColor Green
Write-Host "Customer Portal:    http://127.0.0.1:3000" -ForegroundColor Cyan
Write-Host "Operations Console: http://127.0.0.1:3001" -ForegroundColor Cyan
Write-Host "Backend API Health: http://127.0.0.1:8000/health" -ForegroundColor Cyan
Write-Host "FastAPI Docs:       http://127.0.0.1:8000/docs" -ForegroundColor Cyan
Write-Host "Firebase Emulator:  http://127.0.0.1:4000" -ForegroundColor Cyan
Write-Host "`nTo stop all AutoPack-owned processes safely, run: .\stop_autopack.ps1" -ForegroundColor Yellow
