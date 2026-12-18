# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for downloading, verifying and launching self-updates."""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import pytest

from src import self_updater

BASE = "https://github.com/xhdlphzr/StanzaWeaver/releases/download/v1.2.3/"


class _Resp:
    """Minimal urlopen response backed by BytesIO."""

    def __init__(self, data: bytes) -> None:
        self._bio = io.BytesIO(data)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        return self._bio.read(size)


def _opener(routes: dict[str, bytes]) -> Any:
    """Build a fake opener serving the given URL routes."""
    requests: list[str] = []

    def _open(request: Any, timeout: float = 0) -> Any:
        url = request.full_url
        requests.append(url)
        if url not in routes:
            raise OSError(f"404 {url}")
        return _Resp(routes[url])

    _open.requests = requests  # type: ignore[attr-defined]
    return _open


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _update_info(
    platform_name: str,
    downloads: list[dict[str, Any]],
    checksum_url: str | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    """Build an update-check result suitable for prepare_update."""
    if checksum_url is None:
        checksum_url = BASE + f"SHA256SUMS-{platform_name}"
    info: dict[str, Any] = {
        "status": "ok",
        "available": True,
        "can_update": True,
        "platform": platform_name,
        "latest_version": "1.2.3",
        "checksum_url": checksum_url,
        "downloads": downloads,
    }
    info.update(overrides)
    return info


def _asset(name: str, data: bytes) -> dict[str, Any]:
    return {"name": name, "url": BASE + name, "size": len(data)}


def test_updates_root_uses_user_data_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Default update downloads live under ~/.stanza_weaver/updates."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert self_updater.updates_root() == tmp_path / ".stanza_weaver" / "updates"


def test_parse_checksums_filters_malformed_lines() -> None:
    """Checksum parsing accepts common formats and ignores invalid lines."""
    good = "a" * 64
    other = "b" * 64
    text = "\n".join(
        [
            f"{good}  good.zip",
            f"{other.upper()} *star.msi",
            "short bad-name",
            f"{'g' * 64} not-hex.zip",
            f"{good}  *",
            "missing-name",
        ]
    )
    parsed = self_updater.parse_checksums(text)
    assert parsed == {"good.zip": good, "star.msi": other}


def test_validated_url_accepts_only_release_download_urls() -> None:
    """Only trusted GitHub release download URLs pass validation."""
    good = BASE + "StanzaWeaver-Windows-1.2.3.msi"
    assert self_updater._validated_url(good) == good
    for bad in (
        None,
        "",
        "http://github.com/xhdlphzr/StanzaWeaver/releases/download/v1/a.msi",
        "https://evil.example/a.msi",
        "https://github.com/other/repo/releases/download/v1/a.msi",
    ):
        with pytest.raises(self_updater.UpdateInstallError):
            self_updater._validated_url(bad)


def test_download_file_streams_verifies_and_reports_progress(tmp_path: Path) -> None:
    """A valid download is written atomically and reports byte progress."""
    data = b"chunk-" * 300
    url = BASE + "asset.bin"
    dest = tmp_path / "asset.bin"
    progress: list[tuple[int, int, str]] = []
    opener = _opener({url: data})
    result = self_updater.download_file(
        url,
        dest,
        _digest(data),
        total_bytes=len(data),
        opener=opener,
        progress=lambda done, total, label: progress.append((done, total, label)),
        label="asset.bin",
        chunk_size=100,
    )
    assert result == dest
    assert dest.read_bytes() == data
    assert not dest.with_name("asset.bin.part").exists()
    assert progress[-1] == (len(data), len(data), "asset.bin")
    assert opener.requests == [url]


def test_download_file_reports_unknown_total_when_not_given(tmp_path: Path) -> None:
    """Without a size hint the total is reported as zero."""
    data = b"payload"
    url = BASE + "asset.bin"
    progress: list[tuple[int, int, str]] = []
    self_updater.download_file(
        url,
        tmp_path / "asset.bin",
        _digest(data),
        opener=_opener({url: data}),
        progress=lambda done, total, label: progress.append((done, total, label)),
    )
    assert progress == [(len(data), 0, "asset.bin")]


def test_download_file_rejects_checksum_mismatch_and_removes_part(
    tmp_path: Path,
) -> None:
    """A checksum mismatch leaves no partial file behind."""
    url = BASE + "asset.bin"
    dest = tmp_path / "asset.bin"
    with pytest.raises(self_updater.UpdateInstallError, match="Checksum mismatch"):
        self_updater.download_file(url, dest, "0" * 64, opener=_opener({url: b"data"}))
    assert not dest.exists()
    assert not dest.with_name("asset.bin.part").exists()


def test_download_file_wraps_network_errors(tmp_path: Path) -> None:
    """Network/read failures become UpdateInstallError and clean up."""
    url = BASE + "asset.bin"
    dest = tmp_path / "asset.bin"
    with pytest.raises(self_updater.UpdateInstallError, match="Download failed"):
        self_updater.download_file(url, dest, "0" * 64, opener=_opener({}))
    assert not dest.with_name("asset.bin.part").exists()


def test_prepare_update_windows_downloads_checksummed_installer(
    tmp_path: Path,
) -> None:
    """Windows prepares one verified MSI and reports progress."""
    name = "StanzaWeaver-Windows-1.2.3.msi"
    data = b"fake msi bytes"
    checksum_url = BASE + "SHA256SUMS-Windows"
    opener = _opener(
        {
            checksum_url: f"{_digest(data)}  {name}\n".encode(),
            BASE + name: data,
        }
    )
    progress: list[tuple[int, int, str]] = []
    updates_dir = tmp_path / "updates"
    stale = updates_dir / "update-old"
    stale.mkdir(parents=True)
    unrelated = updates_dir / "keep.txt"
    unrelated.write_text("keep", encoding="utf-8")
    info = _update_info("Windows", [_asset(name, data)])
    prepared = self_updater.prepare_update(
        info,
        updates_dir=updates_dir,
        opener=opener,
        progress=lambda done, total, label: progress.append((done, total, label)),
    )
    assert prepared["platform"] == "Windows"
    assert prepared["version"] == "1.2.3"
    assert prepared["paths"] == [prepared["work_dir"] / name]
    assert prepared["paths"][0].read_bytes() == data
    assert prepared["work_dir"].parent == updates_dir
    assert progress[-1] == (len(data), len(data), name)
    assert opener.requests == [checksum_url, BASE + name]
    assert not stale.exists()
    assert unrelated.exists()


def test_prepare_update_linux_orders_split_archive_parts(tmp_path: Path) -> None:
    """Linux downloads all split parts and orders .zNN before .zip."""
    names = [
        "StanzaWeaver-Linux-1.2.3.z02",
        "StanzaWeaver-Linux-1.2.3.zip",
        "StanzaWeaver-Linux-1.2.3.z01",
    ]
    blobs = {name: name.encode() for name in names}
    checksum_url = BASE + "SHA256SUMS-Linux"
    checksum_text = "".join(
        f"{_digest(data)}  {name}\n" for name, data in blobs.items()
    )
    routes = {checksum_url: checksum_text.encode()}
    routes.update({BASE + name: data for name, data in blobs.items()})
    downloads = [
        {"name": name, "url": BASE + name, "size": len(blobs[name])} for name in names
    ]
    prepared = self_updater.prepare_update(
        _update_info("Linux", downloads),
        updates_dir=tmp_path / "updates",
        opener=_opener(routes),
    )
    assert [p.name for p in prepared["paths"]] == [
        "StanzaWeaver-Linux-1.2.3.z01",
        "StanzaWeaver-Linux-1.2.3.z02",
        "StanzaWeaver-Linux-1.2.3.zip",
    ]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"available": False}, "No update is available"),
        ({"can_update": False}, "does not provide self-update assets"),
        ({"platform": "FreeBSD"}, "not supported"),
        ({"downloads": "bad"}, "No update assets"),
        ({"downloads": []}, "No update assets"),
        ({"downloads": [1]}, "Invalid update asset"),
        ({"checksum_url": None}, "No checksum"),
    ],
)
def test_prepare_update_rejects_invalid_metadata(
    tmp_path: Path, overrides: dict[str, Any], message: str
) -> None:
    """Malformed/incomplete update metadata is rejected before downloading."""
    info = _update_info("Windows", [_asset("a.msi", b"x")])
    info.update(overrides)
    with pytest.raises(self_updater.UpdateInstallError, match=message):
        self_updater.prepare_update(info, updates_dir=tmp_path / "updates")


