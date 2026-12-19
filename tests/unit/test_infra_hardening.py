# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for the infrastructure hardening audit (F1-F13, F26).

Covers config persistence/atomicity, update cache/asset selection, version
metadata decoding, logging failure fallback, model deserialization and the
MSI same-version upgrade policy.
"""

from __future__ import annotations

import getpass
import json
import logging
import os
import stat
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src import config as config_module
from src import logging_setup as logging_setup_module
from src import update as update_module
from src import version as version_module
from src.models.syllable import Syllable
from src.models.word import Word

# --------------------------------------------------------------------------- #
# Config persistence / concurrency (F1-F5)
# --------------------------------------------------------------------------- #


def _write_config(path: Path, data: dict[str, Any]) -> None:
    """Write a config dictionary to ``path`` as JSON.

    Args:
        path: Destination path.
        data: Config dictionary.

    """
    path.write_text(json.dumps(data), encoding="utf-8")


def test_save_before_load_preserves_existing_config(tmp_path: Path) -> None:
    """Saving an unloaded Config must not overwrite the on-disk file (F1)."""
    path = tmp_path / "config.json"
    original = {
        "writer": {"base_url": "u", "api_key": "SECRET", "model": "m"},
        "github_token": "ghp_keep",
        "language": "zh",
    }
    _write_config(path, original)
    config_module.Config(path).save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == original


def test_save_merges_concurrent_instance_changes(tmp_path: Path) -> None:
    """Two loaded instances must not lose each other's updates (F4)."""
    path = tmp_path / "config.json"
    _write_config(
        path,
        {
            "writer": {"base_url": "old", "api_key": "k", "model": "m"},
            "github_token": "",
        },
    )
    first = config_module.Config(path)
    second = config_module.Config(path)
    # Both instances load the original file before either saves.
    assert second.writer["base_url"] == "old"
    first.writer = {"base_url": "new-A", "api_key": "k", "model": "m"}
    first.save()
    second.github_token = "tok-B"
    second.save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["writer"]["base_url"] == "new-A"
    assert saved["github_token"] == "tok-B"


@pytest.mark.parametrize("content", ["not valid json {", "[]", "null", '"text"', "123"])
def test_bad_config_file_falls_back_and_is_backed_up(
    tmp_path: Path, content: str
) -> None:
    """Corrupt/non-object JSON falls back to defaults and keeps a backup (F2/F4)."""
    path = tmp_path / "config.json"
    path.write_text(content, encoding="utf-8")
    cfg = config_module.Config(path)
    assert cfg.writer["model"] == config_module.DEFAULT_WRITER["model"]
    assert cfg.github_token == ""
    assert cfg.update_channel == "stable"
    backup = tmp_path / "config.json.corrupt"
    assert backup.exists()
    assert backup.read_text(encoding="utf-8") == content


def test_corrupt_config_backup_failure_is_tolerated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing backup copy must not prevent fallback to defaults."""
    path = tmp_path / "config.json"
    path.write_text("[]", encoding="utf-8")

    def _fail_copy(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("copy denied")

    monkeypatch.setattr("shutil.copy2", _fail_copy)
    cfg = config_module.Config(path)
    assert cfg.writer["model"] == config_module.DEFAULT_WRITER["model"]


def test_non_utf8_config_is_backed_up_and_falls_back(tmp_path: Path) -> None:
    """Invalid UTF-8 config bytes trigger corrupt-file recovery, not a crash."""
    path = tmp_path / "config.json"
    path.write_bytes(b"\xff\xfe\x00not-utf8")
    cfg = config_module.Config(path)
    assert cfg.writer["model"] == config_module.DEFAULT_WRITER["model"]
    assert cfg.github_token == ""
    backup = tmp_path / "config.json.corrupt"
    assert backup.exists()
    assert backup.read_bytes() == b"\xff\xfe\x00not-utf8"


def test_corrupt_config_is_backed_up_before_save_overwrites(
    tmp_path: Path,
) -> None:
    """A corrupt file encountered during save is backed up before replacement."""
    path = tmp_path / "config.json"
    path.write_text("{broken", encoding="utf-8")
    cfg = config_module.Config(path)
    cfg.github_token = "new-token"
    cfg.save()
    assert (tmp_path / "config.json.corrupt").read_text(encoding="utf-8") == "{broken"
    assert json.loads(path.read_text(encoding="utf-8")) == {"github_token": "new-token"}


def test_save_failure_preserves_original_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing serialization must leave the old file intact (atomic save, F4)."""
    path = tmp_path / "config.json"
    _write_config(path, {"writer": {"base_url": "old", "api_key": "k", "model": "m"}})
    cfg = config_module.Config(path)
    assert cfg.writer["base_url"] == "old"
    cfg.writer = {"base_url": "new", "api_key": "k", "model": "m"}

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr("json.dump", _boom)
    with pytest.raises(RuntimeError):
        cfg.save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["writer"]["base_url"] == "old"
    assert list(tmp_path.glob("*.tmp")) == []


