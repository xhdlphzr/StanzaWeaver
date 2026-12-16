# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Generate per-platform SHA256SUMS files for release assets."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path


def _digest(path: Path) -> str:
    """Hash a file in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    """Write SHA256SUMS-<RUNNER_OS> for built StanzaWeaver assets."""
    dist = Path("dist")
    lines = []
    for path in sorted(dist.iterdir()):
        if (
            path.is_file()
            and path.name.startswith("StanzaWeaver")
            and not path.name.startswith("SHA256SUMS")
        ):
            lines.append(f"{_digest(path)}  {path.name}")
    output = dist / f"SHA256SUMS-{os.environ['RUNNER_OS']}"
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[checksums] wrote {output}")


if __name__ == "__main__":
    main()