@pytest.mark.parametrize(
    ("downloads", "message"),
    [
        (
            [{"name": "../evil.msi", "url": BASE + "x", "size": 1}],
            "Invalid update asset",
        ),
        ([{"name": "a.msi", "url": 5, "size": 1}], "Invalid update asset"),
        (
            [
                {"name": "a.msi", "url": BASE + "a.msi", "size": 1},
                {"name": "a.msi", "url": BASE + "a.msi", "size": 1},
            ],
            "Duplicate update asset",
        ),
        (
            [{"name": "StanzaWeaver-Linux-1.2.3.z01", "url": BASE + "x", "size": 1}],
            "requires a .zip archive",
        ),
    ],
)
def test_prepare_update_rejects_bad_download_entries(
    tmp_path: Path, downloads: list[dict[str, Any]], message: str
) -> None:
    """Unsafe names, invalid URLs and duplicate names are rejected."""
    info = _update_info("Linux", downloads)
    with pytest.raises(self_updater.UpdateInstallError, match=message):
        self_updater.prepare_update(info, updates_dir=tmp_path / "updates")


def test_prepare_update_cleans_workdir_on_checksum_and_download_errors(
    tmp_path: Path,
) -> None:
    """Fetch/verification failures remove the temporary update directory."""
    name = "StanzaWeaver-Windows-1.2.3.msi"
    updates_dir = tmp_path / "updates"
    checksum_url = BASE + "SHA256SUMS-Windows"
    info = _update_info("Windows", [_asset(name, b"data")])
    # Missing checksum entry for the asset.
    with pytest.raises(self_updater.UpdateInstallError, match="No checksum"):
        self_updater.prepare_update(
            info,
            updates_dir=updates_dir,
            opener=_opener({checksum_url: b""}),
        )
    assert updates_dir.exists()
    assert not list(updates_dir.iterdir())

    # Network failure while fetching checksums.
    with pytest.raises(self_updater.UpdateInstallError, match="checksum"):
        self_updater.prepare_update(
            info,
            updates_dir=updates_dir,
            opener=_opener({}),
        )
    assert not list(updates_dir.iterdir())

    # Asset download failure after checksum fetch.
    with pytest.raises(self_updater.UpdateInstallError, match="Download failed"):
        self_updater.prepare_update(
            info,
            updates_dir=updates_dir,
            opener=_opener({checksum_url: f"{'0' * 64}  {name}\n".encode()}),
        )
    assert not list(updates_dir.iterdir())


