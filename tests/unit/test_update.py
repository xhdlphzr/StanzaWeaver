# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for version resolution and GitHub update checking."""

from __future__ import annotations

import json
import platform as platform_module
import sys
import tomllib
from pathlib import Path
from typing import Any, Self

import pytest

from src import update, version


def _response(payload: Any) -> Any:
    """Build a fake urlopen response context manager.

    Args:
        payload: JSON-serializable response body.

    Returns:
        Fake response object usable as a context manager.

    """

    class _Response:
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(payload).encode("utf-8")

    return _Response()


def test_parse_version_valid_and_invalid() -> None:
    """Version tags are parsed with or without a leading v."""
    assert str(update.parse_version("v1.2.3")) == "1.2.3"
    assert str(update.parse_version("1.2.3")) == "1.2.3"
    assert update.parse_version("") is None
    assert update.parse_version("invalid") is None
    assert update.parse_version(None) is None


def test_detect_platform_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    """Known platforms map to release asset names; unknown names pass through."""
    assert update.detect_platform() in {"Windows", "macOS", "Linux", "FreeBSD"}
    monkeypatch.setattr(platform_module, "system", lambda: "Darwin")
    assert update.detect_platform() == "macOS"
    monkeypatch.setattr(platform_module, "system", lambda: "FreeBSD")
    assert update.detect_platform() == "FreeBSD"


def test_find_installer_asset() -> None:
    """Native MSI/DMG assets are selected; Linux has no single-file installer."""
    assets = [
        {"name": "StanzaWeaver-Windows-1.3.0.msi"},
        {"name": "StanzaWeaver-macOS-1.3.0.dmg"},
        {"name": "other"},
    ]
    windows = update.find_installer_asset(assets, "Windows", "1.3.0")
    assert windows is not None
    assert windows["name"].endswith(".msi")
    assert update.find_installer_asset(assets, "macOS", "1.3.0") is not None
    assert update.find_installer_asset(assets, "Linux", "1.3.0") is None
    assert update.find_installer_asset("bad", "Windows", "1.3.0") is None
    assert update.find_installer_asset(assets, "FreeBSD", "1.3.0") is None


def test_is_stable_release() -> None:
    """Draft, prerelease and pre-release tags are not stable."""
    assert update.is_stable_release({"tag_name": "v1.2.3"})
    assert not update.is_stable_release({"tag_name": "v1.2.3", "draft": True})
    assert not update.is_stable_release({"tag_name": "v1.2.3", "prerelease": True})
    assert not update.is_stable_release({"tag_name": "v1.2.3-beta.1"})
    assert not update.is_stable_release({"tag_name": "nope"})
    assert not update.is_stable_release({})