def test_transaction_rolls_back_in_memory_on_error(tmp_path: Path) -> None:
    """Config.transaction restores in-memory state when validation fails (F3)."""
    path = tmp_path / "config.json"
    _write_config(path, {"writer": {"base_url": "old", "api_key": "k", "model": "m"}})
    cfg = config_module.Config(path)
    with pytest.raises(ValueError, match="bad channel"), cfg.transaction():
        cfg.update_channel = "prerelease"
        cfg.github_token = "tok"
        raise ValueError("bad channel")
    assert cfg.update_channel == "stable"
    assert cfg.github_token == ""


def test_transaction_commits_changes_and_saves(tmp_path: Path) -> None:
    """A successful transaction persists all staged fields."""
    path = tmp_path / "config.json"
    cfg = config_module.Config(path)
    with cfg.transaction():
        cfg.github_token = "tok"
        cfg.update_channel = "prerelease"
        cfg.save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"github_token": "tok", "update_channel": "prerelease"}


def test_save_applies_direct_data_additions_and_removals(tmp_path: Path) -> None:
    """Changes made through the raw data mapping are merged into the file."""
    path = tmp_path / "config.json"
    _write_config(path, {"github_token": "tok", "language": "zh"})
    cfg = config_module.Config(path)
    del cfg.data["github_token"]
    cfg.data["extra"] = 1
    cfg.save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"language": "zh", "extra": 1}


def test_save_uses_restrictive_file_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The config file is chmodded to 0600 after the atomic replace (F5)."""
    calls: list[tuple[str, int]] = []

    def _fake_chmod(path: Any, mode: int) -> None:
        calls.append((str(path), mode))

    monkeypatch.setattr("os.chmod", _fake_chmod)
    path = tmp_path / "config.json"
    cfg = config_module.Config(path)
    cfg.github_token = "tok"
    cfg.save()
    assert any(mode == 0o600 and Path(p) == path for p, mode in calls)


def test_transaction_reentrant_nested_save(tmp_path: Path) -> None:
    """Nested transactions and save inside a transaction do not deadlock."""
    path = tmp_path / "config.json"
    cfg = config_module.Config(path)
    with cfg.transaction():
        cfg.github_token = "outer"
        with cfg.transaction():
            cfg.update_channel = "prerelease"
        cfg.save()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"github_token": "outer", "update_channel": "prerelease"}


# --------------------------------------------------------------------------- #
# Update cache / asset selection / unknown version (F6, F8-F10)
# --------------------------------------------------------------------------- #


def _release(**overrides: Any) -> dict[str, Any]:
    """Build a minimal stable release payload with Windows installer asset.

    Args:
        **overrides: Fields overriding the defaults.

    Returns:
        GitHub release payload dictionary.

    """
    payload: dict[str, Any] = {
        "tag_name": "v2.0.0",
        "html_url": "https://example.test/release",
        "body": "notes",
        "assets": [
            {
                "name": "StanzaWeaver-Windows-2.0.0.msi",
                "browser_download_url": "https://example.test/installer.msi",
            }
        ],
    }
    payload.update(overrides)
    return payload


def test_update_cache_key_includes_current_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cached verdict for one current version is not reused for another (F6)."""
    update_module.clear_update_cache()
    monkeypatch.setattr(update_module, "detect_platform", lambda: "Linux")
    calls: list[int] = []

    def _fetch() -> dict[str, Any]:
        calls.append(1)
        return _release(assets=[])

    first = update_module.check_for_update("1.0.0", fetch=_fetch, now=100.0)
    second = update_module.check_for_update("9.9.9", fetch=_fetch, now=101.0)
    assert first["available"] is True
    assert second["current_version"] == "9.9.9"
    assert second["available"] is False
    assert len(calls) == 2


