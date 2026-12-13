# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Create a DMG from the signed macOS .app bundle."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
APP = DIST / "StanzaWeaver.app"
OUTPUT = DIST / "StanzaWeaver.dmg"


def main() -> None:
    """Build the DMG."""
    if not APP.is_dir():
        raise SystemExit(f"missing app bundle: {APP}")
    subprocess.run(
        [
            "hdiutil",
            "create",
            "-volname",
            "StanzaWeaver",
            "-srcfolder",
            str(APP),
            "-ov",
            "-format",
            "UDZO",
            str(OUTPUT),
        ],
        check=True,
    )
    print(f"[dmg] built {OUTPUT}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        print(f"[dmg] failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