def test_fetch_latest_release_success_and_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The network helper picks the newest stable release and reports failures."""
    releases = [
        {"tag_name": "v2.0.0-beta.1", "prerelease": True},
        {"tag_name": "v1.9.0", "prerelease": False},
        {"tag_name": "v1.10.0", "prerelease": True},
        {"tag_name": "v1.8.0", "prerelease": False},
    ]
    monkeypatch.setattr(
        update, "urlopen", lambda *_args, **_kwargs: _response(releases)
    )
    assert update._fetch_latest_release()["tag_name"] == "v1.9.0"

    monkeypatch.setattr(update, "urlopen", lambda *_args, **_kwargs: _response([]))
    with pytest.raises(update.UpdateError):
        update._fetch_latest_release()

    monkeypatch.setattr(update, "urlopen", lambda *_args, **_kwargs: _response({}))
    with pytest.raises(update.UpdateError):
        update._fetch_latest_release()

    def _fail(*_args: object, **_kwargs: object) -> Any:
        raise OSError("offline")

    monkeypatch.setattr(update, "urlopen", _fail)
    with pytest.raises(update.UpdateError):
        update._fetch_latest_release()


def test_build_result_and_invalid_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    """Result building includes links and rejects unusable tags."""
    monkeypatch.setattr(update, "detect_platform", lambda: "Windows")
    payload = {
        "tag_name": "v1.3.0",
        "html_url": "https://example.test/release",
        "body": "notes",
        "assets": [
            {
                "name": "StanzaWeaver-Windows-1.3.0.msi",
                "browser_download_url": "https://example.test/installer.msi",
            }
        ],
    }
    result = update._build_result(payload, "1.2.0")
    assert result["available"] is True
    assert result["installer_url"].endswith("installer.msi")
    assert result["release_url"].endswith("/release")
    assert result["notes"] == "notes"

    same = update._build_result({**payload, "tag_name": "v1.2.0"}, "1.2.0")
    assert same["available"] is False

    with pytest.raises(update.UpdateError):
        update._build_result({"tag_name": "nope"}, "1.2.0")
    with pytest.raises(update.UpdateError):
        update._build_result({"tag_name": "v1.4.0-rc.1"}, "1.2.0")


def test_check_for_update_cache_and_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    """Successful results are cached until cleared."""
    update.clear_update_cache()
    monkeypatch.setattr(update, "detect_platform", lambda: "Linux")
    calls = {"count": 0}

    def fake_fetch() -> dict[str, Any]:
        calls["count"] += 1
        return {"tag_name": "v2.0.0", "html_url": "", "body": "", "assets": []}

    first = update.check_for_update("1.0.0", fetch=fake_fetch, now=100.0)
    second = update.check_for_update("1.0.0", fetch=fake_fetch, now=101.0)
    assert first["available"] is True
    assert second == first
    assert calls["count"] == 1
    update.clear_update_cache()
    update.check_for_update("1.0.0", fetch=fake_fetch, now=102.0)
    assert calls["count"] == 2


def test_get_version_source_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """Source runs read pyproject and the env override wins."""
    monkeypatch.delenv(version.VERSION_ENV, raising=False)
    with Path("pyproject.toml").open("rb") as handle:
        expected = tomllib.load(handle)["project"]["version"]
    assert version.get_version() == expected
    monkeypatch.setenv(version.VERSION_ENV, "9.9.9")
    assert version.get_version() == "9.9.9"


def test_get_version_frozen_locations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Frozen builds read version.json from _MEIPASS or next to the executable."""
    monkeypatch.delenv(version.VERSION_ENV, raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "StanzaWeaver"))
    (tmp_path / "version.json").write_text('{"version": "2.0.0"}', encoding="utf-8")
    assert version.get_version() == "2.0.0"

    meipass = tmp_path / "bundle"
    meipass.mkdir()
    (meipass / "version.json").write_text('{"version": "3.0.0"}', encoding="utf-8")
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)
    assert version.get_version() == "3.0.0"

    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    (tmp_path / "version.json").unlink()
    assert version.get_version() == version.UNKNOWN_VERSION


