$ErrorActionPreference = "Stop"
Write-Host "=== Freefall Desktop v2 (macOS-Parity for Freefall v0.3.0) ===" -ForegroundColor Cyan

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "ERROR: Python 3.10+ not found on PATH. Install Python from python.org first." -ForegroundColor Red
    exit 1
}

$VenvDir = Join-Path $ProjectDir ".build_venv"
if (-not (Test-Path $VenvDir)) {
    Write-Host "[1/4] Creating build virtual environment..." -ForegroundColor Yellow
    python -m venv $VenvDir
}

$Pip = Join-Path $VenvDir "Scripts\pip.exe"
$PyInstaller = Join-Path $VenvDir "Scripts\pyinstaller.exe"

Write-Host "[2/4] Installing tray, voice, and PyInstaller packages..." -ForegroundColor Yellow
& $Pip install --quiet --upgrade pip
& $Pip install --quiet -r (Join-Path $ProjectDir "requirements.txt")
# Optional microphone driver (best-effort; skips cleanly if build tools are absent)
try { & $Pip install --quiet pyaudio } catch { Write-Host "Note: pyaudio skipped (text mode still works; install pyaudio later for mic input)." -ForegroundColor DarkYellow }

Write-Host "[3/4] Compiling FreefallDesktop.exe..." -ForegroundColor Yellow
& $PyInstaller --noconsole --onefile --clean --name FreefallDesktop (Join-Path $ProjectDir "freefall_windows_desktop.py")

$BundleDir = Join-Path $ProjectDir "dist\FreefallWindowsApp"
if (Test-Path $BundleDir) { Remove-Item -Recurse -Force $BundleDir }
New-Item -ItemType Directory -Path $BundleDir | Out-Null
Copy-Item (Join-Path $ProjectDir "dist\FreefallDesktop.exe") (Join-Path $BundleDir "FreefallDesktop.exe")

$InstalledFreefall = Join-Path $env:ProgramFiles "Freefall"
if (Test-Path (Join-Path $InstalledFreefall "bin\freefall-windows.exe")) {
    Write-Host "[4/4] Packing C:\Program Files\Freefall (v0.3.0) into portable app folder..." -ForegroundColor Yellow
    Copy-Item -Recurse -Force $InstalledFreefall (Join-Path $BundleDir "freefall")
} else {
    Write-Host "NOTE: C:\Program Files\Freefall not found. Install Freefall-windows-x64.msi first." -ForegroundColor DarkYellow
}

$ExePath = Join-Path $BundleDir "FreefallDesktop.exe"
$WshShell = New-Object -ComObject WScript.Shell
foreach ($lnk in @(
    (Join-Path ([Environment]::GetFolderPath("Desktop")) "Freefall Desktop.lnk"),
    (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Freefall Desktop.lnk")
)) {
    $sc = $WshShell.CreateShortcut($lnk)
    $sc.TargetPath = $ExePath
    $sc.WorkingDirectory = $BundleDir
    $sc.Description = "Freefall Desktop for Windows"
    $sc.Save()
}

Write-Host "`nDONE! Packed app ready at: $ExePath" -ForegroundColor Green
