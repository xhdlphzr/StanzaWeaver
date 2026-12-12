# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Split a PyInstaller application build into core/UI release components.

The full application archive remains the fallback; this output lets the
downloader update only the components whose content changed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ui_relative_paths(app_dir: Path) -> set[Path]:
    """Find UI data directories inside the packaged application.

    Args:
        app_dir: Packaged application directory.

    Returns:
        Relative paths considered UI resources.
    """
    candidates = [
        app_dir / "_internal" / "templates",
        app_dir / "_internal" / "static",
        app_dir / "_internal" / "i18n",
        app_dir / "templates",
        app_dir / "static",
        app_dir / "i18n",
    ]
    return {path.relative_to(app_dir) for path in candidates if path.exists()}


def _is_ui(relative: Path, ui_paths: set[Path]) -> bool:
    return any(relative == base or base in relative.parents for base in ui_paths)


def _zip_tree(source: Path, files: list[Path], destination: Path) -> None:
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative in files:
            archive.write(source / relative, relative.as_posix())


def build_components(
    app_dir: Path, platform: str, output: Path, version: str = ""
) -> Path:
    """Build core/UI component archives and a manifest.

    Args:
        app_dir: PyInstaller onedir output.
        platform: CI platform name.
        output: Directory for component archives.
        version: Release version stored in the manifest.

    Returns:
        Manifest path.
    """
    if not app_dir.is_dir():
        raise FileNotFoundError(app_dir)
    output.mkdir(parents=True, exist_ok=True)
    ui_paths = _ui_relative_paths(app_dir)
    if not ui_paths:
        raise RuntimeError("No UI resource directories found in app build")
    all_files = [
        path.relative_to(app_dir) for path in app_dir.rglob("*") if path.is_file()
    ]
    ui_files = [path for path in all_files if _is_ui(path, ui_paths)]
    core_files = [path for path in all_files if not _is_ui(path, ui_paths)]
    if not ui_files or not core_files:
        raise RuntimeError("Component split produced an empty component")

    component_specs = [
        ("core", core_files),
        ("ui", ui_files),
    ]
    components: list[dict[str, object]] = []
    for name, files in component_specs:
        archive = output / f"StanzaWeaver-{platform}-{name}.zip"
        _zip_tree(app_dir, files, archive)
        components.append(
            {
                "name": name,
                "digest": _sha256(archive),
                "assets": [archive.name],
            }
        )
    manifest = output / f"StanzaWeaver-{platform}-components.json"
    manifest.write_text(
        json.dumps(
            {"schema": 1, "version": version, "components": components},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> None:
    """Parse arguments and build components."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", required=True)
    parser.add_argument("--app-dir", type=Path, default=ROOT / "dist" / "StanzaWeaver")
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "components")
    parser.add_argument("--version", default="")
    args = parser.parse_args()
    version = args.version
    if not version:
        with (ROOT / "pyproject.toml").open("rb") as handle:
            version = str(tomllib.load(handle)["project"]["version"])
    manifest = build_components(
        args.app_dir, args.platform, args.output, version=version
    )
    print(manifest)


if __name__ == "__main__":
    main()
