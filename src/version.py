# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Resolve the running application version.

``pyproject.toml`` is the single source of truth. Source runs read it
directly; PyInstaller builds read the generated ``version.json`` placed next
to the executable by the build script.
"""

from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

#: Environment override used by tests and custom builds.
VERSION_ENV = "STANZAWEAVER_VERSION"

#: Fallback when no version metadata can be found.
UNKNOWN_VERSION = "0.0.0"


def _read_json_version(path: Path) -> str | None:
    """Read a version from a ``version.json`` file.

    Args:
        path: Candidate version metadata file.

    Returns:
        Version string, or None when the file is missing or malformed.

    """
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("version")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _read_pyproject_version(path: Path) -> str | None:
    """Read the project version from ``pyproject.toml``.

    Args:
        path: Candidate pyproject path.

    Returns:
        Version string, or None when the file is missing or malformed.

    """
    try:
        data: Any = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError, tomllib.TOMLDecodeError:
        return None
    project = data.get("project")
    if not isinstance(project, dict):
        return None
    value = project.get("version")
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def get_version() -> str:
    """Return the current application version.

    Returns:
        Semantic version string, or ``0.0.0`` when metadata is unavailable.

    """
    override = os.environ.get(VERSION_ENV, "").strip()
    if override:
        return override
    if getattr(sys, "frozen", False):
        bases = [Path(sys.executable).resolve().parent]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bases.insert(0, Path(str(meipass)))
        for base in bases:
            bundled = _read_json_version(base / "version.json")
            if bundled:
                return bundled
        return UNKNOWN_VERSION
    source = _read_pyproject_version(
        Path(__file__).resolve().parents[1] / "pyproject.toml"
    )
    return source or UNKNOWN_VERSION
