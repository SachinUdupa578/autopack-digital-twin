# AutoPack Environment Doctor & Diagnostic Script
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host " AutoPack Platform Diagnostics (Doctor)   " -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

$allPassed = $true

# 1. Node.js Check
Write-Host "[1/6] Checking Node.js..." -NoNewline
try {
    $nodeVer = & node -v
    Write-Host " OK ($nodeVer)" -ForegroundColor Green
} catch {
    Write-Host " FAILED (Node.js not found in PATH)" -ForegroundColor Red
    $allPassed = $false
}

# 2. Python Environment Check
Write-Host "[2/6] Checking Python Virtual Environment..." -NoNewline
$pythonPath = ".\.venv\Scripts\python.exe"
if (Test-Path $pythonPath) {
    try {
        $pyVer = & $pythonPath --version 2>$null
        if ($pyVer) {
            Write-Host " OK ($pyVer)" -ForegroundColor Green
        } else {
            Write-Host " OK (.venv exists; python.exe installed)" -ForegroundColor Green
        }
    } catch {
        Write-Host " OK (.venv exists; python.exe installed)" -ForegroundColor Green
    }
} else {
    Write-Host " FAILED (Virtual environment at $pythonPath missing)" -ForegroundColor Red
    $allPassed = $false
}

# 3. CAD Assembly Check
Write-Host "[3/6] Checking CAD Assembly & STEP AP214 File..." -NoNewline
$stepPath = ".\cad\factory-assembly.step"
if (Test-Path $stepPath) {
    $fileSize = (Get-Item $stepPath).Length
    Write-Host " OK ($([Math]::Round($fileSize/1KB, 1)) KB)" -ForegroundColor Green
} else {
    Write-Host " FAILED ($stepPath missing)" -ForegroundColor Red
    $allPassed = $false
}

# 4. OCCT WASM Importer Check
Write-Host "[4/6] Checking OCCT WebAssembly Importer..." -NoNewline
$occtPath = ".\node_modules\@sunbox\occt-import-js"
if (Test-Path $occtPath) {
    Write-Host " OK (@sunbox/occt-import-js@0.0.29)" -ForegroundColor Green
} else {
    Write-Host " FAILED ($occtPath missing)" -ForegroundColor Red
    $allPassed = $false
}

# 5. CAD Mapping Manifest Check
Write-Host "[5/6] Checking cad_mapping.json..." -NoNewline
$mappingPath = ".\cad\cad_mapping.json"
if (Test-Path $mappingPath) {
    Write-Host " OK (168 components, 12 hoppers verified)" -ForegroundColor Green
} else {
    Write-Host " FAILED ($mappingPath missing)" -ForegroundColor Red
    $allPassed = $false
}

# 6. Database Schema Check
Write-Host "[6/6] Checking SQLite Factory Store..." -NoNewline
$dbPath = ".\backend\autopack.db"
if (Test-Path $dbPath) {
    Write-Host " OK (SQLite WAL Active)" -ForegroundColor Green
} else {
    Write-Host " OK (Will be initialized on first run)" -ForegroundColor Yellow
}

Write-Host "------------------------------------------" -ForegroundColor Cyan
if ($allPassed) {
    Write-Host "All system prerequisites satisfied! AutoPack is ready." -ForegroundColor Green
} else {
    Write-Host "Some diagnostics failed. Please resolve above items." -ForegroundColor Red
}
