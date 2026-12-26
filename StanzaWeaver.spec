# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

# -*- mode: python ; coding: utf-8 -*-

import json
import os
import sys
import tomllib
from pathlib import Path

if sys.platform == 'win32':
    icon_file = 'assets/Franx.ico'
elif sys.platform == 'darwin':
    icon_file = 'assets/Franx.icns'
else:
    icon_file = None

_root = Path(SPECPATH)
with (_root / 'pyproject.toml').open('rb') as _handle:
    _version = tomllib.load(_handle)['project']['version']
_version_file = _root / 'build' / 'version.json'
_version_file.parent.mkdir(parents=True, exist_ok=True)
_version_file.write_text(
    json.dumps({'version': _version}, ensure_ascii=False) + '\n',
    encoding='utf-8',
)
from packaging.version import Version

_version_tuple = tuple(int(part) for part in Version(_version).release[:3]) + (0,)
_win_version_file = _root / 'build' / 'version_info.txt'
_win_version_file.write_text(
    "# UTF-8\n"
    "VSVersionInfo(\n"
    "  ffi=FixedFileInfo(\n"
    f"    filevers={_version_tuple},\n"
    f"    prodvers={_version_tuple},\n"
    "    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)\n"
    "  ),\n"
    "  kids=[StringFileInfo([StringTable('040904B0', [\n"
    "    StringStruct('CompanyName', 'xhdlphzr'),\n"
    "    StringStruct('FileDescription', 'StanzaWeaver'),\n"
    f"    StringStruct('FileVersion', '{_version}'),\n"
    "    StringStruct('InternalName', 'StanzaWeaver'),\n"
    "    StringStruct('OriginalFilename', 'StanzaWeaver.exe'),\n"
    "    StringStruct('ProductName', 'StanzaWeaver'),\n"
    f"    StringStruct('ProductVersion', '{_version}')])]),\n"
    "    VarFileInfo([VarStruct('Translation', [1033, 1200])])]\n"
    ")\n",
    encoding='utf-8',
)

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[('templates', 'templates'), ('static', 'static'), ('i18n', 'i18n'), ('bundled_data', 'bundled_data'), ('src/knowledge/schema.sql', 'src/knowledge'), (str(_version_file), '.')],
    hiddenimports=['engineio.async_drivers.threading', 'gevent'],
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
    [],
    exclude_binaries=True,
    name='StanzaWeaver',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    version=str(_win_version_file) if sys.platform == 'win32' else None,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[icon_file],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='StanzaWeaver',
)


if sys.platform == "darwin":
    _macos_deployment_target = os.environ.get('MACOSX_DEPLOYMENT_TARGET') or '14.0'
    app = BUNDLE(
        coll,
        name="StanzaWeaver.app",
        icon="assets/Franx.icns",
        bundle_identifier="com.stanzaweaver.app",
        version=_version,
        info_plist={
            'LSMinimumSystemVersion': _macos_deployment_target,
        },
    )
