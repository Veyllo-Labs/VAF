# VAF Windows Setup Script
$ErrorActionPreference = "Stop"

Write-Host "VAF Windows Setup..."

$ProjectRoot = Get-Location

# 1. Check Python
if (-not (Get-Command "python" -ErrorAction SilentlyContinue)) {
    Write-Error "Python not found. Please install Python 3.10-3.13 and add it to PATH."
    exit 1
}

# 2. Virtual Environment
if (-not (Test-Path "venv")) {
    Write-Host "Creating virtual environment..."
    python -m venv venv
}

# 3. Install Dependencies
if ($env:VAF_SKIP_PIP_INSTALL -eq "1") {
    Write-Host "Skipping dependency installation (managed by the outer installer)..."
} else {
    Write-Host "Installing Dependencies..."
    $env:VIRTUAL_ENV = "$ProjectRoot\venv"
    $env:Path = "$ProjectRoot\venv\Scripts;$env:Path"

    # pip, the packages of this VAF version and VAF itself, every download checked against the
    # lock. The script says why it stopped.
    & "$ProjectRoot\venv\Scripts\python.exe" -I scripts\install_lock.py
    if ($LASTEXITCODE -ne 0) { exit 1 }
}

# 4. Create Shortcuts
Write-Host "Creating Shortcuts..."
python scripts\create_app_shortcut.py

Write-Host "Setup Finished!"
Write-Host "You can run VAF via the Desktop Shortcut or run_vaf.bat"