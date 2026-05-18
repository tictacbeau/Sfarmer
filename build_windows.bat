@echo off
REM ============================================================
REM  Build sf_reformat.exe for Windows
REM
REM  Prerequisites (run once):
REM    1. Install Python 3.10+ from python.org  (check "Add to PATH")
REM    2. Install Tesseract OCR from:
REM       https://github.com/UB-Mannheim/tesseract/releases
REM       Default install path: C:\Program Files\Tesseract-OCR
REM       Make sure "English" language data is checked during install.
REM    3. Run this script from the repo folder.
REM ============================================================

echo Installing Python dependencies...
pip install pymupdf pytesseract Pillow pyinstaller

echo.
echo Building Windows executable...

REM Adjust TESS_DIR if you installed Tesseract to a different location
set TESS_DIR=C:\Program Files\Tesseract-OCR

pyinstaller --onefile --console ^
  --name sf_reformat ^
  --add-binary "%TESS_DIR%\tesseract.exe;tesseract" ^
  --add-data  "%TESS_DIR%\tessdata\eng.traineddata;tesseract/tessdata" ^
  --add-data  "%TESS_DIR%\tessdata\osd.traineddata;tesseract/tessdata" ^
  --hidden-import PIL._imaging ^
  --hidden-import fitz._fitz ^
  reformat.py

echo.
if exist dist\sf_reformat.exe (
  echo SUCCESS: dist\sf_reformat.exe is ready.
  echo.
  echo Usage:
  echo   sf_reformat.exe remittance1.pdf -o output.pdf
  echo   sf_reformat.exe -d C:\path\to\pdfs -o combined.pdf
) else (
  echo FAILED: check the output above for errors.
)
pause
