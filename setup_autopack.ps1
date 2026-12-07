# AutoPack Setup & Bootstrap Script
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host " AutoPack Platform Full Setup             " -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

# 1. Python packages
Write-Host "Installing Python backend packages..." -ForegroundColor Yellow
$pythonPath = ".\.venv\Scripts\python.exe"
if (Test-Path $pythonPath) {
    & $pythonPath -m pip install -r backend/requirements.txt
}

# 2. Frontend packages
Write-Host "Installing Customer App packages..." -ForegroundColor Yellow
Push-Location apps\customer
& npm.cmd install
Pop-Location

Write-Host "Installing Operations App packages..." -ForegroundColor Yellow
Push-Location apps\operations
& npm.cmd install
Pop-Location

# 3. Generate CAD Mapping
Write-Host "Generating CAD Mapping and verifying assembly..." -ForegroundColor Yellow
& node generate-cad-mapping.mjs

Write-Host "`nSetup complete! Run .\start_autopack.ps1 to start all services." -ForegroundColor Green