def test_version_helpers_reject_bad_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed JSON/TOML and missing fields fall back to None."""
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("not json", encoding="utf-8")
    assert version._read_json_version(bad_json) is None
    not_object = tmp_path / "list.json"
    not_object.write_text("[]", encoding="utf-8")
    assert version._read_json_version(not_object) is None
    no_version = tmp_path / "none.json"
    no_version.write_text('{"x": 1}', encoding="utf-8")
    assert version._read_json_version(no_version) is None
    non_string = tmp_path / "number.json"
    non_string.write_text('{"version": 1}', encoding="utf-8")
    assert version._read_json_version(non_string) is None
    missing = tmp_path / "missing.json"
    assert version._read_json_version(missing) is None

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("not toml", encoding="utf-8")
    assert version._read_pyproject_version(bad_toml) is None
    no_project = tmp_path / "no_project.toml"
    no_project.write_text("[tool]\nx = 1\n", encoding="utf-8")
    assert version._read_pyproject_version(no_project) is None
    no_version_toml = tmp_path / "no_version.toml"
    no_version_toml.write_text("[project]\nname = 'x'\n", encoding="utf-8")
    assert version._read_pyproject_version(no_version_toml) is None
    assert version._read_pyproject_version(tmp_path / "missing.toml") is None


def test_build_result_missing_installer_url(monkeypatch: pytest.MonkeyPatch) -> None:
    """A native installer without a URL yields no installer link."""
    monkeypatch.setattr(update, "detect_platform", lambda: "Windows")
    payload = {
        "tag_name": "v1.3.0",
        "assets": [{"name": "StanzaWeaver-Windows-1.3.0.msi"}],
    }
    result = update._build_result(payload, "1.2.0")
    assert result["installer_url"] is None


def test_fetch_latest_release_sends_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """A token adds an Authorization header; an empty token does not."""
    seen: list[str | None] = []

    def fake_urlopen(request: Any, **_kwargs: Any) -> Any:
        seen.append(request.headers.get("Authorization"))
        return _response([{"tag_name": "v1.0.0"}])

    monkeypatch.setattr(update, "urlopen", fake_urlopen)
    update._fetch_latest_release(" tok ")
    update._fetch_latest_release("")
    assert seen[0] == "Bearer tok"
    assert seen[1] is None


def test_fetch_latest_release_rejects_unsafe_token() -> None:
    """Embedded newlines are rejected instead of reaching an HTTP header."""
    with pytest.raises(update.UpdateError):
        update._fetch_latest_release("bad\r\ntoken")


def test_update_cache_is_separate_per_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing the token bypasses a cache entry made for another token."""
    update.clear_update_cache()
    calls: list[int] = []

    def fake_fetch() -> dict[str, Any]:
        calls.append(1)
        return {"tag_name": "v2.0.0", "assets": []}

    update.check_for_update("1.0.0", fetch=fake_fetch, now=1.0, token="a")
    update.check_for_update("1.0.0", fetch=fake_fetch, now=2.0, token="b")
    assert len(calls) == 2


def test_release_channel_policy() -> None:
    """Stable rejects prereleases; prerelease accepts stable and prerelease."""
    stable = {"tag_name": "v6.5.0"}
    pre = {"tag_name": "v6.6.0rc1"}
    flagged = {"tag_name": "v6.6.0", "prerelease": True}
    draft = {"tag_name": "v6.6.0", "draft": True}
    assert update.is_release_allowed(stable, "stable")
    assert not update.is_release_allowed(pre, "stable")
    assert not update.is_release_allowed(flagged, "stable")
    assert not update.is_release_allowed(draft, "prerelease")
    assert update.is_release_allowed(pre, "prerelease")
    assert update.is_release_allowed(stable, "prerelease")


