# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for bundled lexicon snapshots, imports, and update checks."""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
import threading
import time
import urllib.error
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, Self

import pytest

from src.knowledge import importer, lexicon_updates, vocabulary

ROOT = Path(__file__).resolve().parents[2]


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _entry(
    name: str,
    file: str,
    raw: bytes,
    logical: bytes,
    *,
    compression: str = "gzip",
    remote_compression: str | None = None,
    update_url: str | None = None,
    remote_key: str | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "file": file,
        "compression": compression,
        "sha256": _digest(raw),
        "size": len(raw),
        "content_sha256": _digest(logical),
        "content_size": len(logical),
        "source_url": "https://example.test/" + file,
        "update_url": update_url,
        "remote_compression": remote_compression,
        "remote_key": remote_key,
        "version": "v1",
        "license": "MIT",
    }


def _write_bundle(
    root: Path, entries: dict[str, dict[str, Any]], payloads: dict[str, bytes]
) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for lang, entry in entries.items():
        if lang not in payloads:
            continue
        path = root / entry["file"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payloads[lang])
    (root / "manifest.json").write_text(
        json.dumps({"schema": 1, "datasets": entries}), encoding="utf-8"
    )


@pytest.fixture()
def temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the vocabulary DB at an isolated temporary database."""
    db = tmp_path / "vocab.db"
    monkeypatch.setattr(vocabulary, "_DB_PATH", db)
    vocabulary.init_db()
    return db


@pytest.fixture()
def update_state(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Replace the module-level lexicon update state with a fresh mapping."""
    state: dict[str, Any] = {
        "updating": False,
        "checking": False,
        "checked_at": 0.0,
        "available": {},
        "last_error": "",
    }
    monkeypatch.setattr(lexicon_updates, "_LEXICON_STATE", state)
    return state


def test_bundled_snapshot_manifest_is_complete_and_matches_files() -> None:
    """Shipping manifest hashes, license notices, and updates are configured."""
    root = ROOT / "bundled_data"
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    datasets = manifest["datasets"]
    assert set(datasets) == {"zh", "en", "fr", "it", "la"}
    for entry in datasets.values():
        file = root / entry["file"]
        assert file.is_file()
        raw = file.read_bytes()
        assert len(raw) == entry["size"]
        assert _digest(raw) == entry["sha256"]
        assert len(entry["content_sha256"]) == 64
        assert entry["content_size"] > 0
        assert entry["license"] in ("CC-BY-SA-4.0", "CC-BY-SA-3.0", "BSD-2-Clause")
        notice = root / "licenses" / f"{entry['name']}.txt"
        assert notice.is_file()
        assert entry["source_url"] in notice.read_text(encoding="utf-8")
    for entry in datasets.values():
        assert entry["update_url"]
        assert entry["remote_key"]


def test_snapshot_cache_read_write_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_db: Path
) -> None:
    """Bundled snapshots load verified; overrides atomically replace and restore."""
    root = tmp_path / "bundle"
    raw = b"snapshot-bytes"
    entry = _entry(
        "CC-CEDICT",
        "zh/cedict.txt.gz",
        raw,
        raw,
        update_url="https://example.test/zh.gz",
        remote_key="old-key",
    )
    _write_bundle(root, {"zh": entry}, {"zh": raw})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)

    meta = importer._active_snapshot_meta("zh")
    assert meta is not None and meta["source"] == "bundled"
    assert importer.snapshot_update_key("zh") == "old-key"
    assert importer._load_dataset_raw("zh") == raw
    assert importer._snapshot_version("zh") == _digest(raw)

    assert importer.save_snapshot_override("zh", b"new-bytes", "new-key") is True
    assert importer._load_dataset_raw("zh") == b"new-bytes"
    assert importer.snapshot_update_key("zh") == "new-key"
    assert importer._snapshot_version("zh") == _digest(b"new-bytes")

    # A corrupt override or a release upgrade (different base sha) falls back.
    data_path, sidecar_path = importer._override_paths("zh", entry)
    data_path.write_bytes(b"tampered")
    assert importer._active_snapshot_meta("zh")["source"] == "bundled"  # type: ignore[index]
    assert importer._load_dataset_raw("zh") == raw
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    sidecar["base_sha256"] = "different"
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")
    assert importer._active_snapshot_meta("zh")["source"] == "bundled"  # type: ignore[index]
    sidecar_path.write_text("not json", encoding="utf-8")
    assert importer._active_snapshot_meta("zh")["source"] == "bundled"  # type: ignore[index]

    importer.remove_snapshot_override("zh")
    assert not data_path.exists() and not sidecar_path.exists()
    assert importer._load_dataset_raw("zh") == raw

    # Missing/corrupt bundle paths and manifest fall back without raising.
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", tmp_path / "missing")
    assert importer._read_manifest() == {}
    assert importer._active_snapshot_meta("zh") is None
    assert importer._load_dataset_raw("zh") is None
    assert importer.snapshot_update_key("zh") is None
    assert importer.save_snapshot_override("zh", raw, "k") is False
    importer.remove_snapshot_override("zh")

    bad = tmp_path / "bad-bundle"
    bad.mkdir()
    (bad / "manifest.json").write_text('{"datasets": {"zh": "bad"}}', encoding="utf-8")
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", bad)
    assert importer._active_snapshot_meta("zh") is None
    assert importer._load_dataset_raw("zh") is None
    assert importer.save_snapshot_override("zh", raw, "k") is False

    bad_entry = dict(entry)
    bad_entry["file"] = "zh/missing.gz"
    _write_bundle(bad, {"zh": bad_entry}, {})
    assert importer._active_snapshot_meta("zh") is None
    assert importer._load_dataset_raw("zh") is None

    corrupt_root = tmp_path / "corrupt-bundle"
    _write_bundle(corrupt_root, {"zh": entry}, {"zh": b"wrong-sha"})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", corrupt_root)
    assert importer._load_dataset_raw("zh") is None

    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    monkeypatch.setattr(
        Path,
        "write_bytes",
        lambda self, data: (_ for _ in ()).throw(OSError("disk full")),
    )
    assert importer.save_snapshot_override("zh", raw, "k") is False


