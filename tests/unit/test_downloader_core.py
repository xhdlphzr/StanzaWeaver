# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for the standalone downloader core."""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import struct
import subprocess
import zipfile
import zlib
from pathlib import Path
from typing import Any, Self

import pytest

from src import downloader_core as core


class _Response:
    """Minimal fake HTTP response."""

    def __init__(self, data: bytes, status: int = 200) -> None:
        self._data = data
        self._offset = 0
        self.status = status
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self._data) - self._offset
        chunk = self._data[self._offset : self._offset + size]
        self._offset += len(chunk)
        return chunk


def _asset(name: str, payload: bytes, *, digest: str | None = None) -> dict[str, Any]:
    """Build a release asset dictionary."""
    actual = hashlib.sha256(payload).hexdigest() if digest is None else digest
    return {
        "name": name,
        "browser_download_url": f"https://example.test/{name}",
        "digest": f"sha256:{actual}",
        "size": len(payload),
    }


def _zip_bytes(
    files: dict[str, bytes], compression: int = zipfile.ZIP_DEFLATED
) -> bytes:
    """Build an in-memory zip archive."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=compression) as archive:
        for name, payload in files.items():
            archive.writestr(name, payload)
    return stream.getvalue()


def test_platform_and_asset_helpers() -> None:
    """Platform names and asset parsing are stable."""
    assert core.platform_name("Windows") == "Windows"
    assert core.platform_name("Darwin") == "macOS"
    assert core.platform_name("Linux") == "Linux"
    assert core.platform_name("FreeBSD") == "FreeBSD"
    assert core.asset_platform("StanzaWeaver-Linux.z02") == "Linux"
    assert core.asset_platform("StanzaWeaver-Downloader-Windows.exe") is None


def test_collect_platform_assets_orders_all_volumes() -> None:
    """Every .zNN volume is included, in numeric order, before the final zip."""
    assets = [
        _asset("StanzaWeaver-Windows.zip", b"x"),
        _asset("StanzaWeaver-Windows.z02", b"x"),
        _asset("StanzaWeaver-Windows.z01", b"x"),
        _asset("StanzaWeaver-Downloader-Windows.exe", b"x"),
    ]
    selected = core.collect_platform_assets(assets, "Windows")
    assert [a["name"] for a in selected] == [
        "StanzaWeaver-Windows.z01",
        "StanzaWeaver-Windows.z02",
        "StanzaWeaver-Windows.zip",
    ]


def test_collect_platform_assets_errors() -> None:
    """Malformed or incomplete asset lists are rejected."""
    with pytest.raises(core.DownloaderError):
        core.collect_platform_assets("bad", "Windows")
    with pytest.raises(core.DownloaderError):
        core.collect_platform_assets([], "Windows")
    with pytest.raises(core.DownloaderError):
        core.collect_platform_assets(
            [_asset("StanzaWeaver-Windows.z01", b"x")], "Windows"
        )
    with pytest.raises(core.DownloaderError):
        core.collect_platform_assets([{"name": "StanzaWeaver-Windows.zip"}], "Windows")
    with pytest.raises(core.DownloaderError):
        core.collect_platform_assets(
            [
                {"name": "StanzaWeaver-Windows.zip"},
                _asset("StanzaWeaver-Windows.z01", b"x"),
            ],
            "Windows",
        )
    # Non-dict entries are ignored rather than crashing.
    assert core.collect_platform_assets(
        ["bad", _asset("StanzaWeaver-Windows.zip", b"x")], "Windows"
    )
    with pytest.raises(core.DownloaderError):
        core.collect_platform_assets(
            [
                _asset("StanzaWeaver-Windows.z01", b"x"),
                _asset("StanzaWeaver-Windows.z03", b"x"),
                _asset("StanzaWeaver-Windows.zip", b"x"),
            ],
            "Windows",
        )


def test_digest_validation() -> None:
    """Digest fields must be present and well formed."""
    asset = _asset("StanzaWeaver-Windows.zip", b"x")
    assert core._digest_value(asset) == hashlib.sha256(b"x").hexdigest()
    for digest in (None, "sha512:abc", "sha256:abc", "sha256:" + "z" * 64):
        bad = {**asset, "digest": digest}
        with pytest.raises(core.DownloaderError):
            core._digest_value(bad)


def test_safe_target_rejects_escape(tmp_path: Path) -> None:
    """Archive member paths cannot escape the target directory."""
    assert (
        core._safe_target(tmp_path, "folder/file.txt")
        == tmp_path / "folder" / "file.txt"
    )
    for name in ("/abs", "C:/abs", "../evil", "a/../../evil", "", "."):
        with pytest.raises(core.DownloaderError):
            core._safe_target(tmp_path, name)


def test_partial_download_bytes(tmp_path: Path) -> None:
    """Partial volume sizes are reported for resume status."""
    assets = [
        _asset("StanzaWeaver-Windows.z01", b"one"),
        _asset("StanzaWeaver-Windows.zip", b"two"),
    ]
    assert core.partial_download_bytes(assets, tmp_path) == 0
    (tmp_path / "StanzaWeaver-Windows.z01.part").write_bytes(b"abc")
    assert core.partial_download_bytes(assets, tmp_path) == 3


def test_download_one_cancel_and_token(tmp_path: Path) -> None:
    """Cancellation raises and token is attached to the request."""
    payload = b"hello"
    asset = _asset("StanzaWeaver-Windows.zip", payload)
    checks = {"calls": 0}

    def cancel() -> bool:
        checks["calls"] += 1
        return checks["calls"] > 1

    class _MultiChunkResponse(_Response):
        def read(self, size: int = -1) -> bytes:
            return super().read(2)

    with pytest.raises(core.DownloaderCancelled):
        core._download_one(
            asset,
            tmp_path / "cancelled.zip",
            None,
            lambda _request: _MultiChunkResponse(payload),
            cancel=cancel,
            token="secret",
        )

    seen: dict[str, Any] = {}

    def opener(request: Any) -> _Response:
        seen["auth"] = request.get_header("Authorization")
        return _Response(payload)

    core._download_one(asset, tmp_path / "token.zip", None, opener, token="secret")
    assert seen["auth"] == "Bearer secret"


def test_download_release_assets_cancels_between_assets(tmp_path: Path) -> None:
    """Cancellation between volumes stops before the next asset."""
    first = _asset("StanzaWeaver-Windows.z01", b"one")
    second = _asset("StanzaWeaver-Windows.zip", b"two")
    with pytest.raises(core.DownloaderCancelled):
        core.download_release_assets(
            [first, second],
            tmp_path,
            opener=lambda _request: _Response(b"one"),
            cancel=lambda: True,
        )


def test_http_json_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """A supplied token is sent in the Authorization header."""
    seen: dict[str, Any] = {}

    def opener(request: Any, **_kwargs: Any) -> _Response:
        seen["auth"] = request.get_header("Authorization")
        return _Response(b'{"ok": 1}')

    monkeypatch.setattr(core, "urlopen", opener)
    assert core._http_json("https://example.test", token="secret") == {"ok": 1}
    assert seen["auth"] == "Bearer secret"


def test_download_one_resume_and_verify(tmp_path: Path) -> None:
    """A partial file is resumed with a Range request and verified."""
    payload = b"hello world"
    asset = _asset("StanzaWeaver-Windows.zip", payload)
    destination = tmp_path / "archive.zip"
    destination.with_name(destination.name + ".part").write_bytes(payload[:5])
    seen: dict[str, Any] = {}

    def opener(request: Any) -> _Response:
        seen["range"] = request.get_header("Range")
        return _Response(payload[5:], status=206)

    progress: list[tuple[int, int | None]] = []
    core._download_one(
        asset,
        destination,
        lambda current, total: progress.append((current, total)),
        opener,
    )
    assert destination.read_bytes() == payload
    assert seen["range"] == "bytes=5-"
    assert progress


def test_download_one_restarts_and_rejects_bad_digest(tmp_path: Path) -> None:
    """A 200 response after a partial download restarts from zero."""
    payload = b"hello world"
    asset = _asset("StanzaWeaver-Windows.zip", payload)
    destination = tmp_path / "archive.zip"
    destination.with_name(destination.name + ".part").write_bytes(payload[:5])
    core._download_one(
        asset,
        destination,
        None,
        lambda _request: _Response(payload, status=200),
    )
    assert destination.read_bytes() == payload

    bad_asset = {**asset, "digest": "sha256:" + "0" * 64}
    with pytest.raises(core.DownloaderError):
        core._download_one(
            bad_asset, tmp_path / "bad.zip", None, lambda _request: _Response(payload)
        )


def test_download_one_network_error(tmp_path: Path) -> None:
    """Network failures are wrapped as DownloaderError."""
    asset = _asset("StanzaWeaver-Windows.zip", b"x")

    def fail(_request: Any) -> Any:
        raise OSError("offline")

    with pytest.raises(core.DownloaderError):
        core._download_one(asset, tmp_path / "x.zip", None, fail)

    def already_wrapped(_request: Any) -> Any:
        raise core.DownloaderError("wrapped")

    with pytest.raises(core.DownloaderError):
        core._download_one(asset, tmp_path / "wrapped.zip", None, already_wrapped)


def test_download_release_assets(tmp_path: Path) -> None:
    """All volumes are downloaded in order."""
    first = _asset("StanzaWeaver-Windows.z01", b"one")
    second = _asset("StanzaWeaver-Windows.zip", b"two")
    paths = core.download_release_assets(
        [first, second],
        tmp_path,
        opener=lambda request: _Response(
            b"one" if request.full_url.endswith("z01") else b"two"
        ),
    )
    assert [p.name for p in paths] == [
        "StanzaWeaver-Windows.z01",
        "StanzaWeaver-Windows.zip",
    ]


def test_http_json_and_fetch_release() -> None:
    """JSON fetching handles success, malformed payloads and errors."""
    assert core._http_json("https://example.test", lambda _url: {"ok": 1}) == {"ok": 1}

    def bad(_url: str) -> Any:
        return []

    with pytest.raises(core.DownloaderError):
        core._http_json("https://example.test", bad)
    with pytest.raises(core.DownloaderError):
        core.fetch_release("1.0.0", lambda _url: {"assets": "bad"})
    release = core.fetch_release(
        "1.0.0", lambda _url: {"assets": [], "tag_name": "v1.0.0"}
    )
    assert release["tag_name"] == "v1.0.0"


def test_http_json_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Network errors from the default HTTP helper are wrapped."""

    def fail(*_args: object, **_kwargs: object) -> Any:
        raise OSError("offline")

    monkeypatch.setattr(core, "urlopen", fail)
    with pytest.raises(core.DownloaderError):
        core._http_json("https://example.test")

    monkeypatch.setattr(core, "urlopen", lambda *_a, **_k: _Response(b'{"ok": 1}'))
    assert core._http_json("https://example.test") == {"ok": 1}

    monkeypatch.setattr(core, "urlopen", lambda *_a, **_k: _Response(b"[]"))
    with pytest.raises(core.DownloaderError):
        core._http_json("https://example.test")

    from urllib.request import Request

    monkeypatch.setattr(core, "urlopen", lambda *_a, **_k: _Response(b'{"ok": 1}'))
    assert core._default_opener(Request("https://example.test")) is not None


