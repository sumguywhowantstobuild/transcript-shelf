# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec (6.22.x): one onedir folder, two programs sharing its _internal\ folder.
#   TranscriptShelf.exe the window (no console); starts at the package's own __main__.py, which also routes the
#                       command words, --open-outside (proc.open_outside starts the running program with it) and the
#                       uninstaller's --cleanup (no console to hide, so its message boxes are seen)
#   tshelf.exe          the command (console), for automations and sessions; it deletes nothing of the tool's data
# Run from build.ps1:  pyinstaller --noconfirm --distpath <dist> --workpath <work> packaging\transcriber.spec -- --icon <ico>
# (the icon file build.ps1 drew with app_icon.py; the installer takes the same file)
import argparse
import sys
from pathlib import Path

SPEC_DIR = Path(SPECPATH).resolve()  # SPECPATH and workpath are given to a spec by PyInstaller
SRC = SPEC_DIR.parent / "src"
PACKAGE = SRC / "study_transcriber"
sys.path.insert(0, str(SPEC_DIR))

import bundle_files  # the package files and where they go (tests/test_packaging.py checks the same list)
import version_info  # the version resource, written from _version.py

VERSION_RESOURCE = Path(workpath) / "version_info.txt"
version_info.write(VERSION_RESOURCE)

_args = argparse.ArgumentParser(prog="transcriber.spec")
_args.add_argument("--icon", required=True, help="the program's icon file, drawn by app_icon.py")
ICON = Path(_args.parse_args().icon).resolve()
if not ICON.is_file():
    raise SystemExit(f"the icon file is missing: {ICON}")

APP_ENTRY = "__main__"  # the script names PyInstaller gives the two entry files
CLI_ENTRY = "cli_entry"

analysis = Analysis(
    [str(PACKAGE / "__main__.py"), str(SPEC_DIR / "cli_entry.py")],
    pathex=[str(SRC)],
    binaries=[],
    datas=bundle_files.datas(PACKAGE),
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(analysis.pure)

# One analysis, one set of files, one archive: each program gets its own entry script (and the shared start-up hooks).
app_scripts = [script for script in analysis.scripts if script[0] != CLI_ENTRY]
cli_scripts = [script for script in analysis.scripts if script[0] != APP_ENTRY]

app_exe = EXE(
    pyz,
    app_scripts,
    [],
    exclude_binaries=True,
    name='TranscriptShelf',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    contents_directory='_internal',
    version=str(VERSION_RESOURCE),
    icon=str(ICON),
)
cli_exe = EXE(
    pyz,
    cli_scripts,
    [],
    exclude_binaries=True,
    name='tshelf',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    contents_directory='_internal',
    version=str(VERSION_RESOURCE),
    icon=str(ICON),
)
collected = COLLECT(
    app_exe,
    cli_exe,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=False,
    name='TranscriptShelf',
)
