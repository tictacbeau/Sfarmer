#Requires -Version 5.1
<#
.SYNOPSIS
    Builds sf_reformat.exe — a self-contained State Farm PDF reformatter.

.DESCRIPTION
    Auto-downloads Tesseract OCR if needed, installs Python dependencies,
    and produces a single portable Windows executable: .\dist\sf_reformat.exe

    Only prerequisite: Python 3.10+ (python.org — check "Add to PATH")
#>

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Write-Step { param($msg) Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Write-Ok   { param($msg) Write-Host "    OK  $msg" -ForegroundColor Green }
function Write-Warn { param($msg) Write-Host "    ..  $msg" -ForegroundColor Yellow }
function Write-Fail { param($msg) Write-Host "`n    ERR $msg" -ForegroundColor Red; exit 1 }

# ── 0. Locate repo folder (find reformat.py) ──────────────────────────────────
Write-Step "Locating repo folder"

$SearchRoots = @(
    (Get-Location).Path,
    "$env:USERPROFILE\Desktop",
    "$env:USERPROFILE\Downloads",
    "$env:USERPROFILE\Documents",
    $env:USERPROFILE
)

$RepoDir = $null
foreach ($Root in $SearchRoots) {
    if (Test-Path "$Root\reformat.py") { $RepoDir = $Root; break }
    # one level deep
    Get-ChildItem -Path $Root -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        if (-not $RepoDir -and (Test-Path "$($_.FullName)\reformat.py")) {
            $RepoDir = $_.FullName
        }
    }
    if ($RepoDir) { break }
}

if (-not $RepoDir) {
    Write-Warn "Could not find reformat.py automatically."
    $RepoDir = Read-Host "  Enter the full path to the Sfarmer repo folder"
    if (-not (Test-Path "$RepoDir\reformat.py")) {
        Write-Fail "reformat.py not found at: $RepoDir"
    }
}

Set-Location $RepoDir
Write-Ok "Working in: $RepoDir"

# ── 1. Python ─────────────────────────────────────────────────────────────────
Write-Step "Checking Python"
try {
    $pyVer = & python --version 2>&1
    Write-Ok $pyVer
} catch {
    Write-Fail "Python not found.`n    Install from https://python.org (check 'Add to PATH') then re-run."
}

# ── 2. Tesseract — auto-install if missing ────────────────────────────────────
Write-Step "Locating Tesseract OCR"

$TessDirs = @(
    "$env:ProgramFiles\Tesseract-OCR",
    "${env:ProgramFiles(x86)}\Tesseract-OCR",
    "$env:LocalAppData\Programs\Tesseract-OCR"
)

$TessDir = $TessDirs | Where-Object { Test-Path "$_\tesseract.exe" } | Select-Object -First 1

if (-not $TessDir) {
    Write-Warn "Tesseract not found — downloading and installing automatically..."

    # Fetch latest release info from GitHub
    $Release = Invoke-RestMethod "https://api.github.com/repos/UB-Mannheim/tesseract/releases/latest"

    # Find the 64-bit installer asset
    $Asset = $Release.assets | Where-Object { $_.name -match "w64-setup" } | Select-Object -First 1
    if (-not $Asset) {
        Write-Fail "Could not find Tesseract installer in latest release. Install manually from:`n    https://github.com/UB-Mannheim/tesseract/releases"
    }

    $Installer = "$env:TEMP\tesseract_setup.exe"
    Write-Warn "Downloading $($Asset.name) ..."
    Invoke-WebRequest -Uri $Asset.browser_download_url -OutFile $Installer -UseBasicParsing

    Write-Warn "Installing Tesseract silently (this takes ~30 seconds)..."
    # /S = silent, DATADIR sets language data location
    Start-Process -FilePath $Installer `
        -ArgumentList "/S", "/DATADIR=`"$env:ProgramFiles\Tesseract-OCR\tessdata`"" `
        -Wait -NoNewWindow

    Remove-Item $Installer -Force

    $TessDir = $TessDirs | Where-Object { Test-Path "$_\tesseract.exe" } | Select-Object -First 1
    if (-not $TessDir) {
        Write-Fail "Tesseract install appears to have failed. Try installing manually from:`n    https://github.com/UB-Mannheim/tesseract/releases"
    }

    Write-Ok "Tesseract installed to $TessDir"
} else {
    Write-Ok "Found: $TessDir"
}

$TessBin     = "$TessDir\tesseract.exe"
$TessDataDir = "$TessDir\tessdata"

if (-not (Test-Path "$TessDataDir\eng.traineddata")) {
    Write-Fail "English tessdata missing at $TessDataDir`n    Re-run Tesseract installer and select the 'English' language option."
}
Write-Ok "tessdata: $TessDataDir"

# ── 3. Pip dependencies ───────────────────────────────────────────────────────
Write-Step "Installing Python dependencies"
& python -m pip install --upgrade pip --quiet
& python -m pip install pymupdf pytesseract Pillow pyinstaller --quiet
if ($LASTEXITCODE -ne 0) { Write-Fail "pip install failed." }
Write-Ok "pymupdf, pytesseract, Pillow, pyinstaller ready"

# ── 4. PyInstaller build ──────────────────────────────────────────────────────
Write-Step "Building sf_reformat.exe"

$BuildArgs = @(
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

& python -m PyInstaller @BuildArgs
if ($LASTEXITCODE -ne 0) { Write-Fail "PyInstaller build failed — see output above." }

# ── 5. Verify & summarise ─────────────────────────────────────────────────────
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
    Write-Host "    sf_reformat.exe remittance.pdf -o output.pdf -c 3"
} else {
    Write-Fail "Build finished but $Exe was not created."
}
