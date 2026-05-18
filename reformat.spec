# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller spec for sf_reformat
# Bundles: Python deps (fitz/pymupdf, pytesseract, Pillow)
#          + tesseract binary + eng tessdata
#
# Build:  pyinstaller reformat.spec
# Output: dist/sf_reformat  (single executable)

import subprocess, os, glob

# Collect all shared libs that tesseract depends on
def tess_binaries():
    out = []
    tess_bin = "/usr/bin/tesseract"
    out.append((tess_bin, "tesseract"))
    try:
        ldd = subprocess.check_output(["ldd", tess_bin], text=True)
        for line in ldd.splitlines():
            parts = line.strip().split()
            # lines look like:  libfoo.so.1 => /path/to/libfoo.so.1 (0x...)
            for i, p in enumerate(parts):
                if p == "=>" and i + 1 < len(parts):
                    lib = parts[i + 1]
                    if lib.startswith("/") and os.path.isfile(lib):
                        out.append((lib, "tesseract"))
    except Exception:
        pass
    return out


a = Analysis(
    ["reformat.py"],
    pathex=[],
    binaries=tess_binaries(),
    datas=[
        # English tessdata (required for OCR)
        ("/usr/share/tesseract-ocr/5/tessdata/eng.traineddata",
         "tesseract/tessdata"),
        ("/usr/share/tesseract-ocr/5/tessdata/osd.traineddata",
         "tesseract/tessdata"),
    ],
    hiddenimports=["PIL._imaging", "fitz._fitz"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="sf_reformat",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
