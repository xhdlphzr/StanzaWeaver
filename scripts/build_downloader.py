# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Generate downloader version metadata and build the one-file executable.

``pyproject.toml`` is the single source of truth. The build step copies its
version into ``downloader/version.json`` and then runs PyInstaller. Source
runs of the downloader still read ``pyproject.toml`` directly.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "downloader" / "version.json"
SPEC_FILE = ROOT / "downloader" / "StanzaWeaverDownloader.spec"


def project_version() -> str:
    """Read the project version from ``pyproject.toml``.

    Returns:
        Version string.

    Raises:
        TypeError: When the file or version field is missing.

    """
    with (ROOT / "pyproject.toml").open("rb") as handle:
        data = tomllib.load(handle)
    project = data.get("project")
    if not isinstance(project, dict):
        raise TypeError("pyproject.toml has no [project] table")
    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        raise TypeError("pyproject.toml has no project.version")
    return version.strip()


def write_version_file(version: str) -> None:
    """Write the version file embedded in the downloader.

    Args:
        version: Project version.

    """
    VERSION_FILE.write_text(
        json.dumps({"version": version}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def build() -> None:
    """Build the downloader with PyInstaller."""
    version = project_version()
    write_version_file(version)
    print(f"[downloader] building version {version}")
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", str(SPEC_FILE), "--clean", "--noconfirm"],
        cwd=ROOT,
        check=True,
    )


def main() -> None:
    """Parse arguments and generate metadata or build the executable."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--generate-only",
        action="store_true",
        help="only write downloader/version.json",
    )
    args = parser.parse_args()
    if args.generate_only:
        write_version_file(project_version())
        print(f"[downloader] wrote {VERSION_FILE}")
        return
    build()


if __name__ == "__main__":
    main()
