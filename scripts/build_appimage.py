# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Build an AppImage from the PyInstaller onedir output."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
APP_DIR = DIST / "StanzaWeaver"
APPDIR = DIST / "StanzaWeaver.AppDir"
OUTPUT = DIST / "StanzaWeaver-x86_64.AppImage"


def build() -> Path:
    """Build the AppImage and return its path."""
    if not (APP_DIR / "StanzaWeaver").exists():
        raise FileNotFoundError("dist/StanzaWeaver/StanzaWeaver is missing")
    if APPDIR.exists():
        shutil.rmtree(APPDIR)
    payload = APPDIR / "usr" / "bin" / "StanzaWeaver"
    shutil.copytree(APP_DIR, payload)
    shutil.copy2(ROOT / "packaging" / "linux" / "AppRun", APPDIR / "AppRun")
    (APPDIR / "AppRun").chmod(0o755)
    shutil.copy2(
        ROOT / "packaging" / "linux" / "stanzaweaver.desktop",
        APPDIR / "stanzaweaver.desktop",
    )
    icon = ROOT / "assets" / "Franx.png"
    shutil.copy2(icon, APPDIR / "stanzaweaver.png")
    shutil.copy2(icon, APPDIR / ".DirIcon")
    tool = os.environ.get("APPIMAGETOOL", "appimagetool")
    env = os.environ.copy()
    env["ARCH"] = "x86_64"
    env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
    subprocess.run([tool, str(APPDIR), str(OUTPUT)], env=env, check=True)
    print(f"[appimage] built {OUTPUT}")
    return OUTPUT


def main() -> None:
    """Build the AppImage."""
    try:
        build()
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"[appimage] failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