def test_update_force_bypasses_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """force=True triggers a fresh fetch even while the cache is warm (F8)."""
    update_module.clear_update_cache()
    monkeypatch.setattr(update_module, "detect_platform", lambda: "Linux")
    calls: list[int] = []

    def _fetch() -> dict[str, Any]:
        calls.append(1)
        return _release(assets=[])

    update_module.check_for_update("1.0.0", fetch=_fetch, now=100.0)
    update_module.check_for_update("1.0.0", fetch=_fetch, now=101.0, force=True)
    assert len(calls) == 2


def test_update_cache_expires_and_rejects_clock_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cache honors its TTL and treats a backwards clock as invalid (F8)."""
    update_module.clear_update_cache()
    monkeypatch.setattr(update_module, "detect_platform", lambda: "Linux")
    calls: list[int] = []

    def _fetch() -> dict[str, Any]:
        calls.append(1)
        return _release(assets=[])

    update_module.check_for_update("1.0.0", fetch=_fetch, now=100.0)
    update_module.check_for_update(
        "1.0.0", fetch=_fetch, now=100.0 + update_module.CACHE_TTL
    )
    assert len(calls) == 2
    update_module.check_for_update("1.0.0", fetch=_fetch, now=0.0)
    assert len(calls) == 3


def test_update_unknown_current_version_is_not_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unparseable running version must not claim an update (F9)."""
    monkeypatch.setattr(update_module, "detect_platform", lambda: "Linux")
    payload = _release()
    unknown = update_module._build_result(payload, "dev-build")
    assert unknown["available"] is False
    assert unknown["current_version_valid"] is False
    fallback = update_module._build_result(payload, version_module.UNKNOWN_VERSION)
    assert fallback["available"] is False
    valid = update_module._build_result(payload, "1.0.0")
    assert valid["available"] is True
    assert valid["current_version_valid"] is True


def test_update_asset_lookup_uses_raw_tag_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-canonical tag versions still match assets named with the raw tag (F10)."""
    monkeypatch.setattr(update_module, "detect_platform", lambda: "Windows")
    payload = _release(
        tag_name="v6.5.0-1",
        assets=[
            {
                "name": "StanzaWeaver-Windows-6.5.0-1.msi",
                "browser_download_url": "https://example.test/raw.msi",
            }
        ],
    )
    result = update_module._build_result(payload, "6.5.0")
    assert result["latest_version"] == "6.5.0.post1"
    assert result["installer_name"] == "StanzaWeaver-Windows-6.5.0-1.msi"
    assert result["installer_url"] == "https://example.test/raw.msi"


# --------------------------------------------------------------------------- #
# Version decoding (F11)
# --------------------------------------------------------------------------- #


def test_pyproject_reader_tolerates_invalid_utf8(tmp_path: Path) -> None:
    """Invalid bytes in pyproject.toml fall back to None instead of raising."""
    bad = tmp_path / "pyproject.toml"
    bad.write_bytes(b"[project]\nname='x'\nversion='1.0.0'\n# \xff\xfe\n")
    assert version_module._read_pyproject_version(bad) is None


def test_json_version_reader_tolerates_invalid_utf8(tmp_path: Path) -> None:
    """Invalid bytes in version.json fall back to None instead of raising."""
    bad = tmp_path / "version.json"
    bad.write_bytes(b'{"version": "1.0.0"} \xff')
    assert version_module._read_json_version(bad) is None


# --------------------------------------------------------------------------- #
# Logging fallback / permissions (F12, F13)
# --------------------------------------------------------------------------- #


@pytest.fixture()
def logging_state(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run setup_logging from a clean state and restore the global logging state."""
    root = logging.getLogger()
    previous_handlers = list(root.handlers)
    previous_level = root.level
    for handler in previous_handlers:
        root.removeHandler(handler)
    monkeypatch.setattr(logging_setup_module, "_configured", False)
    yield root
    for handler in list(root.handlers):
        root.removeHandler(handler)
        from contextlib import suppress

        with suppress(Exception):
            handler.close()
    for handler in previous_handlers:
        root.addHandler(handler)
    root.setLevel(previous_level)