def _prepared(
    tmp_path: Path, platform_name: str, names: list[str]
) -> tuple[dict[str, Any], Path]:
    work_dir = tmp_path / "work"
    work_dir.mkdir(exist_ok=True)
    paths: list[Path] = []
    for name in names:
        path = work_dir / name
        path.write_bytes(b"data")
        paths.append(path)
    return (
        {
            "platform": platform_name,
            "version": "1.2.3",
            "work_dir": work_dir,
            "paths": paths,
        },
        work_dir,
    )


def test_install_prepared_windows_writes_and_launches_script(
    tmp_path: Path,
) -> None:
    """Windows launches a detached PowerShell helper that waits and runs MSI."""
    prepared, work_dir = _prepared(
        tmp_path, "Windows", ["StanzaWeaver-Windows-1.2.3.msi"]
    )
    folder = work_dir / "O'Brien"
    folder.mkdir()
    msi = folder / "setup's.msi"
    msi.write_bytes(b"msi")
    exe = folder / "StanzaWeaver's.exe"
    prepared["paths"] = [msi]
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _spawn(command: list[str], **kwargs: Any) -> Any:
        calls.append((command, kwargs))
        return SimpleNamespace(pid=1)

    command = self_updater.install_prepared(
        prepared,
        executable=exe,
        pid=4321,
        spawn=_spawn,
    )
    assert calls[0][0] == command
    assert command[:2] == ["powershell.exe", "-NoProfile"]
    assert calls[0][1]["creationflags"] == (
        getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    script = Path(command[-1]).read_text(encoding="utf-8")
    assert "4321" in script
    assert "''" in script
    assert "/passive" in script and "/norestart" in script
    assert "msiexec.exe" in script
    assert "Start-Process" in script
    assert "RunAs" in script


def test_install_prepared_windows_default_exe_and_pid(tmp_path: Path) -> None:
    """Defaults use the current interpreter/executable and process id."""
    prepared, _work_dir = _prepared(tmp_path, "Windows", ["a.msi"])
    calls: list[list[str]] = []

    def _spawn(command: list[str], **_kwargs: Any) -> Any:
        calls.append(command)
        return SimpleNamespace(pid=1)

    command = self_updater.install_prepared(prepared, spawn=_spawn)
    script = Path(command[-1]).read_text(encoding="utf-8")
    assert str(os.getpid()) in script
    assert str(Path(sys.executable).resolve()) in script
    assert calls


def test_install_prepared_macos_writes_and_launches_script(
    tmp_path: Path,
) -> None:
    """MacOS stages the mounted app, swaps the bundle and reopens it."""
    prepared, _work_dir = _prepared(tmp_path, "macOS", ["StanzaWeaver-macOS-1.2.3.dmg"])
    app_root = tmp_path / "StanzaWeaver.app"
    exe = app_root / "Contents" / "MacOS" / "StanzaWeaver"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"exe")
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _spawn(command: list[str], **kwargs: Any) -> Any:
        calls.append((command, kwargs))
        return SimpleNamespace(pid=1)

    command = self_updater.install_prepared(
        prepared, executable=exe, pid=99, spawn=_spawn
    )
    assert command[0] == "/bin/sh"
    assert calls[0][1]["start_new_session"] is True
    script = Path(command[-1]).read_text(encoding="utf-8")
    assert str(app_root) in script
    assert "hdiutil attach" in script
    assert "ditto" in script
    assert 'open "$TARGET"' in script
    assert "while kill -0 99" in script