def test_component_manifest_and_state(tmp_path: Path) -> None:
    """Component manifests, asset selection and installed state are validated."""
    manifest = core.parse_component_manifest(
        {"components": [{"name": "ui", "digest": "abc", "assets": ["ui.zip"]}]}
    )
    assert manifest["components"][0]["name"] == "ui"
    bad_cases: list[dict[str, Any]] = [
        {},
        {"components": []},
        {"components": [{}]},
        {"components": [1]},
    ]
    for bad in bad_cases:
        with pytest.raises(core.DownloaderError):
            core.parse_component_manifest(bad)

    assets = [_asset("ui.zip", b"payload")]
    assert (
        core.component_manifest_asset(
            [*assets, {"name": "StanzaWeaver-Windows-components.json"}], "Windows"
        )
        is not None
    )
    assert core.component_manifest_asset(assets, "Linux") is None
    assert core.component_manifest_asset("bad", "Windows") is None
    collected = core.collect_component_assets(manifest["components"][0], assets)
    assert collected[0]["name"] == "ui.zip"
    with pytest.raises(core.DownloaderError):
        core.collect_component_assets(
            manifest["components"][0], [{"name": "other.zip"}]
        )
    with pytest.raises(core.DownloaderError):
        core.collect_component_assets(manifest["components"][0], "bad")

    assert core.read_component_state(tmp_path) == {}
    bad_state = tmp_path / core.COMPONENT_STATE_NAME
    bad_state.write_text("not json", encoding="utf-8")
    assert core.read_component_state(tmp_path) == {}
    bad_shape = tmp_path / "shape" / core.COMPONENT_STATE_NAME
    bad_shape.parent.mkdir()
    bad_shape.write_text('{"components": []}', encoding="utf-8")
    assert core.read_component_state(bad_shape.parent) == {}
    core.write_component_state(tmp_path, {"ui": "abc"})
    assert core.read_component_state(tmp_path) == {"ui": "abc"}


