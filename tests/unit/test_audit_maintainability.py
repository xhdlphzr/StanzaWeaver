# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for maintainability audit findings."""

from __future__ import annotations

import gzip
import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_builder() -> Any:
    """Load the snapshot builder script as a test module."""
    spec = importlib.util.spec_from_file_location(
        "build_lexicon_snapshots_test",
        ROOT / "scripts" / "build_lexicon_snapshots.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Response:
    """Minimal urlopen response double for GET and HEAD calls."""

    def __init__(
        self, data: bytes = b"", headers: dict[str, str] | None = None
    ) -> None:
        self._data = data
        self.headers = headers or {}

    def read(self) -> bytes:
        """Return the response body."""
        return self._data

    def __enter__(self) -> Self:
        """Enter the response context."""
        return self

    def __exit__(self, *_args: object) -> None:
        """Exit the response context."""
        return


def test_snapshot_date_comes_from_current_utc_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The snapshot date helper is not pinned to a release date."""
    module = _load_builder()

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Self:
            assert tz is UTC
            return cls(2031, 5, 6, 23, 0, tzinfo=tz)

    monkeypatch.setattr(module, "datetime", _FrozenDateTime)
    assert module._snapshot_date() == "2031-05-06"


def test_snapshot_builder_uses_dynamic_manifest_and_cc_cedict_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refreshing snapshots stamps today's date and matching zh version."""
    module = _load_builder()
    output = tmp_path / "bundled_data"
    monkeypatch.setattr(module, "OUTPUT", output)
    monkeypatch.setattr(module, "_snapshot_date", lambda: "2031-05-06")
    monkeypatch.setattr(
        module,
        "DATASETS",
        {key: module.DATASETS[key] for key in ("zh", "fr")},
    )
    zh_raw = gzip.compress(b"cedict-data", mtime=0)

    def _fake_fetch(url: str, *, method: str = "GET") -> _Response:
        if method == "HEAD":
            return _Response(headers={"ETag": "v1", "Content-Length": "11"})
        if "mdbg" in url:
            return _Response(data=zh_raw)
        return _Response(data=b"lexique-data")

    monkeypatch.setattr(module, "_fetch", _fake_fetch)
    module.main()
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["generated_at"] == "2031-05-06"
    assert manifest["datasets"]["zh"]["version"] == "snapshot-2031-05-06"
    assert manifest["datasets"]["zh"]["remote_key"] == "v1|11"
    assert manifest["datasets"]["fr"]["version"] == "Lexique382"
    assert (output / "zh" / "cedict.txt.gz").read_bytes() == zh_raw
    fr_stored = (output / "fr" / "lexique382.tsv.gz").read_bytes()
    assert gzip.decompress(fr_stored) == b"lexique-data"
    assert (output / "licenses" / "CC-CEDICT.txt").is_file()
