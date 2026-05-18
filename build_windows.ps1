#Requires -Version 5.1
<#
.SYNOPSIS
    Builds sf_reformat.exe — a self-contained State Farm PDF reformatter.

.DESCRIPTION
    Installs Python dependencies, locates Tesseract OCR, and runs PyInstaller
    to produce a single portable Windows executable in .\dist\sf_reformat.exe

.NOTES
    Prerequisites:
      - Python 3.10+  (python.org — check "Add to PATH")
      - Tesseract OCR (https://github.com/UB-Mannheim/tesseract/releases)
        Install with English language data selected.
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# ── Helpers ───────────────────────────────────────────────────────────────────
function Write-Step  { param($msg) Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-Ok    { param($msg) Write-Host "    OK  $msg" -ForegroundColor Green }
function Write-Fail  { param($msg) Write-Host "    ERR $msg" -ForegroundColor Red; exit 1 }

# ── 1. Python ─────────────────────────────────────────────────────────────────
Write-Step "Checking Python"
try {
    $pyVer = python --version 2>&1
    Write-Ok $pyVer
} catch {
    Write-Fail "Python not found. Install from https://python.org and re-run."
}

# ── 2. Tesseract ──────────────────────────────────────────────────────────────
Write-Step "Locating Tesseract OCR"

$TessDirs = @(
    "$env:ProgramFiles\Tesseract-OCR",
    "${env:ProgramFiles(x86)}\Tesseract-OCR",
    "$env:LocalAppData\Programs\Tesseract-OCR"
)

$TessDir = $TessDirs | Where-Object { Test-Path "$_\tesseract.exe" } | Select-Object -First 1

if (-not $TessDir) {
    Write-Fail "Tesseract not found in standard locations.`n    Download from https://github.com/UB-Mannheim/tesseract/releases`n    and install with English language data, then re-run."
}

$TessBin      = "$TessDir\tesseract.exe"
$TessDataDir  = "$TessDir\tessdata"

if (-not (Test-Path "$TessDataDir\eng.traineddata")) {
    Write-Fail "English tessdata not found at $TessDataDir\eng.traineddata`n    Re-run Tesseract installer and check the 'English' language option."
}

Write-Ok "Found: $TessBin"
Write-Ok "Tessdata: $TessDataDir"

# ── 3. Pip dependencies ───────────────────────────────────────────────────────
Write-Step "Installing Python dependencies"
python -m pip install --upgrade pip --quiet
python -m pip install pymupdf pytesseract Pillow pyinstaller --quiet
if ($LASTEXITCODE -ne 0) { Write-Fail "pip install failed." }
Write-Ok "Dependencies installed"

# ── 4. PyInstaller ────────────────────────────────────────────────────────────
Write-Step "Building executable with PyInstaller"

# Separator differs on Windows (semicolon for --add-binary / --add-data)
$Args = @(
    "--onefile",
    "--console",
    "--name", "sf_reformat",
    "--add-binary", "$TessBin;tesseract",
    "--add-data",   "$TessDataDir\eng.traineddata;tesseract/tessdata",
    "--add-data",   "$TessDataDir\osd.traineddata;tesseract/tessdata",
    "--hidden-import", "PIL._imaging",
    "--hidden-import", "fitz._fitz",
    "reformat.py"
)

python -m PyInstaller @Args
if ($LASTEXITCODE -ne 0) { Write-Fail "PyInstaller build failed." }

# ── 5. Verify ─────────────────────────────────────────────────────────────────
$Exe = ".\dist\sf_reformat.exe"
if (Test-Path $Exe) {
    $size = [math]::Round((Get-Item $Exe).Length / 1MB, 1)
    Write-Host ""
    Write-Host "  Build complete!" -ForegroundColor Green
    Write-Host "  Output : $((Resolve-Path $Exe).Path)" -ForegroundColor White
    Write-Host "  Size   : ${size} MB" -ForegroundColor White
    Write-Host ""
    Write-Host "  Usage:" -ForegroundColor Yellow
    Write-Host "    sf_reformat.exe remittance.pdf -o output.pdf"
    Write-Host "    sf_reformat.exe -d C:\path\to\pdfs -o combined.pdf"
    Write-Host "    sf_reformat.exe remittance.pdf -o output.pdf -c 3   # force 3 columns"
} else {
    Write-Fail "Build finished but $Exe not found — check PyInstaller output above."
}