def test_download_components_skips_unchanged(tmp_path: Path) -> None:
    """Only components with a changed digest are downloaded and extracted."""
    payload = _zip_bytes({"StanzaWeaver/component.txt": b"component"})
    asset = _asset("ui.zip", payload)
    manifest = {
        "components": [{"name": "ui", "digest": "digest-1", "assets": ["ui.zip"]}]
    }
    downloads: list[str] = []

    def opener(request: Any) -> _Response:
        downloads.append(request.full_url)
        return _Response(payload)

    installed = core.download_components(
        manifest, [asset], tmp_path / "app", opener=opener
    )
    assert installed == ["ui"]
    assert (
        tmp_path / "app" / "StanzaWeaver" / "component.txt"
    ).read_bytes() == b"component"
    assert len(downloads) == 1

    installed = core.download_components(
        manifest, [asset], tmp_path / "app", opener=opener
    )
    assert installed == []
    assert len(downloads) == 1


def test_extract_standard_zip_and_traversal(tmp_path: Path) -> None:
    """Normal archives extract; traversal members are rejected."""
    archive = tmp_path / "normal.zip"
    archive.write_bytes(_zip_bytes({"StanzaWeaver/file.txt": b"data"}))
    core.extract_release([archive], tmp_path / "out")
    assert (tmp_path / "out" / "StanzaWeaver" / "file.txt").read_bytes() == b"data"

    unsafe = tmp_path / "unsafe.zip"
    unsafe.write_bytes(_zip_bytes({"../evil.txt": b"bad"}))
    with pytest.raises(core.DownloaderError):
        core.extract_release([unsafe], tmp_path / "bad")
    with pytest.raises(core.DownloaderError):
        core.extract_release([], tmp_path / "empty")


