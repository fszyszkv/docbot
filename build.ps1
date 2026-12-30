# Build script: creates a virtual env, installs dependencies, and produces dist\WyszukiwarkaPlikow.exe
# Run from an elevated PowerShell:  powershell -ExecutionPolicy Bypass -File .\build.ps1

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

# Caly build (i rozpakowywanie onefile w czasie dzialania) ma korzystac z dysku D,
# a nie z zapchanego %TEMP% na C:.
$tmpDir = Join-Path $PSScriptRoot "tmp"
$runtimeTmp = Join-Path $tmpDir "runtime"
New-Item -ItemType Directory -Force -Path $tmpDir, $runtimeTmp | Out-Null
$env:TMP = $tmpDir
$env:TEMP = $tmpDir
$env:PIP_CACHE_DIR = Join-Path $tmpDir "pip-cache"

Write-Host "== Krok 1/4: srodowisko wirtualne ==" -ForegroundColor Cyan
if (-not (Test-Path ".venv")) {
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "Nie udalo sie utworzyc srodowiska wirtualnego (czy Python jest w PATH?)" }
}

$pip = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

Write-Host "== Krok 2/4: zaleznosci ==" -ForegroundColor Cyan
& $pip -m pip install --upgrade pip --quiet
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
& $pip -m pip install -r requirements.txt pyinstaller --quiet
if ($LASTEXITCODE -ne 0) { throw "Instalacja zaleznosci nie powiodla sie" }

Write-Host "== Krok 3/4: build PyInstaller ==" -ForegroundColor Cyan
& $pip -m PyInstaller --noconfirm --clean --windowed --onefile `
    --name "WyszukiwarkaPlikow" `
    --runtime-tmpdir "$runtimeTmp" `
    --hidden-import "PySide6.QtSvg" `
    --hidden-import "pypdf" `
    main.py
if ($LASTEXITCODE -ne 0) { throw "PyInstaller nie powiodl sie" }

Write-Host "== Krok 4/4: gotowe ==" -ForegroundColor Cyan
Write-Host "Plik EXE: $PSScriptRoot\dist\WyszukiwarkaPlikow.exe"
Write-Host "Obok exe musi byc plik .env z INFERWAY_API_KEY (skrypt go automatycznie kopiuje)."
Copy-Item -LiteralPath (Join-Path $PSScriptRoot ".env") -Destination (Join-Path $PSScriptRoot "dist\.env") -Force

Write-Host "Uruchomienie (zwykly uzytkownik wystarczy):"
Write-Host "  Start-Process 'dist\WyszukiwarkaPlikow.exe'"
