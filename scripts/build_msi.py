# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Build a Windows MSI package from the PyInstaller onedir output.

Requires WiX Toolset 3.x (heat, candle, light) on PATH or in WIX_BIN.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
APP_DIR = DIST / "StanzaWeaver"
BUILD_DIR = ROOT / "build" / "msi"
PRODUCT_WXS = ROOT / "packaging" / "windows" / "Product.wxs"


def version() -> str:
    """Read the project version."""
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def msi_version() -> str:
    """Return a Windows Installer-compatible three-part version."""
    parsed = Version(version())
    return f"{parsed.major}.{parsed.minor}.{parsed.micro}"


def _tool(name: str) -> str:
    """Find a WiX tool."""
    found = shutil.which(name)
    if found:
        return found
    configured = os.environ.get("WIX_BIN")
    if configured:
        candidate = Path(configured) / f"{name}.exe"
        if candidate.exists():
            return str(candidate)
    raise FileNotFoundError(f"{name} not found; install WiX Toolset 3.x")


def build() -> Path:
    """Build the MSI and return its path."""
    if not (APP_DIR / "StanzaWeaver.exe").exists():
        raise FileNotFoundError("dist/StanzaWeaver/StanzaWeaver.exe is missing")
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    app_files = BUILD_DIR / "AppFiles.wxs"
    subprocess.run(
        [
            _tool("heat"),
            "dir",
            str(APP_DIR),
            "-cg",
            "AppFiles",
            "-dr",
            "INSTALLFOLDER",
            "-gg",
            "-srd",
            "-sfrag",
            "-sreg",
            "-scom",
            "-arch",
            "x64",
            "-out",
            str(app_files),
        ],
        cwd=ROOT,
        check=True,
    )
    # heat emits Source="SourceDir\..." paths. Resolve them to the absolute
    # PyInstaller output so light does not depend on its working directory.
    generated = app_files.read_text(encoding="utf-8")
    generated = generated.replace('Source="SourceDir\\', f'Source="{APP_DIR}\\')
    # heat does not mark every harvested component as 64-bit on all WiX 3
    # versions. Force Win64 on components so ICE80 accepts them under
    # ProgramFiles64Folder.
    generated = generated.replace('Win64="no"', 'Win64="yes"')
    generated = re.sub(
        r"<Component\b(?![^>]*\bWin64=)",
        '<Component Win64="yes"',
        generated,
    )
    app_files.write_text(generated, encoding="utf-8")
    subprocess.run(
        [
            _tool("candle"),
            "-ext",
            "WixUIExtension",
            f"-dProductVersion={msi_version()}",
            f"-dIconPath={ROOT / 'assets' / 'Franx.ico'}",
            "-out",
            str(BUILD_DIR / "Product.wixobj"),
            str(PRODUCT_WXS),
        ],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [
            _tool("candle"),
            "-ext",
            "WixUIExtension",
            "-out",
            str(BUILD_DIR / "AppFiles.wixobj"),
            str(app_files),
        ],
        cwd=ROOT,
        check=True,
    )
    output = DIST / f"StanzaWeaver-{version()}.msi"
    subprocess.run(
        [
            _tool("light"),
            "-ext",
            "WixUIExtension",
            "-cultures:en-us",
            "-out",
            str(output),
            str(BUILD_DIR / "Product.wixobj"),
            str(BUILD_DIR / "AppFiles.wixobj"),
        ],
        cwd=ROOT,
        check=True,
    )
    print(f"[msi] built {output}")
    return output


def main() -> None:
    """Build the MSI."""
    try:
        build()
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"[msi] failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