def test_bundled_importers_use_snapshots_and_invalidate_on_version_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_db: Path
) -> None:
    """All five importers parse local snapshots and re-import newer snapshots."""
    root = tmp_path / "bundle"
    zh_text = "舊 旧 [jiu4] /old/\n新 新 [xin1] /new/\n"
    en_text = "CAT  K AE1 T\n"
    fr_text = "ortho\tnbsyl\tphon\nchat\t1\tʃa\n"
    it_xml = (
        b"<glawi><article><title>casa</title><definitions><gloss><txt>home</txt>"
        b"</gloss></definitions></article></glawi>"
    )
    la_text = "arma weapon\n"
    payloads = {
        "zh": gzip.compress(zh_text.encode(), mtime=0),
        "en": gzip.compress(en_text.encode(), mtime=0),
        "fr": gzip.compress(fr_text.encode(), mtime=0),
        "it": bz2.compress(it_xml),
        "la": gzip.compress(la_text.encode(), mtime=0),
    }
    entries = {
        "zh": _entry("CC-CEDICT", "zh/cedict.txt.gz", payloads["zh"], zh_text.encode()),
        "en": _entry("CMUdict", "en/cmudict.txt.gz", payloads["en"], en_text.encode()),
        "fr": _entry(
            "Lexique382", "fr/lexique382.tsv.gz", payloads["fr"], fr_text.encode()
        ),
        "it": _entry(
            "GLAW-IT",
            "it/glawit.xml.bz2",
            payloads["it"],
            it_xml,
            compression="bz2",
        ),
        "la": _entry(
            "Lewis-Short", "la/lewis-short.txt.gz", payloads["la"], la_text.encode()
        ),
    }
    _write_bundle(root, entries, payloads)
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    monkeypatch.setattr(
        importer,
        "_download_bytes",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network used")),
    )
    monkeypatch.setattr(
        importer,
        "_download_text",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network used")),
    )

    assert importer._import_chinese() is True
    assert importer._import_english() is True
    assert importer._import_french() is True
    assert importer._import_italian() is True
    assert importer._import_latin() is True
    assert vocabulary.word_count("zh") == 2
    assert vocabulary.word_count("en") == 1
    assert vocabulary.word_count("fr") == 1
    assert vocabulary.word_count("it") == 1
    assert vocabulary.word_count("la") == 1
    # Second run skips because the snapshot version is recorded and matches.
    assert importer._import_chinese() is True

    # Updating the bundled snapshot hash invalidates the imported dataset.
    zh_text2 = "新 新 [xin1] /newer/\n"
    new_raw = gzip.compress(zh_text2.encode(), mtime=0)
    entries["zh"] = _entry("CC-CEDICT", "zh/cedict.txt.gz", new_raw, zh_text2.encode())
    _write_bundle(root, {"zh": entries["zh"]}, {"zh": new_raw})
    assert importer._import_chinese() is True
    rows = vocabulary.search_words("zh", limit=10)
    assert [row["text"] for row in rows] == ["新"]


def test_corrupt_snapshots_return_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, temp_db: Path
) -> None:
    """Corrupt compressed snapshots fail import without touching word data."""
    bad_raw = b"not-valid-compression"
    entries = {
        "zh": _entry("CC-CEDICT", "zh/a.gz", bad_raw, b"x"),
        "en": _entry("CMUdict", "en/a.gz", bad_raw, b"x"),
        "fr": _entry("Lexique382", "fr/a.gz", bad_raw, b"x"),
        "la": _entry("Lewis-Short", "la/a.gz", bad_raw, b"x"),
    }
    root = tmp_path / "bad"
    _write_bundle(root, entries, {lang: bad_raw for lang in entries})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    assert importer._import_chinese() is False
    assert importer._import_english() is False
    assert importer._import_french() is False
    assert importer._import_latin() is False

    # Italian malformed XML snapshot also returns False.
    it_raw = bz2.compress(b"<glawi><article><title>x")
    it_entry = _entry("GLAW-IT", "it/a.bz2", it_raw, b"x", compression="bz2")
    _write_bundle(root, {"it": it_entry}, {"it": it_raw})
    assert importer._import_italian() is False


