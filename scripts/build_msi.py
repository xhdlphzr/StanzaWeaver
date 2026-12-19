# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Build a Windows MSI package with WiX Toolset 7."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
APP_DIR = DIST / "StanzaWeaver"
PRODUCT_WXS = ROOT / "packaging" / "windows" / "Product.wxs"


def version() -> str:
    """Read the project version."""
    with (ROOT / "pyproject.toml").open("rb") as handle:
        return str(tomllib.load(handle)["project"]["version"])


def msi_version() -> str:
    """Return a monotonically ordered three-part MSI ProductVersion.

    Windows Installer allows only three numeric fields, so the build field
    encodes ``micro * 1000 + prerelease rank``: alpha 1xx, beta 2xx,
    rc 3xx, dev 0xx, and final 999. This keeps rc2 < rc3 < final and
    6.6.0 < 6.6.1 while preventing older RCs from downgrading newer ones.
    """
    parsed = Version(version())
    if parsed.pre is not None:
        tag, number = parsed.pre
        rank = {"a": 100, "b": 200, "rc": 300}.get(tag, 400) + min(int(number or 0), 99)
    elif parsed.dev is not None:
        rank = min(int(parsed.dev), 99)
    else:
        rank = 999
    build = min(parsed.micro * 1000 + rank, 65535)
    return f"{parsed.major}.{parsed.minor}.{build}"


def _wix() -> str:
    """Find the WiX CLI."""
    found = shutil.which("wix")
    if found:
        return found
    candidate = Path.home() / ".dotnet" / "tools" / "wix.exe"
    if candidate.exists():
        return str(candidate)
    candidate = Path.home() / ".dotnet" / "tools" / "wix"
    if candidate.exists():
        return str(candidate)
    raise FileNotFoundError("wix not found; install WiX Toolset 7")


def _license_rtf() -> Path:
    """Create an RTF license file for the WiX UI license page."""
    build_dir = ROOT / "build" / "msi"
    build_dir.mkdir(parents=True, exist_ok=True)
    output = build_dir / "LICENSE.rtf"
    lines = (ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()
    body = []
    for line in lines:
        escaped = line.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
        body.append(escaped + "\\par" if escaped else "\\par")
    output.write_text(
        "{\\rtf1\\ansi\\deff0{\\fonttbl{\\f0 Segoe UI;}}\\fs18 " + "".join(body) + "}",
        encoding="ascii",
        errors="replace",
    )
    return output


def build() -> Path:
    """Build the MSI and return its path."""
    if not (APP_DIR / "StanzaWeaver.exe").exists():
        raise FileNotFoundError("dist/StanzaWeaver/StanzaWeaver.exe is missing")
    output = DIST / f"StanzaWeaver-Windows-{version()}.msi"
    subprocess.run(
        [
            _wix(),
            "build",
            "-acceptEula",
            "wix7",
            "-ext",
            "WixToolset.UI.wixext",
            str(PRODUCT_WXS),
            "-arch",
            "x64",
            "-o",
            str(output),
            "-d",
            f"ProductVersion={msi_version()}",
            "-d",
            f"SourceDir={APP_DIR}",
            "-d",
            f"IconPath={ROOT / 'assets' / 'Franx.ico'}",
            "-d",
            f"LicensePath={_license_rtf()}",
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
