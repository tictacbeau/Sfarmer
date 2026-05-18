@echo off
title State Farm PDF Reformatter

REM ── Find this script's folder and cd there ────────────────────────────────
cd /d "%~dp0"

REM ── Check Python ──────────────────────────────────────────────────────────
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Install from https://python.org and check "Add to PATH"
    pause
    exit /b 1
)

REM ── Install deps (silent if already installed) ────────────────────────────
echo Installing/checking dependencies...
python -m pip install pymupdf pytesseract Pillow --quiet --disable-pip-version-check

REM ── Check Tesseract ───────────────────────────────────────────────────────
set TESS=
if exist "%ProgramFiles%\Tesseract-OCR\tesseract.exe" set TESS=%ProgramFiles%\Tesseract-OCR\tesseract.exe
if exist "%ProgramFiles(x86)%\Tesseract-OCR\tesseract.exe" set TESS=%ProgramFiles(x86)%\Tesseract-OCR\tesseract.exe
if exist "%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe" set TESS=%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe

if "%TESS%"=="" (
    echo.
    echo Tesseract not found. Download and install it from:
    echo   https://github.com/UB-Mannheim/tesseract/releases
    echo Then re-run this script.
    pause
    exit /b 1
)

REM ── Get input PDF ─────────────────────────────────────────────────────────
echo.
if "%~1"=="" (
    set /p INPUT_PDF="Drag a PDF here or type the full path: "
) else (
    set INPUT_PDF=%~1
)

if not exist "%INPUT_PDF%" (
    echo ERROR: File not found: %INPUT_PDF%
    pause
    exit /b 1
)

REM ── Build output path next to input ──────────────────────────────────────
for %%F in ("%INPUT_PDF%") do (
    set OUT_DIR=%%~dpF
    set OUT_NAME=%%~nF_reformatted.pdf
)
set OUTPUT_PDF=%OUT_DIR%%OUT_NAME%

echo.
echo Input : %INPUT_PDF%
echo Output: %OUTPUT_PDF%
echo.

REM ── Run ───────────────────────────────────────────────────────────────────
python reformat.py "%INPUT_PDF%" -o "%OUTPUT_PDF%"

if errorlevel 1 (
    echo.
    echo FAILED — see error above.
) else (
    echo.
    echo Done! Output saved to:
    echo %OUTPUT_PDF%
)

pause
