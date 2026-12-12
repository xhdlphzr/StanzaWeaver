# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Build the single-file StanzaWeaver uninstaller."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC_FILE = ROOT / "uninstaller" / "StanzaWeaverUninstaller.spec"


def build() -> None:
    """Build the uninstaller with PyInstaller."""
    print("[uninstaller] building")
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", str(SPEC_FILE), "--clean", "--noconfirm"],
        cwd=ROOT,
        check=True,
    )


def main() -> None:
    """Build the uninstaller executable."""
    build()


if __name__ == "__main__":
    main()
