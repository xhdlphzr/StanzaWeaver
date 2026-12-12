# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

# -*- mode: python ; coding: utf-8 -*-

"""PyInstaller spec for the standalone StanzaWeaver downloader."""

import sys
from pathlib import Path

root = Path(SPECPATH).parent
version_json = root / "downloader" / "version.json"
datas = [(str(version_json), ".")] if version_json.exists() else []
for icon_name in ("Franx.png", "Franx.ico", "Franx.icns"):
    icon_path = root / "assets" / icon_name
    if icon_path.exists():
        datas.append((str(icon_path), "assets"))
icon_file = {
    "win32": root / "assets" / "Franx.ico",
    "darwin": root / "assets" / "Franx.icns",
}.get(sys.platform)

a = Analysis(
    [str(root / "downloader" / "main.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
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
    name="StanzaWeaver-Downloader",
    debug=False,
    uac_admin=sys.platform == "win32",
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # Keep macOS/Linux as a raw single-file executable; Windows hides the console.
    console=sys.platform != "win32",
    icon=[str(icon_file)] if icon_file and icon_file.exists() else None,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