def test_extract_split_archive(tmp_path: Path) -> None:
    """A concatenated multi-volume archive with spanning marker is extracted."""
    payload = _zip_bytes(
        {
            "StanzaWeaver/": b"",
            "StanzaWeaver/file.txt": b"split",
            "StanzaWeaver/run.sh": b"#!/bin/sh\n",
        }
    )
    split = tmp_path / "combined.zip"
    split.write_bytes(b"PK\x07\x08" + payload)
    core._extract_split_zip(split, tmp_path / "out")
    assert (tmp_path / "out" / "StanzaWeaver" / "file.txt").read_bytes() == b"split"

    plain = tmp_path / "plain.zip"
    plain.write_bytes(payload)
    core._extract_split_zip(plain, tmp_path / "plain-out")
    assert (tmp_path / "plain-out" / "StanzaWeaver" / "file.txt").exists()


def test_extract_split_truncated(tmp_path: Path) -> None:
    """Truncated split archives fail with a clear error."""
    truncated = tmp_path / "truncated.zip"
    truncated.write_bytes(b"PK\x03\x04")
    with pytest.raises(core.DownloaderError):
        core._extract_split_zip(truncated, tmp_path / "out")


def test_extract_release_multiple_parts(tmp_path: Path) -> None:
    """Multiple volumes are concatenated before extraction."""
    payload = _zip_bytes({"StanzaWeaver/file.txt": b"joined"})
    first = tmp_path / "StanzaWeaver-Linux.z01"
    second = tmp_path / "StanzaWeaver-Linux.zip"
    first.write_bytes(b"PK\x07\x08" + payload[:20])
    second.write_bytes(payload[20:])
    core.extract_release([first, second], tmp_path / "out")
    assert (tmp_path / "out" / "StanzaWeaver" / "file.txt").read_bytes() == b"joined"