def test_cmudict_text_parser_skips_comments_and_merges_variants() -> None:
    """CMUdict parser ignores comments/short lines and merges variant keys."""
    parsed = importer._parse_cmudict_text(
        ";;; comment\n\nBAD\nWORD(1)  W ER1 D\nWORD(2) W ER0 D\n"
    )
    assert parsed == {"word": [("W", "ER1", "D"), ("W", "ER0", "D")]}


def _set_state(state: dict[str, Any], available: dict[str, dict[str, str]]) -> None:
    state["available"] = available
    state["checked_at"] = time.time()
    state["last_error"] = ""


def test_remote_key_and_check_updates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
    update_state: dict[str, Any],
) -> None:
    """Remote header fingerprints drive update availability with throttling."""
    root = tmp_path / "bundle"
    raw = gzip.compress(b"data", mtime=0)
    entries = {
        "zh": _entry(
            "CC-CEDICT",
            "zh/a.gz",
            raw,
            b"data",
            update_url="https://example.test/zh",
            remote_key="zh-old",
        ),
        "fr": _entry(
            "Lexique382",
            "fr/a.gz",
            raw,
            b"data",
            update_url="https://example.test/fr",
            remote_key="fr-same",
        ),
        "it": _entry(
            "GLAW-IT",
            "it/a.bz2",
            raw,
            b"data",
            compression="bz2",
            update_url="https://example.test/it",
            remote_key="it-old",
        ),
        "en": _entry("CMUdict", "en/a.gz", raw, b"data"),
    }
    _write_bundle(root, entries, {lang: raw for lang in entries})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    calls: list[str] = []

    class _Resp:
        def __init__(self, headers: dict[str, str]) -> None:
            self.headers = headers

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def _fake_urlopen(request: Any, **_kwargs: Any) -> Any:
        calls.append(str(request.full_url))
        if request.full_url.endswith("/zh"):
            return _Resp(
                {"ETag": '"new"', "Last-Modified": "today", "Content-Length": "1"}
            )
        if request.full_url.endswith("/fr"):
            return _Resp({})
        raise urllib.error.URLError("offline")

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    status = lexicon_updates.check_lexicon_updates(force=True)
    assert status["update_available"] is True
    assert [item["code"] for item in status["languages"]] == ["zh"]
    assert status["checked"] is True
    assert calls == [
        "https://example.test/zh",
        "https://example.test/fr",
        "https://example.test/it",
    ]

    # Cached result avoids remote requests; force checks again.
    monkeypatch.setattr(
        lexicon_updates,
        "_remote_key",
        lambda url: "zh-even-newer" if url.endswith("/zh") else None,
    )
    cached = lexicon_updates.check_lexicon_updates(force=False)
    assert [item["code"] for item in cached["languages"]] == ["zh"]
    forced = lexicon_updates.check_lexicon_updates(force=True)
    assert forced["languages"][0]["code"] == "zh"
    assert forced["last_error"] == ""
    # When a later remote check fails, the previously available zh remains.
    monkeypatch.setattr(lexicon_updates, "_remote_key", lambda _url: None)
    kept = lexicon_updates.check_lexicon_updates(force=True)
    assert kept["update_available"] is True
    assert len(calls) == 3

    # Missing headers or network failures return None from _remote_key.
    class _NoHeaders:
        headers: ClassVar[dict[str, str]] = {}

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_k: _NoHeaders())
    assert lexicon_updates._remote_key("https://example.test/x") is None
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("offline")),
    )
    assert lexicon_updates._remote_key("https://example.test/x") is None


def test_prepare_snapshot_formats() -> None:
    """Remote payloads are stored as-is or recompressed to the bundle format."""
    raw = b"hello"
    assert (
        lexicon_updates._prepare_snapshot(
            {"remote_compression": "gzip", "compression": "gzip"}, raw
        )
        == raw
    )
    prepared = lexicon_updates._prepare_snapshot(
        {"remote_compression": "none", "compression": "gzip"}, raw
    )
    assert prepared is not None and gzip.decompress(prepared) == raw
    assert (
        lexicon_updates._prepare_snapshot(
            {"remote_compression": "none", "compression": "none"}, raw
        )
        == raw
    )
    assert (
        lexicon_updates._prepare_snapshot(
            {"remote_compression": "bz2", "compression": "gzip"}, raw
        )
        is None
    )
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w") as archive:
        archive.writestr("cmudict/cmudict", b"WORD W ER1 D\n")
    prepared_cmudict = lexicon_updates._prepare_snapshot(
        {"remote_compression": "zip-cmudict", "compression": "gzip"},
        zip_buffer.getvalue(),
    )
    assert prepared_cmudict is not None
    assert gzip.decompress(prepared_cmudict) == b"WORD W ER1 D\n"
    assert (
        lexicon_updates._prepare_snapshot(
            {"remote_compression": "zip-cmudict", "compression": "gzip"},
            b"not a zip",
        )
        is None
    )