def test_setup_logging_creates_secure_handlers(
    tmp_path: Path, logging_state: Any
) -> None:
    """A normal setup attaches file+console handlers and restricts permissions."""
    logs_dir = tmp_path / "logs"
    logger = logging_setup_module.setup_logging(logs_dir=logs_dir)
    assert logging_setup_module._configured is True
    assert logger.name == "stanzaweaver"
    handlers = logging_state.handlers
    assert any(isinstance(h, logging.FileHandler) for h in handlers)
    assert any(type(h) is logging.StreamHandler for h in handlers)
    log_file = logs_dir / "stanza.log"
    assert log_file.exists()
    logger.info("audit-marker")
    for handler in handlers:
        handler.flush()
    assert "audit-marker" in log_file.read_text(encoding="utf-8")
    if os.name == "posix":
        assert stat.S_IMODE(log_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(logs_dir.stat().st_mode) == 0o700


def test_setup_logging_existing_dir_does_not_chmod_it(
    tmp_path: Path, logging_state: Any
) -> None:
    """Pre-existing log directories are left alone while the file is secured."""
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    logging_setup_module.setup_logging(logs_dir=logs_dir)
    assert (logs_dir / "stanza.log").exists()
    assert logging_state.handlers


def test_setup_logging_falls_back_to_console_when_dir_creation_fails(
    tmp_path: Path, logging_state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A permission failure creating the log dir falls back to console only (F12)."""
    logs_dir = tmp_path / "blocked"

    def _deny(self: Path, *args: Any, **kwargs: Any) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "mkdir", _deny)
    logger = logging_setup_module.setup_logging(logs_dir=logs_dir)
    assert logger.name == "stanzaweaver"
    assert logging_setup_module._configured is True
    assert not any(isinstance(h, logging.FileHandler) for h in logging_state.handlers)
    assert sum(type(h) is logging.StreamHandler for h in logging_state.handlers) == 1
    # A second call is a no-op and does not add a duplicate handler.
    logging_setup_module.setup_logging(logs_dir=logs_dir)
    assert sum(type(h) is logging.StreamHandler for h in logging_state.handlers) == 1


def test_setup_logging_falls_back_when_file_handler_fails(
    tmp_path: Path, logging_state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file-handler open failure falls back to console logging (F12)."""
    logs_dir = tmp_path / "logs"

    def _deny(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("cannot open log file")

    monkeypatch.setattr(logging_setup_module, "_SecureRotatingFileHandler", _deny)
    logger = logging_setup_module.setup_logging(logs_dir=logs_dir)
    assert logger.name == "stanzaweaver"
    assert logging_setup_module._configured is True
    assert not any(isinstance(h, logging.FileHandler) for h in logging_state.handlers)
    assert sum(type(h) is logging.StreamHandler for h in logging_state.handlers) == 1


def test_setup_logging_permission_chmod_failure_is_tolerated(
    tmp_path: Path, logging_state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failing chmod leaves logging operational and does not raise (F13)."""
    logs_dir = tmp_path / "logs"

    def _deny(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("chmod denied")

    monkeypatch.setattr(logging_setup_module.sys, "platform", "linux")
    monkeypatch.setattr("os.chmod", _deny)
    logging_setup_module.setup_logging(logs_dir=logs_dir)
    assert logging_setup_module._configured is True
    assert (logs_dir / "stanza.log").exists()
    assert any(isinstance(h, logging.FileHandler) for h in logging_state.handlers)


def test_set_mode_posix_uses_chmod(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The POSIX path uses chmod directly and reports failures."""
    target = tmp_path / "log.txt"
    target.write_text("x", encoding="utf-8")
    monkeypatch.setattr(logging_setup_module.sys, "platform", "linux")
    assert logging_setup_module._set_mode(target, 0o600) is True
    monkeypatch.setattr(
        "os.chmod",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("denied")),
    )
    assert logging_setup_module._set_mode(target, 0o600) is False


# --------------------------------------------------------------------------- #
# Models (F26)
# --------------------------------------------------------------------------- #


def test_syllable_from_dict_normalizes_none_and_keeps_extra_attributes() -> None:
    """None fields become empty strings and custom attributes survive (F26)."""
    syl = Syllable.from_dict(
        {
            "onset": None,
            "nucleus": 3,
            "coda": None,
            "attributes": {
                "tone": None,
                "stress": "heavy",
                "length": None,
                "custom": "x",
            },
        }
    )
    assert syl.onset == ""
    assert syl.nucleus == "3"
    assert syl.coda == ""
    assert syl.attributes == {
        "tone": "",
        "stress": "heavy",
        "length": "",
        "custom": "x",
    }
    round_trip = Syllable.from_dict(syl.to_dict())
    assert round_trip == syl


def test_syllable_from_dict_non_dict_returns_default() -> None:
    """A non-dict payload does not crash the deserializer."""
    syl = Syllable.from_dict("not-a-dict")
    assert syl.text == ""
    assert syl.attributes == {"tone": "", "stress": "", "length": ""}


def test_word_from_dict_normalizes_none_and_bad_syllables() -> None:
    """Word.from_dict tolerates None fields and a non-list syllables value."""
    word = Word.from_dict(
        {"text": None, "language": None, "meaning": None, "syllables": "bad"}
    )
    assert word.text == ""
    assert word.language == ""
    assert word.meaning == ""
    assert word.syllables == []
    empty = Word.from_dict("not-a-dict")
    assert empty.text == ""
    assert empty.syllables == []


# --------------------------------------------------------------------------- #
# MSI same-version upgrade policy (F7)
# --------------------------------------------------------------------------- #


def test_product_wxs_allows_same_version_upgrades() -> None:
    """All 6.5.0rcN MSIs share ProductVersion 6.5.0, so same-version upgrades must work."""
    root = Path(__file__).resolve().parents[2]
    document = ET.parse(root / "packaging" / "windows" / "Product.wxs").getroot()
    namespace = {"wix": "http://wixtoolset.org/schemas/v4/wxs"}
    package = document.find("wix:Package", namespace)
    assert package is not None
    major = package.find("wix:MajorUpgrade", namespace)
    assert major is not None
    assert major.get("AllowSameVersionUpgrades") == "yes"


def test_set_mode_windows_restricts_acl_with_icacls(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows permission hardening uses icacls ACLs instead of os.chmod."""
    folder = tmp_path / "logs"
    folder.mkdir()
    file_path = folder / "stanza.log"
    file_path.write_text("x", encoding="utf-8")
    calls: list[list[str]] = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(getpass, "getuser", lambda: "alice")
    monkeypatch.delenv("USERDOMAIN", raising=False)

    def _run(cmd: list[str], **_kwargs: Any) -> Any:
        calls.append(cmd)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(
        subprocess,
        "run",
        _run,
    )
    assert logging_setup_module._set_mode(folder, 0o700) is True
    assert logging_setup_module._set_mode(file_path, 0o600) is True
    assert calls[0][:3] == ["icacls", str(folder), "/inheritance:r"]
    assert "alice:(OI)(CI)F" in calls[0]
    assert "alice:F" in calls[1]
    monkeypatch.setenv("USERDOMAIN", "PC")
    assert logging_setup_module._set_mode(file_path, 0o600) is True
    assert "PC\\alice:F" in calls[2]
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=5),
    )
    assert logging_setup_module._set_mode(file_path, 0o600) is False
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("no icacls")),
    )
    assert logging_setup_module._set_mode(file_path, 0o600) is False