def test_safe_target_rejects_resolve_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resolve failure is reported as an unsafe archive member."""
    original = Path.resolve

    def fail_for_target(self: Path, *args: Any, **kwargs: Any) -> Path:
        if self.name == "file.txt":
            raise OSError("bad path")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fail_for_target)
    with pytest.raises(core.DownloaderError):
        core._safe_target(tmp_path, "file.txt")


def test_extract_standard_zip_directory_and_corrupt(tmp_path: Path) -> None:
    """Explicit directory entries work and corrupt archives fail cleanly."""
    archive = tmp_path / "dir.zip"
    archive.write_bytes(_zip_bytes({"StanzaWeaver/": b"", "StanzaWeaver/a": b"a"}))
    core._extract_standard_zip(archive, tmp_path / "dir-out")
    assert (tmp_path / "dir-out" / "StanzaWeaver" / "a").exists()

    corrupt = tmp_path / "corrupt.zip"
    corrupt.write_bytes(b"not a zip")
    with pytest.raises(core.DownloaderError):
        core._extract_standard_zip(corrupt, tmp_path / "corrupt-out")


def test_split_rejects_unsafe_path_and_crc(tmp_path: Path) -> None:
    """Split extraction rejects traversal and CRC failures."""
    unsafe = _zip_bytes({"../evil": b"x"})
    unsafe_path = tmp_path / "unsafe-split.zip"
    unsafe_path.write_bytes(b"PK\x07\x08" + unsafe)
    with pytest.raises(core.DownloaderError):
        core._extract_split_zip(unsafe_path, tmp_path / "unsafe-out")

    stored = _zip_bytes({"StanzaWeaver/data": b"hello"}, zipfile.ZIP_STORED)
    broken = stored.replace(b"hello", b"HELLO")
    broken_path = tmp_path / "broken-split.zip"
    broken_path.write_bytes(b"PK\x07\x08" + broken)
    with pytest.raises(core.DownloaderError):
        core._extract_split_zip(broken_path, tmp_path / "broken-out")


def test_split_rejects_invalid_and_empty(tmp_path: Path) -> None:
    """Invalid local headers and empty archives are rejected."""
    invalid = tmp_path / "invalid.zip"
    invalid.write_bytes(b"PK\x07\x08nope")
    with pytest.raises(core.DownloaderError):
        core._extract_split_zip(invalid, tmp_path / "out1")

    empty = tmp_path / "empty.zip"
    empty.write_bytes(b"PK\x07\x08" + _zip_bytes({}))
    with pytest.raises(core.DownloaderError):
        core._extract_split_zip(empty, tmp_path / "out2")

    double_marker = tmp_path / "double.zip"
    double_marker.write_bytes(
        b"PK\x07\x08PK\x07\x08" + _zip_bytes({"StanzaWeaver/a": b"a"})
    )
    core._extract_split_zip(double_marker, tmp_path / "out3")
    assert (tmp_path / "out3" / "StanzaWeaver" / "a").exists()


def _streaming_entry(descriptor: bool) -> bytes:
    """Build one streamed deflate entry with an optional data descriptor."""
    name = b"StanzaWeaver/stream.txt"
    data = b"streamed"
    crc = zlib.crc32(data) & 0xFFFFFFFF
    compressor = zlib.compressobj(wbits=-15)
    compressed = compressor.compress(data) + compressor.flush()
    header = struct.pack(
        "<4sHHHHHIIIHH",
        b"PK\x03\x04",
        20,
        8,
        8,
        0,
        0,
        0,
        0,
        0,
        len(name),
        0,
    )
    result = header + name + compressed
    if descriptor:
        result += b"PK\x07\x08" + struct.pack("<III", crc, len(compressed), len(data))
    return result


def test_split_streamed_entry_and_unsupported_method(tmp_path: Path) -> None:
    """Streamed entries with and without descriptors are extracted."""
    for descriptor in (True, False):
        archive = tmp_path / f"stream-{descriptor}.zip"
        archive.write_bytes(_streaming_entry(descriptor))
        core._extract_split_zip(archive, tmp_path / f"stream-out-{descriptor}")
        assert (
            tmp_path / f"stream-out-{descriptor}" / "StanzaWeaver" / "stream.txt"
        ).read_bytes() == b"streamed"

    unsupported = tmp_path / "unsupported.zip"
    header = struct.pack(
        "<4sHHHHHIIIHH",
        b"PK\x03\x04",
        20,
        0,
        99,
        0,
        0,
        0,
        0,
        0,
        1,
        0,
    )
    unsupported.write_bytes(header + b"a")
    with pytest.raises(core.DownloaderError):
        core._extract_split_zip(unsupported, tmp_path / "unsupported-out")


def test_split_empty_central_and_truncated_stream(tmp_path: Path) -> None:
    """A central-directory-only archive and truncated streamed entries fail."""
    central_only = tmp_path / "central-only.zip"
    central_only.write_bytes(b"PK\x01\x02")
    with pytest.raises(core.DownloaderError):
        core._extract_split_zip(central_only, tmp_path / "central-out")

    truncated = tmp_path / "truncated-stream.zip"
    header = struct.pack(
        "<4sHHHHHIIIHH",
        b"PK\x03\x04",
        20,
        8,
        8,
        0,
        0,
        0,
        0,
        0,
        1,
        0,
    )
    truncated.write_bytes(header + b"a")
    with pytest.raises(core.DownloaderError):
        core._extract_split_zip(truncated, tmp_path / "truncated-out")


def test_chmod_posix_and_zip64_no_matching_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POSIX modes are applied and unknown extras fall through."""
    target = tmp_path / "StanzaWeaver"
    target.write_bytes(b"x")
    monkeypatch.setattr(os, "name", "posix")
    core._chmod_file(target)
    assert target.exists()
    assert core._zip64_sizes(b"nozip64", 0xFFFFFFFF, 0xFFFFFFFF) == (
        0xFFFFFFFF,
        0xFFFFFFFF,
        False,
    )


