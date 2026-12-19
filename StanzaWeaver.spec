# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

# -*- mode: python ; coding: utf-8 -*-

import json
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

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=[],
    datas=[('templates', 'templates'), ('static', 'static'), ('i18n', 'i18n'), ('src/knowledge/schema.sql', 'src/knowledge'), (str(_version_file), '.')],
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
    app = BUNDLE(
        coll,
        name="StanzaWeaver.app",
        icon="assets/Franx.icns",
        bundle_identifier="com.stanzaweaver.app",
    )