def test_prepare_snapshot_zip_cmudict_enforces_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CMUdict zip members are streamed with a hard decompression limit."""
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w") as archive:
        archive.writestr("cmudict/cmudict", b"123456")
    payload = zip_buffer.getvalue()
    entry = {"remote_compression": "zip-cmudict", "compression": "gzip"}
    monkeypatch.setattr(importer, "MAX_DECOMPRESSED_BYTES", 5)
    assert lexicon_updates._prepare_snapshot(entry, payload) is None
    monkeypatch.setattr(importer, "MAX_DECOMPRESSED_BYTES", 6)
    prepared = lexicon_updates._prepare_snapshot(entry, payload)
    assert prepared is not None and gzip.decompress(prepared) == b"123456"


def test_oversized_zip_cmudict_update_keeps_previous_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
) -> None:
    """An oversized zip update fails before replacing the active snapshot."""
    root = tmp_path / "bundle"
    bundled = gzip.compress(b"BASE B EY1 S\n", mtime=0)
    entry = _entry(
        "CMUdict",
        "en/cmudict.txt.gz",
        bundled,
        b"BASE B EY1 S\n",
        remote_compression="zip-cmudict",
        update_url="https://example.test/cmudict.zip",
        remote_key="base-key",
    )
    _write_bundle(root, {"en": entry}, {"en": bundled})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    old_override = gzip.compress(b"OLD OW1 L D\n", mtime=0)
    assert importer.save_snapshot_override("en", old_override, "old-key") is True
    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, "w") as archive:
        archive.writestr("cmudict/cmudict", b"X" * 1024)
    monkeypatch.setattr(
        importer, "_download_bytes", lambda *_a, **_k: zip_buffer.getvalue()
    )
    monkeypatch.setattr(importer, "MAX_DECOMPRESSED_BYTES", 128)
    assert lexicon_updates._apply_one("en", {"remote_key": "new-key"}, entry) is False
    assert importer._load_dataset_raw("en") == old_override
    assert importer.snapshot_update_key("en") == "old-key"
    meta = importer._active_snapshot_meta("en")
    assert meta is not None
    assert meta["source"] == "update"


def test_update_available_lexicon_applies_download_and_reimports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
    update_state: dict[str, Any],
) -> None:
    """A successful update writes user cache, reimports, and clears availability."""
    root = tmp_path / "bundle"
    old_text = "舊 旧 [jiu4] /old/\n"
    old_raw = gzip.compress(old_text.encode(), mtime=0)
    entry = _entry(
        "CC-CEDICT",
        "zh/cedict.txt.gz",
        old_raw,
        old_text.encode(),
        update_url="https://example.test/zh.gz",
        remote_compression="gzip",
        remote_key="old-key",
    )
    _write_bundle(root, {"zh": entry}, {"zh": old_raw})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    assert importer._import_chinese() is True
    assert [row["text"] for row in vocabulary.search_words("zh", limit=10)] == ["旧"]

    new_text = "新 新 [xin1] /new/\n"
    new_raw = gzip.compress(new_text.encode(), mtime=0)
    monkeypatch.setattr(
        importer,
        "_download_bytes",
        lambda *_a, **_k: new_raw,
    )
    _set_state(
        update_state,
        {
            "zh": {
                "code": "zh",
                "name": "CC-CEDICT",
                "version": "v1",
                "remote_key": "new-key",
            }
        },
    )
    result = lexicon_updates.update_available_lexicons()
    assert result["updating"] is False
    assert result["update_available"] is False
    assert result["last_error"] == ""
    assert [row["text"] for row in vocabulary.search_words("zh", limit=10)] == ["新"]
    assert importer._active_snapshot_meta("zh")["source"] == "update"  # type: ignore[index]
    assert importer.snapshot_update_key("zh") == "new-key"

    # A second update that fails to import restores the previous override file.
    newer_text = "又 又 [you4] /again/\n"
    newer_raw = gzip.compress(newer_text.encode(), mtime=0)
    monkeypatch.setattr(importer, "_download_bytes", lambda *_a, **_k: newer_raw)
    monkeypatch.setattr(importer, "reload_language", lambda _lang: False)
    _set_state(
        update_state,
        {
            "zh": {
                "code": "zh",
                "name": "CC-CEDICT",
                "version": "v1",
                "remote_key": "newer-key",
            }
        },
    )
    failed = lexicon_updates.update_available_lexicons()
    assert failed["update_available"] is True
    assert "zh" in failed["last_error"]
    assert importer._load_dataset_raw("zh") == new_raw
    assert importer.snapshot_update_key("zh") == "new-key"
    assert [row["text"] for row in vocabulary.search_words("zh", limit=10)] == ["新"]

    # If reload raises, that language fails and keeps the prior snapshot too.
    monkeypatch.setattr(
        importer,
        "reload_language",
        lambda _lang: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    errored = lexicon_updates.update_available_lexicons()
    assert errored["update_available"] is True
    assert "zh" in errored["last_error"]

    # Download/format failures are reported and leave availability intact.
    monkeypatch.setattr(importer, "_download_bytes", lambda *_a, **_k: None)
    assert lexicon_updates.update_available_lexicons()["update_available"] is True
    monkeypatch.setattr(importer, "_download_bytes", lambda *_a, **_k: b"x")
    bad_entry = dict(entry, remote_compression="bz2")
    _write_bundle(root, {"zh": bad_entry}, {"zh": old_raw})
    _set_state(
        update_state,
        {"zh": {"code": "zh", "name": "CC-CEDICT", "version": "v1", "remote_key": "x"}},
    )
    assert lexicon_updates.update_available_lexicons()["update_available"] is True


def test_update_failure_without_previous_override_removes_new_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
    update_state: dict[str, Any],
) -> None:
    """A failed first update removes its new override and restores bundled data."""
    root = tmp_path / "bundle"
    text = "舊 旧 [jiu4] /old/\n"
    raw = gzip.compress(text.encode(), mtime=0)
    entry = _entry(
        "CC-CEDICT",
        "zh/a.gz",
        raw,
        text.encode(),
        update_url="https://example.test/zh.gz",
        remote_compression="gzip",
        remote_key="old",
    )
    _write_bundle(root, {"zh": entry}, {"zh": raw})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    assert importer._import_chinese() is True
    new_raw = gzip.compress(b"bad text\n", mtime=0)
    monkeypatch.setattr(importer, "_download_bytes", lambda *_a, **_k: new_raw)
    monkeypatch.setattr(importer, "reload_language", lambda _lang: False)
    _set_state(
        update_state,
        {
            "zh": {
                "code": "zh",
                "name": "CC-CEDICT",
                "version": "v1",
                "remote_key": "new",
            }
        },
    )
    lexicon_updates.update_available_lexicons()
    assert importer._active_snapshot_meta("zh")["source"] == "bundled"  # type: ignore[index]

    # Errors raised while restoring old cache files are logged, not propagated.
    def _boom(*_a: Any, **_k: Any) -> Any:
        raise OSError("write failed")

    monkeypatch.setattr(Path, "write_bytes", _boom)
    lexicon_updates._restore_override("zh", entry, b"data", "sidecar")


def test_start_update_thread_branches_and_error_isolation(
    monkeypatch: pytest.MonkeyPatch, update_state: dict[str, Any]
) -> None:
    """Background start guards concurrency, handles start failure, and isolates errors."""
    assert lexicon_updates.lexicon_update_status()["update_available"] is False
    assert lexicon_updates.update_available_lexicons()["updating"] is False

    update_state["updating"] = True
    assert lexicon_updates.start_lexicon_update()["updating"] is True
    update_state["updating"] = False
    assert lexicon_updates.start_lexicon_update()["updating"] is False
    assert lexicon_updates.update_available_lexicons()["updating"] is False

    class _Thread:
        def __init__(self, target: Any, daemon: bool = True) -> None:
            self.target = target
            self.daemon = daemon

        def start(self) -> None:
            return None

    monkeypatch.setattr(threading, "Thread", _Thread)
    _set_state(
        update_state,
        {"zh": {"code": "zh", "name": "CC-CEDICT", "version": "v1", "remote_key": "k"}},
    )
    started = lexicon_updates.start_lexicon_update()
    assert started["updating"] is True
    update_state["updating"] = False

    monkeypatch.setattr(
        threading,
        "Thread",
        lambda *_a, **_k: SimpleNamespace(
            start=lambda: (_ for _ in ()).throw(RuntimeError("no thread")),
            daemon=True,
        ),
    )
    failed = lexicon_updates.start_lexicon_update()
    assert failed["updating"] is False
    assert "no thread" in failed["last_error"]

    # _process_updates isolates exceptions per language and reports failure.
    _set_state(
        update_state,
        {
            "zh": {
                "code": "zh",
                "name": "CC-CEDICT",
                "version": "v1",
                "remote_key": "k",
            },
            "fr": {
                "code": "fr",
                "name": "Lexique382",
                "version": "v1",
                "remote_key": "k",
            },
        },
    )
    calls: list[str] = []

    def _apply(lang: str, _info: Any, _entry: Any) -> bool:
        calls.append(lang)
        if lang == "zh":
            raise RuntimeError("boom")
        return False

    monkeypatch.setattr(lexicon_updates, "_apply_one", _apply)
    monkeypatch.setattr(
        importer,
        "_read_manifest",
        lambda: {"zh": {}, "fr": {}},
    )
    update_state["updating"] = True
    lexicon_updates._process_updates()
    assert sorted(calls) == ["fr", "zh"]
    assert update_state["updating"] is False
    assert "zh" in update_state["last_error"] and "fr" in update_state["last_error"]


def test_snapshot_meta_and_update_error_branches(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
    update_state: dict[str, Any],
) -> None:
    """Manifest/override/io failures degrade safely in snapshot helpers."""
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "manifest.json").write_text('{"datasets": []}', encoding="utf-8")
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    assert importer._read_manifest() == {}

    raw = gzip.compress(b"old", mtime=0)
    entry = _entry(
        "CC-CEDICT",
        "zh/a.gz",
        raw,
        b"old",
        update_url="https://example.test/zh",
        remote_compression="gzip",
        remote_key="old",
    )
    no_sha = dict(entry, sha256="")
    _write_bundle(root, {"zh": no_sha}, {"zh": raw})
    assert importer._active_snapshot_meta("zh") is None

    _write_bundle(root, {"zh": entry}, {"zh": raw})
    data_path, sidecar_path = importer._override_paths("zh", entry)
    data_path.parent.mkdir(parents=True, exist_ok=True)
    data_path.write_bytes(raw)
    sidecar_path.write_text(
        json.dumps({"base_sha256": entry["sha256"], "remote_key": "new"}),
        encoding="utf-8",
    )
    # Sidecar without file_sha256 falls back to the bundled snapshot.
    assert importer._active_snapshot_meta("zh")["source"] == "bundled"  # type: ignore[index]

    # A read error while validating the override also falls back.
    sidecar_path.write_text(
        json.dumps({"base_sha256": entry["sha256"], "file_sha256": _digest(raw)}),
        encoding="utf-8",
    )
    original_read = Path.read_bytes

    def _deny(self: Path) -> bytes:
        if self == data_path:
            raise OSError("override unreadable")
        return original_read(self)

    monkeypatch.setattr(Path, "read_bytes", _deny)
    assert importer._active_snapshot_meta("zh")["source"] == "bundled"  # type: ignore[index]
    monkeypatch.setattr(Path, "read_bytes", original_read)

    # A bundled file read failure returns None from the loader.
    importer.remove_snapshot_override("zh")
    bundled_path = root / entry["file"]

    def _deny_bundle(self: Path) -> bytes:
        if self == bundled_path:
            raise OSError("bundle unreadable")
        return original_read(self)

    monkeypatch.setattr(Path, "read_bytes", _deny_bundle)
    assert importer._load_dataset_raw("zh") is None
    monkeypatch.setattr(Path, "read_bytes", original_read)

    assert importer.save_snapshot_override("zh", raw, "new") is True

    original_unlink = Path.unlink

    def _deny_unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError("delete denied")

    monkeypatch.setattr(Path, "unlink", _deny_unlink)
    importer.remove_snapshot_override("zh")
    monkeypatch.setattr(Path, "unlink", original_unlink)

    # Updates: non-dict entries, missing remote markers, and unsupported formats.
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    bad_manifest = tmp_path / "manifest"
    bad_manifest.mkdir()
    (bad_manifest / "manifest.json").write_text(
        json.dumps(
            {
                "datasets": {
                    "bad": "not-a-dict",
                    "zh": {
                        "name": "CC-CEDICT",
                        "file": entry["file"],
                        "update_url": "https://example.test/zh",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", bad_manifest)
    monkeypatch.setattr(lexicon_updates, "_remote_key", lambda _url: "remote")
    checked = lexicon_updates.check_lexicon_updates(force=True)
    assert checked["update_available"] is False
    assert (
        lexicon_updates._prepare_snapshot(
            {"remote_compression": "none", "compression": "none"}, raw
        )
        == raw
    )
    assert lexicon_updates._apply_one("zh", {}, {}) is False

    # Old override read failure is tolerated.
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    monkeypatch.setattr(importer, "_download_bytes", lambda *_a, **_k: raw)
    monkeypatch.setattr(importer, "reload_language", lambda _lang: True)
    assert importer.save_snapshot_override("zh", raw, "new") is True

    def _read_fail(self: Path) -> bytes:
        raise OSError("cannot read old override")

    monkeypatch.setattr(Path, "read_bytes", _read_fail)
    assert lexicon_updates._apply_one("zh", {"remote_key": "new"}, entry) is True
    monkeypatch.setattr(Path, "read_bytes", original_read)

    # Failing snapshot write aborts without launching the importer.
    monkeypatch.setattr(importer, "save_snapshot_override", lambda *_a: False)
    assert lexicon_updates._apply_one("zh", {"remote_key": "new"}, entry) is False


def test_background_check_publishes_hits_incrementally(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    update_state: dict[str, Any],
) -> None:
    """A first detected hit is visible before later upstream checks finish."""
    root = tmp_path / "bundle"
    raw = gzip.compress(b"data", mtime=0)
    entries = {
        "zh": _entry(
            "CC-CEDICT",
            "zh/a.gz",
            raw,
            b"data",
            update_url="https://example.test/zh",
            remote_key="old-zh",
        ),
        "fr": _entry(
            "Lexique382",
            "fr/a.gz",
            raw,
            b"data",
            update_url="https://example.test/fr",
            remote_key="old-fr",
        ),
    }
    _write_bundle(root, entries, {"zh": raw, "fr": raw})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)

    def _remote(url: str) -> str:
        if url.endswith("/zh"):
            return "new-zh"
        current = lexicon_updates.lexicon_update_status()
        assert current["update_available"] is True
        assert [item["code"] for item in current["languages"]] == ["zh"]
        return "old-fr"

    monkeypatch.setattr(lexicon_updates, "_remote_key", _remote)
    status = lexicon_updates.check_lexicon_updates(force=True)
    assert [item["code"] for item in status["languages"]] == ["zh"]


def test_slow_remote_check_keeps_status_responsive_and_publishes_progress(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
    update_state: dict[str, Any],
) -> None:
    """A blocked upstream HEAD does not freeze status reads or hide earlier hits."""
    root = tmp_path / "bundle"
    raw = gzip.compress(b"data", mtime=0)
    entries = {
        "zh": _entry(
            "CC-CEDICT",
            "zh/a.gz",
            raw,
            b"data",
            update_url="https://example.test/zh",
            remote_key="old-zh",
        ),
        "fr": _entry(
            "Lexique382",
            "fr/a.gz",
            raw,
            b"data",
            update_url="https://example.test/fr",
            remote_key="old-fr",
        ),
    }
    _write_bundle(root, entries, {"zh": raw, "fr": raw})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    zh_seen = threading.Event()
    fr_started = threading.Event()
    release_fr = threading.Event()
    calls: list[str] = []

    def _remote(url: str) -> str:
        calls.append(url)
        if url.endswith("/zh"):
            zh_seen.set()
            return "new-zh"
        if url.endswith("/fr"):
            fr_started.set()
            assert release_fr.wait(5)
            return "old-fr"
        return "unexpected"

    monkeypatch.setattr(lexicon_updates, "_remote_key", _remote)
    try:
        started = lexicon_updates.start_lexicon_check(force=True)
        assert started["checking"] is True
        assert zh_seen.wait(2)
        assert fr_started.wait(2)
        result: dict[str, Any] = {}
        read_done = threading.Event()

        def _read_status() -> None:
            result["status"] = lexicon_updates.lexicon_update_status()
            read_done.set()

        reader = threading.Thread(target=_read_status)
        reader.start()
        assert read_done.wait(1.0)
        reader.join(1)
        status = result["status"]
        assert status["checking"] is True
        assert [item["code"] for item in status["languages"]] == ["zh"]
    finally:
        release_fr.set()
    deadline = time.time() + 5
    while update_state["checking"] and time.time() < deadline:
        time.sleep(0.01)
    assert update_state["checking"] is False
    final = lexicon_updates.lexicon_update_status()
    assert final["checking"] is False
    assert final["checked"] is True
    assert [item["code"] for item in final["languages"]] == ["zh"]
    before = len(calls)
    cached = lexicon_updates.check_lexicon_updates(force=False)
    assert len(calls) == before
    assert [item["code"] for item in cached["languages"]] == ["zh"]


def test_start_check_background_and_failure_branches(
    monkeypatch: pytest.MonkeyPatch, update_state: dict[str, Any]
) -> None:
    """Background checks are throttled, survive failures, and report start errors."""
    created: list[Any] = []

    class _Thread:
        def __init__(self, target: Any, daemon: bool = True) -> None:
            self.target = target
            self.daemon = daemon
            created.append(self)

        def start(self) -> None:
            return None

    monkeypatch.setattr(threading, "Thread", _Thread)
    started = lexicon_updates.start_lexicon_check(force=True)
    assert started["checking"] is True
    assert len(created) == 1
    # Duplicate calls while checking do not spawn another worker.
    assert lexicon_updates.start_lexicon_check(force=True)["checking"] is True
    assert len(created) == 1

    update_state["checking"] = False
    update_state["checked_at"] = time.time()
    assert lexicon_updates.start_lexicon_check(force=False)["checking"] is False
    assert len(created) == 1
    assert lexicon_updates.start_lexicon_check(force=True)["checking"] is True
    assert len(created) == 2

    update_state["checking"] = False
    update_state["updating"] = True
    assert lexicon_updates.start_lexicon_check(force=True)["checking"] is False
    update_state["updating"] = False

    # Successful background completion clears checking and updates checked_at.
    def _ok(force: bool = False) -> dict[str, Any]:
        return {"force": force}

    monkeypatch.setattr(lexicon_updates, "check_lexicon_updates", _ok)
    update_state["checking"] = True
    lexicon_updates._background_check()
    assert update_state["checking"] is False

    # Background exception is captured in last_error.
    monkeypatch.setattr(
        lexicon_updates,
        "check_lexicon_updates",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("check boom")),
    )
    update_state["checking"] = True
    lexicon_updates._background_check()
    assert update_state["checking"] is False
    assert "check boom" in update_state["last_error"]

    # Thread start failure clears checking and reports the error.
    update_state["checking"] = False
    monkeypatch.setattr(
        threading,
        "Thread",
        lambda *_a, **_k: SimpleNamespace(
            start=lambda: (_ for _ in ()).throw(RuntimeError("start boom")),
            daemon=True,
        ),
    )
    failed = lexicon_updates.start_lexicon_check(force=True)
    assert failed["checking"] is False
    assert "start boom" in failed["last_error"]


def _override_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, Any], bytes]:
    """Write and select a minimal bundle for snapshot override failure tests."""
    root = tmp_path / "bundle"
    raw = b"old-snapshot"
    entry = _entry(
        "CC-CEDICT",
        "zh/cedict.txt.gz",
        raw,
        raw,
        update_url="https://example.test/zh.gz",
        remote_key="old-key",
    )
    _write_bundle(root, {"zh": entry}, {"zh": raw})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    return entry, raw


def test_snapshot_save_rolls_back_when_sidecar_replace_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
) -> None:
    """A failed sidecar replace restores the previous working override."""
    entry, old = _override_bundle(tmp_path, monkeypatch)
    data_path, sidecar_path = importer._override_paths("zh", entry)
    assert importer.save_snapshot_override("zh", old, "old-key") is True
    real_replace = importer._replace_path

    def _fail_sidecar(source: Path, destination: Path) -> None:
        if destination == sidecar_path:
            raise OSError("sidecar replace failed")
        real_replace(source, destination)

    monkeypatch.setattr(importer, "_replace_path", _fail_sidecar)
    assert importer.save_snapshot_override("zh", b"new-data", "new-key") is False
    assert data_path.read_bytes() == old
    assert importer._load_dataset_raw("zh") == old
    assert importer.snapshot_update_key("zh") == "old-key"
    backup = data_path.with_name(data_path.name + ".bak")
    sidecar_tmp = sidecar_path.with_name(sidecar_path.name + ".tmp")
    assert not backup.exists()
    assert not sidecar_tmp.exists()


def test_snapshot_save_keeps_backup_when_rollback_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
) -> None:
    """An interrupted commit fallback can still read the previous override."""
    entry, old = _override_bundle(tmp_path, monkeypatch)
    data_path, _sidecar_path = importer._override_paths("zh", entry)
    assert importer.save_snapshot_override("zh", old, "old-key") is True
    real_replace = importer._replace_path
    attempts = [0]

    def _fail_sidecar_and_rollback(source: Path, destination: Path) -> None:
        attempts[0] += 1
        if attempts[0] == 3:
            raise OSError("sidecar replace failed")
        if attempts[0] == 4:
            raise OSError("rollback failed")
        real_replace(source, destination)

    monkeypatch.setattr(importer, "_replace_path", _fail_sidecar_and_rollback)
    assert importer.save_snapshot_override("zh", b"new-data", "new-key") is False
    backup = data_path.with_name(data_path.name + ".bak")
    assert backup.is_file()
    meta = importer._active_snapshot_meta("zh")
    assert meta is not None
    assert meta["path"] == backup
    assert meta["source"] == "update"
    assert importer._load_dataset_raw("zh") == old
    assert importer.snapshot_update_key("zh") == "old-key"
    # Retrying after the interrupted commit still commits a new override.
    assert importer.save_snapshot_override("zh", b"retry-data", "retry-key") is True
    assert importer._load_dataset_raw("zh") == b"retry-data"
    assert importer.snapshot_update_key("zh") == "retry-key"


def test_snapshot_save_removes_partial_file_without_previous_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
) -> None:
    """A first save failing at sidecar replace removes the uncommitted data."""
    entry, old = _override_bundle(tmp_path, monkeypatch)
    data_path, sidecar_path = importer._override_paths("zh", entry)
    real_replace = importer._replace_path

    def _fail_sidecar(source: Path, destination: Path) -> None:
        if destination == sidecar_path:
            raise OSError("sidecar replace failed")
        real_replace(source, destination)

    monkeypatch.setattr(importer, "_replace_path", _fail_sidecar)
    assert importer.save_snapshot_override("zh", b"new-data", "new-key") is False
    assert not data_path.exists()
    assert not sidecar_path.exists()
    assert importer._load_dataset_raw("zh") == old
    meta = importer._active_snapshot_meta("zh")
    assert meta is not None
    assert meta["source"] == "bundled"


def test_snapshot_save_works_without_bundled_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
) -> None:
    """Saving an override does not require an active bundled snapshot file."""
    root = tmp_path / "bundle"
    raw = b"bundled-missing"
    entry = _entry(
        "CC-CEDICT",
        "zh/missing.gz",
        raw,
        raw,
        update_url="https://example.test/zh.gz",
        remote_key="old-key",
    )
    _write_bundle(root, {"zh": entry}, {})
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    assert importer._active_snapshot_meta("zh") is None
    assert importer.save_snapshot_override("zh", b"override", "new-key") is True
    meta = importer._active_snapshot_meta("zh")
    assert meta is not None
    assert meta["source"] == "update"
    assert importer._load_dataset_raw("zh") == b"override"


def test_apply_one_restores_override_when_snapshot_save_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    temp_db: Path,
) -> None:
    """A failed save that changed cache files is rolled back by the updater."""
    entry, old = _override_bundle(tmp_path, monkeypatch)
    assert importer.save_snapshot_override("zh", old, "old-key") is True
    data_path, sidecar_path = importer._override_paths("zh", entry)

    def _partial_save(lang: str, prepared: bytes, remote_key: str) -> bool:
        data_path.write_bytes(b"partial new data")
        sidecar_path.write_text("{", encoding="utf-8")
        return False

    monkeypatch.setattr(importer, "save_snapshot_override", _partial_save)
    monkeypatch.setattr(importer, "_download_bytes", lambda *_a, **_k: b"new-data")
    assert lexicon_updates._apply_one("zh", {"remote_key": "new-key"}, entry) is False
    assert data_path.read_bytes() == old
    assert importer._load_dataset_raw("zh") == old
    assert importer.snapshot_update_key("zh") == "old-key"
    meta = importer._active_snapshot_meta("zh")
    assert meta is not None
    assert meta["source"] == "update"