@pytest.mark.skipif(shutil.which("zip") is None, reason="Info-ZIP zip unavailable")
def test_extract_real_infozip_split_archive(tmp_path: Path) -> None:
    """A real Info-ZIP zip -s multi-volume archive is extracted."""
    source = tmp_path / "source" / "StanzaWeaver"
    source.mkdir(parents=True)
    (source / "StanzaWeaver").write_bytes(b"binary")
    (source / "large.bin").write_bytes(os.urandom(300_000))
    archive = tmp_path / "StanzaWeaver-Linux.zip"
    subprocess.run(
        ["zip", "-s", "64k", "-r", str(archive), "StanzaWeaver"],
        cwd=tmp_path / "source",
        check=True,
        capture_output=True,
    )
    parts = sorted(tmp_path.glob("StanzaWeaver-Linux.z*"), key=lambda p: p.name)
    core.extract_release([*parts, archive], tmp_path / "out")
    assert (
        tmp_path / "out" / "StanzaWeaver" / "StanzaWeaver"
    ).read_bytes() == b"binary"


def test_zip64_sizes_and_chmod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zip64 extra fields and Windows permission handling are covered."""
    extra = struct_extra()
    uncompressed, compressed, is_zip64 = core._zip64_sizes(
        extra, 0xFFFFFFFF, 0xFFFFFFFF
    )
    assert (uncompressed, compressed, is_zip64) == (10, 5, True)
    assert core._zip64_sizes(b"", 1, 2) == (2, 1, False)

    target = tmp_path / "StanzaWeaver"
    target.write_bytes(b"x")
    monkeypatch.setattr(os, "name", "nt")
    core._chmod_file(target)
    assert target.exists()


def struct_extra() -> bytes:
    """Build a minimal Zip64 extra block with size values."""
    import struct

    payload = struct.pack("<QQ", 10, 5)
    return struct.pack("<HH", 0x0001, len(payload)) + payload