def test_fetch_latest_release_channel_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The prerelease channel can select a newer prerelease."""
    releases = [
        {"tag_name": "v6.5.0"},
        {"tag_name": "v6.6.0rc1"},
    ]
    monkeypatch.setattr(
        update, "urlopen", lambda *_args, **_kwargs: _response(releases)
    )
    assert update._fetch_latest_release(channel="stable")["tag_name"] == "v6.5.0"
    assert update._fetch_latest_release(channel="prerelease")["tag_name"] == "v6.6.0rc1"


def test_build_result_channel_policy() -> None:
    """Result building enforces the requested channel."""
    with pytest.raises(update.UpdateError):
        update._build_result({"tag_name": "v6.6.0rc1"}, "6.5.0")
    result = update._build_result(
        {"tag_name": "v6.6.0rc1", "assets": []},
        "6.5.0",
        channel="prerelease",
    )
    assert result["available"] is True
    assert result["channel"] == "prerelease"


def test_build_result_selects_downloads_and_checksums(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows/macOS/Linux releases advertise verified self-update downloads."""
    checksum_names = {
        "Windows": "SHA256SUMS-Windows",
        "macOS": "SHA256SUMS-macOS",
        "Linux": "SHA256SUMS-Linux",
    }
    for platform_name, installer in (
        ("Windows", "StanzaWeaver-Windows-1.3.0.msi"),
        ("macOS", "StanzaWeaver-macOS-1.3.0.dmg"),
    ):
        monkeypatch.setattr(update, "detect_platform", lambda p=platform_name: p)
        assets = [
            {
                "name": installer,
                "browser_download_url": f"https://example.test/{installer}",
                "size": 123,
            },
            {
                "name": checksum_names[platform_name],
                "browser_download_url": f"https://example.test/{checksum_names[platform_name]}",
            },
        ]
        result = update._build_result({"tag_name": "v1.3.0", "assets": assets}, "1.2.0")
        assert result["can_update"] is True
        assert result["installer_url"] == f"https://example.test/{installer}"
        assert result["checksum_url"] == (
            f"https://example.test/{checksum_names[platform_name]}"
        )
        assert result["downloads"] == [
            {
                "name": installer,
                "url": f"https://example.test/{installer}",
                "size": 123,
            }
        ]

    monkeypatch.setattr(update, "detect_platform", lambda: "Linux")
    names = [
        "StanzaWeaver-Linux-1.3.0.z02",
        "StanzaWeaver-Linux-1.3.0.zip",
        "StanzaWeaver-Linux-1.3.0.z01",
    ]
    linux_assets = [
        {
            "name": name,
            "browser_download_url": f"https://example.test/{name}",
            "size": i,
        }
        for i, name in enumerate(names)
    ] + [
        1,
        {"name": 123, "browser_download_url": "u"},
        {
            "name": "StanzaWeaver-Linux-1.3.0.z03",
            "browser_download_url": 5,
        },
        {
            "name": "SHA256SUMS-Linux",
            "browser_download_url": "https://example.test/SHA256SUMS-Linux",
        },
    ]
    result = update._build_result(
        {"tag_name": "v1.3.0", "assets": linux_assets}, "1.2.0"
    )
    assert result["can_update"] is True
    assert result["installer_url"] is None
    assert [item["name"] for item in result["downloads"]] == [
        "StanzaWeaver-Linux-1.3.0.z01",
        "StanzaWeaver-Linux-1.3.0.z02",
        "StanzaWeaver-Linux-1.3.0.zip",
    ]


@pytest.mark.parametrize("platform_name", ["Windows", "macOS", "Linux"])
def test_build_result_without_checksums_disables_self_update(
    monkeypatch: pytest.MonkeyPatch, platform_name: str
) -> None:
    """Missing checksum or asset URLs make can_update false."""
    monkeypatch.setattr(update, "detect_platform", lambda: platform_name)
    assets_by_platform = {
        "Windows": [
            {"name": "StanzaWeaver-Windows-1.3.0.msi", "browser_download_url": "u"}
        ],
        "macOS": [
            {"name": "StanzaWeaver-macOS-1.3.0.dmg", "browser_download_url": "u"}
        ],
        "Linux": [
            {"name": "StanzaWeaver-Linux-1.3.0.zip", "browser_download_url": "u"}
        ],
    }
    result = update._build_result(
        {"tag_name": "v1.3.0", "assets": assets_by_platform[platform_name]}, "1.2.0"
    )
    assert result["available"] is True
    assert result["can_update"] is False
    assert result["checksum_url"] is None

    bad_assets = [1, {"name": "SHA256SUMS-" + platform_name, "browser_download_url": 5}]
    bad = update._build_result({"tag_name": "v1.3.0", "assets": bad_assets}, "1.2.0")
    assert bad["downloads"] == []
    assert bad["can_update"] is False


def test_build_result_unknown_platform_and_bad_asset_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown platforms and malformed assets cannot trigger self-update."""
    monkeypatch.setattr(update, "detect_platform", lambda: "FreeBSD")
    result = update._build_result(
        {"tag_name": "v1.3.0", "assets": [{"name": "x", "browser_download_url": "y"}]},
        "1.2.0",
    )
    assert result["downloads"] == []
    assert result["can_update"] is False
    assert result["checksum_url"] is None

    monkeypatch.setattr(update, "detect_platform", lambda: "Windows")
    # Malformed asset list entries are ignored without raising.
    result = update._build_result({"tag_name": "v1.3.0", "assets": "bad"}, "1.2.0")
    assert result["downloads"] == []