def test_install_prepared_macos_requires_app_bundle(tmp_path: Path) -> None:
    """A non-bundled executable cannot be replaced on macOS."""
    prepared, _work_dir = _prepared(tmp_path, "macOS", ["a.dmg"])
    exe = tmp_path / "bin" / "StanzaWeaver"
    exe.parent.mkdir()
    exe.write_bytes(b"exe")
    with pytest.raises(self_updater.UpdateInstallError, match="app bundle"):
        self_updater.install_prepared(
            prepared, executable=exe, spawn=lambda *a, **k: None
        )


def test_install_prepared_macos_rejects_readonly_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bundle in a read-only parent cannot be self-replaced."""
    prepared, _work_dir = _prepared(tmp_path, "macOS", ["a.dmg"])
    app_root = tmp_path / "StanzaWeaver.app"
    exe = app_root / "Contents" / "MacOS" / "StanzaWeaver"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"exe")
    monkeypatch.setattr(os, "access", lambda *_a: False)
    with pytest.raises(self_updater.UpdateInstallError, match="not writable"):
        self_updater.install_prepared(
            prepared, executable=exe, spawn=lambda *a, **k: None
        )


def test_install_prepared_linux_writes_and_launches_script(tmp_path: Path) -> None:
    """Linux extracts the split zip with unzip and swaps the install folder."""
    prepared, _work_dir = _prepared(
        tmp_path,
        "Linux",
        ["StanzaWeaver-Linux-1.2.3.z01", "StanzaWeaver-Linux-1.2.3.zip"],
    )
    install_dir = tmp_path / "installed" / "StanzaWeaver"
    install_dir.mkdir(parents=True)
    exe = install_dir / "StanzaWeaver"
    exe.write_bytes(b"exe")
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _spawn(command: list[str], **kwargs: Any) -> Any:
        calls.append((command, kwargs))
        return SimpleNamespace(pid=1)

    command = self_updater.install_prepared(
        prepared,
        executable=exe,
        pid=77,
        spawn=_spawn,
        which=lambda _name: "/usr/bin/unzip",
    )
    assert command[0] == "/bin/sh"
    assert calls[0][1]["start_new_session"] is True
    script = Path(command[-1]).read_text(encoding="utf-8")
    assert "/usr/bin/unzip" in script
    assert str(install_dir) in script
    assert "while kill -0 77" in script
    assert "mv " in script


def test_install_prepared_linux_requires_unzip(tmp_path: Path) -> None:
    """Linux self-update reports a missing unzip dependency."""
    prepared, _work_dir = _prepared(tmp_path, "Linux", ["a.zip"])
    install_dir = tmp_path / "installed"
    install_dir.mkdir()
    with pytest.raises(self_updater.UpdateInstallError, match="unzip"):
        self_updater.install_prepared(
            prepared,
            executable=install_dir / "StanzaWeaver",
            spawn=lambda *a, **k: None,
            which=lambda _name: None,
        )


def test_install_prepared_linux_rejects_readonly_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux refuses when the installation directory cannot be replaced."""
    prepared, _work_dir = _prepared(tmp_path, "Linux", ["a.zip"])
    install_dir = tmp_path / "StanzaWeaver"
    install_dir.mkdir()
    (install_dir / "StanzaWeaver").write_bytes(b"exe")
    monkeypatch.setattr(os, "access", lambda *_a: False)
    with pytest.raises(self_updater.UpdateInstallError, match="not writable"):
        self_updater.install_prepared(
            prepared,
            executable=install_dir / "StanzaWeaver",
            spawn=lambda *a, **k: None,
            which=lambda _name: "/usr/bin/unzip",
        )


