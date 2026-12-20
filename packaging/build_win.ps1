# Build dist\ResearchOS\ResearchOS.exe (Windows x64).
#
#   powershell -ExecutionPolicy Bypass -File packaging\build_win.ps1
#
# Requirements: Python 3.11+ (x64) and Node.js 20+ on PATH. The app window uses the Edge WebView2
# runtime, which is preinstalled on Windows 11 and current Windows 10.
#
# Optional: -Zip also writes dist\ResearchOS-win-x64.zip for sharing.
param(
    [string]$Python = "python",
    [switch]$Zip
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Invoke-Checked {
    param([string]$File, [string[]]$Arguments)
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$File $($Arguments -join ' ') failed with exit code $LASTEXITCODE" }
}

Write-Host "==> Building the frontend"
Push-Location frontend
Invoke-Checked "npm" @("ci", "--no-audit", "--no-fund")
Invoke-Checked "npm" @("run", "build")
Pop-Location

Write-Host "==> Python environment"
$Venv = Join-Path $Root "build\venv-win"
Invoke-Checked $Python @("-m", "venv", $Venv)
$Py = Join-Path $Venv "Scripts\python.exe"
$Bits = & $Py -c "import struct; print(struct.calcsize('P') * 8)"
if ($Bits.Trim() -ne "64") { throw "A 64-bit Python is required (found $Bits-bit)." }
Invoke-Checked $Py @("-m", "pip", "install", "--quiet", "--upgrade", "pip")
Invoke-Checked $Py @("-m", "pip", "install", "--quiet", "-r", "backend\requirements.txt", "pyinstaller", "pywebview")

if (-not (Test-Path "packaging\assets\ResearchOS.ico")) {
    Invoke-Checked $Py @("packaging\make_icons.py")
}

Write-Host "==> PyInstaller"
if (Test-Path "dist\ResearchOS") { Remove-Item -Recurse -Force "dist\ResearchOS" }
Invoke-Checked $Py @("-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", "dist", "--workpath", "build\work-win", "packaging\researchos.spec")

if ($Zip) {
    Write-Host "==> Zip archive"
    $Archive = "dist\ResearchOS-win-x64.zip"
    if (Test-Path $Archive) { Remove-Item -Force $Archive }
    Compress-Archive -Path "dist\ResearchOS" -DestinationPath $Archive
}

Write-Host ""
Write-Host "Built dist\ResearchOS\ResearchOS.exe"
Write-Host "Data is stored in %LOCALAPPDATA%\ResearchOS; the log file researchos.log is in the same folder."
