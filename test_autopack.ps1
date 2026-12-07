# AutoPack Test Runner
param (
    [switch]$UnitOnly = $false,
    [switch]$Verbose = $true
)

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host " AutoPack Test Suite Runner (v10.1)       " -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

$pythonPath = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $pythonPath)) {
    $pythonPath = "python.exe"
}

$vFlag = if ($Verbose) { "-v" } else { "" }

if ($UnitOnly) {
    Write-Host "Running Backend Core Unit Tests..." -ForegroundColor Yellow
    & $pythonPath -m pytest backend/tests/unit $vFlag
    exit $LASTEXITCODE
}

Write-Host "Running Full AutoPack Test Suite (Unit, Simulation, Agents, Integration)..." -ForegroundColor Yellow
& $pythonPath -m pytest backend/tests $vFlag
$testExit = $LASTEXITCODE

if ($testExit -eq 0) {
    Write-Host "`nAll 41 AutoPack tests PASSED successfully!" -ForegroundColor Green
    exit 0
} else {
    Write-Host "`nSome tests failed." -ForegroundColor Red
    exit 1
}