def test_install_prepared_linux_rejects_renamed_directory(tmp_path: Path) -> None:
    """Linux refuses to replace a directory not named StanzaWeaver."""
    prepared, _work_dir = _prepared(tmp_path, "Linux", ["a.zip"])
    install_dir = tmp_path / "Downloads"
    install_dir.mkdir()
    with pytest.raises(self_updater.UpdateInstallError, match="Not a packaged"):
        self_updater.install_prepared(
            prepared,
            executable=install_dir / "StanzaWeaver",
            spawn=lambda *a, **k: None,
            which=lambda _name: "/usr/bin/unzip",
        )


def test_install_prepared_rejects_unknown_platform_and_spawn_error(
    tmp_path: Path,
) -> None:
    """Unsupported platforms and launcher failures are surfaced clearly."""
    prepared, _work_dir = _prepared(tmp_path, "FreeBSD", ["a"])
    with pytest.raises(self_updater.UpdateInstallError, match="not supported"):
        self_updater.install_prepared(prepared, spawn=lambda *a, **k: None)

    win, _ = _prepared(tmp_path, "Windows", ["a.msi"])

    def _fail(*_a: Any, **_k: Any) -> Any:
        raise OSError("spawn denied")

    with pytest.raises(self_updater.UpdateInstallError, match="Unable to start"):
        self_updater.install_prepared(win, spawn=_fail)
