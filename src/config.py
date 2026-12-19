# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Application configuration (multi-endpoint LLM).

The config file lives at ~/.stanza_weaver/config.json (mode 0600).

Writes are atomic and synchronized: an in-process re-entrant lock plus a
cross-process file lock serialize the read-merge-write cycle, and the new
document is written to a temporary file before replacing the old one. A
corrupt or non-object file is backed up as ``config.json.corrupt`` and treated
as empty. Callers that need to validate several fields together can use
:meth:`Config.transaction`.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from filelock import FileLock

DEFAULT_WRITER: dict[str, Any] = {
    "base_url": "https://api.openai.com/v1",
    "api_key": "",
    "model": "gpt-4o",
}

DEFAULT_CHECKER: dict[str, Any] = {
    "base_url": "https://api.openai.com/v1",
    "api_key": "",
    "model": "gpt-4o-mini",
}

DEFAULT_EDITOR: dict[str, Any] = {
    "base_url": "https://api.openai.com/v1",
    "api_key": "",
    "model": "gpt-4o",
}

#: Candidate context capacity fetched for semantic vocabulary reranking.
DEFAULT_CONTEXT_CAPACITY = 200
MIN_CONTEXT_CAPACITY = 20
MAX_CONTEXT_CAPACITY = 5000

LLMEndpoint = dict[str, str]

#: Suffix appended to the config filename when an unreadable document is kept.
CORRUPT_SUFFIX = ".corrupt"

#: Maximum number of seconds to wait for the cross-process config lock.
_LOCK_TIMEOUT = 5.0

#: Serializes loads/saves/transactions in this process. FileLock handles
#: other processes; this re-entrant lock keeps threads from interleaving.
_IO_LOCK = threading.RLock()

logger = logging.getLogger(__name__)


def _default_config_path() -> Path:
    """Return the default config file path.

    Returns:
        ~/.stanza_weaver/config.json.

    """
    return Path.home() / ".stanza_weaver" / "config.json"


class Config:
    """Read and write the JSON config file (lazy loading + 0600 permissions)."""

    def __init__(self, config_path: Path | None = None):
        """Initialize the config object.

        Args:
            config_path: Config file path (defaults to the default path).

        """
        self._path = config_path or _default_config_path()
        self._data: dict[str, Any] = {}
        #: Snapshot of what was last read from/written to disk. Used to merge
        #: this instance's changes with changes made by another instance.
        self._snapshot: dict[str, Any] | None = None
        self._loaded = False

    @property
    def _lock_path(self) -> Path:
        """Return the sidecar path used for cross-process locking."""
        return self._path.with_name(self._path.name + ".lock")

    def _read_disk(self) -> tuple[dict[str, Any] | None, bool]:
        """Read the config document.

        Returns:
            ``(data, corrupt)``. ``data`` is None when the file is missing or
            unreadable; ``corrupt`` is True when the file exists but is not a
            JSON object (including invalid JSON).

        """
        try:
            raw_text = self._path.read_text(encoding="utf-8")
        except OSError:
            return None, False
        except UnicodeDecodeError:
            return None, True
        try:
            raw: Any = json.loads(raw_text)
        except json.JSONDecodeError, ValueError:
            return None, True
        if not isinstance(raw, dict):
            return None, True
        return raw, False

    def _backup_corrupt(self) -> None:
        """Keep a copy of a corrupt/non-object config before it is replaced."""
        backup = self._path.with_name(self._path.name + CORRUPT_SUFFIX)
        try:
            shutil.copy2(self._path, backup)
        except OSError as exc:
            logger.warning("Could not back up corrupt config %s: %s", self._path, exc)
            return
        logger.warning(
            "Config file %s is corrupt or not a JSON object; backed up to %s",
            self._path,
            backup,
        )

    def _ensure_loaded(self) -> None:
        """Lazy-load the config file (treat a corrupt file as an empty config)."""
        if self._loaded:
            return
        with _IO_LOCK:
            if self._loaded:
                return
            data, corrupt = self._read_disk()
            if corrupt:
                self._backup_corrupt()
            self._data = data if data is not None else {}
            self._snapshot = copy.deepcopy(self._data)
            self._loaded = True

    def _write_atomic(self, data: dict[str, Any]) -> None:
        """Write ``data`` to a temp file and atomically replace the config.

        On any failure the original config file is left untouched and the
        temporary file is removed. The final file is restricted to 0600 where
        the platform supports it.

        Args:
            data: Config dictionary to persist.

        Raises:
            OSError: The temp file could not be written or replaced.
            TypeError: ``data`` is not JSON-serializable.

        """
        parent = self._path.parent
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{self._path.name}.", suffix=".tmp", dir=str(parent)
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self._path)
        except BaseException:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        try:
            os.chmod(self._path, 0o600)
        except OSError as exc:
            logger.warning("Could not restrict permissions on %s: %s", self._path, exc)

    def _merge_with_disk(self, disk: dict[str, Any] | None) -> dict[str, Any]:
        """Merge this instance's unsaved changes with the latest on-disk data.

        Args:
            disk: Latest valid on-disk document, or None when unavailable.

        Returns:
            The merged document to write.

        """
        snapshot = self._snapshot
        if snapshot is None or disk is None:
            return copy.deepcopy(self._data)
        merged = copy.deepcopy(disk)
        for key, value in self._data.items():
            if key not in snapshot or snapshot[key] != value or key not in merged:
                merged[key] = copy.deepcopy(value)
        for key in snapshot:
            if key not in self._data:
                merged.pop(key, None)
        return merged

    def save(self) -> None:
        """Write the config file back (atomic replace, mode 0600).

        Existing on-disk values changed by another instance since this one
        loaded are preserved unless this instance changed the same key.

        Raises:
            OSError: The config directory/file could not be written or locked.
            TypeError: The config contains a non-JSON-serializable value.

        """
        self._ensure_loaded()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with _IO_LOCK, FileLock(str(self._lock_path), timeout=_LOCK_TIMEOUT):
            disk, corrupt = self._read_disk()
            if corrupt:
                self._backup_corrupt()
                disk = None
            merged = self._merge_with_disk(disk)
            self._write_atomic(merged)
            self._data = merged
            self._snapshot = copy.deepcopy(merged)

    @contextmanager
    def transaction(self) -> Iterator[Config]:
        """Group several config mutations and a save into one atomic attempt.

        The in-memory data is restored if the body raises; the on-disk file is
        only changed if the body calls :meth:`save`. The context holds the
        in-process lock for its entire duration so concurrent saves cannot
        interleave with the staged changes.

        Yields:
            This Config instance.

        """
        with _IO_LOCK:
            self._ensure_loaded()
            data_before = copy.deepcopy(self._data)
            snapshot_before = copy.deepcopy(self._snapshot)
            try:
                yield self
            except BaseException:
                self._data = data_before
                self._snapshot = snapshot_before
                raise

    @property
    def writer(self) -> LLMEndpoint:
        """Return the writer AI endpoint config (falls back to defaults).

        Returns:
            {"base_url", "api_key", "model"}.

        """
        self._ensure_loaded()
        w = self._data.get("writer", {})
        if not isinstance(w, dict):
            w = {}
        return {
            "base_url": str(w.get("base_url", DEFAULT_WRITER["base_url"])),
            "api_key": str(w.get("api_key", DEFAULT_WRITER["api_key"])),
            "model": str(w.get("model", DEFAULT_WRITER["model"])),
        }

    @writer.setter
    def writer(self, value: dict[str, Any]) -> None:
        """Set the writer AI endpoint config.

        Args:
            value: Config dictionary.

        """
        self._ensure_loaded()
        self._data["writer"] = value

    @property
    def checker(self) -> LLMEndpoint:
        """Return the checker AI endpoint config (falls back to defaults).

        Returns:
            {"base_url", "api_key", "model"}.

        """
        self._ensure_loaded()
        c = self._data.get("checker", {})
        if not isinstance(c, dict):
            c = {}
        return {
            "base_url": str(c.get("base_url", DEFAULT_CHECKER["base_url"])),
            "api_key": str(c.get("api_key", DEFAULT_CHECKER["api_key"])),
            "model": str(c.get("model", DEFAULT_CHECKER["model"])),
        }

    @checker.setter
    def checker(self, value: dict[str, Any]) -> None:
        """Set the checker AI endpoint config.

        Args:
            value: Config dictionary.

        """
        self._ensure_loaded()
        self._data["checker"] = value

    @property
    def editor(self) -> LLMEndpoint:
        """Return the template editor AI endpoint config (falls back to defaults).

        Returns:
            {"base_url", "api_key", "model"}.

        """
        self._ensure_loaded()
        e = self._data.get("editor", {})
        if not isinstance(e, dict):
            e = {}
        return {
            "base_url": str(e.get("base_url", DEFAULT_EDITOR["base_url"])),
            "api_key": str(e.get("api_key", DEFAULT_EDITOR["api_key"])),
            "model": str(e.get("model", DEFAULT_EDITOR["model"])),
        }

    @editor.setter
    def editor(self, value: dict[str, Any]) -> None:
        """Set the template editor AI endpoint config.

        Args:
            value: Config dictionary.

        """
        self._ensure_loaded()
        self._data["editor"] = value

    @property
    def language(self) -> str:
        """Return the UI language ("zh" or "en", defaults to "en").

        Returns:
            Language code.

        """
        self._ensure_loaded()
        lang: str = str(self._data.get("language", "en"))
        if lang not in ("zh", "en"):
            lang = "en"
        return lang

    @language.setter
    def language(self, value: str) -> None:
        """Set the UI language.

        Args:
            value: Language code ("zh" or "en").

        """
        self._ensure_loaded()
        self._data["language"] = value

    @property
    def github_token(self) -> str:
        """Return the optional GitHub token used for update checks.

        Returns:
            Token string (empty when unset).
        """
        self._ensure_loaded()
        value = self._data.get("github_token", "")
        return value.strip() if isinstance(value, str) else ""

    @github_token.setter
    def github_token(self, value: str) -> None:
        """Set the optional GitHub token.

        Args:
            value: Token string.
        """
        self._ensure_loaded()
        self._data["github_token"] = value.strip()

    @property
    def update_channel(self) -> str:
        """Return the update channel ("stable" or "prerelease").

        Returns:
            Channel name; unknown values fall back to "stable".
        """
        self._ensure_loaded()
        value = self._data.get("update_channel", "stable")
        return value if value in ("stable", "prerelease") else "stable"

    @update_channel.setter
    def update_channel(self, value: str) -> None:
        """Set the update channel.

        Args:
            value: "stable" or "prerelease".
        """
        self._ensure_loaded()
        self._data["update_channel"] = (
            value if value in ("stable", "prerelease") else "stable"
        )

    @property
    def context_capacity(self) -> int:
        """Return semantic-search candidate context capacity.

        Returns:
            Integer in [20, 5000]; invalid stored values fall back to 200.
        """
        self._ensure_loaded()
        value = self._data.get("context_capacity", DEFAULT_CONTEXT_CAPACITY)
        if isinstance(value, bool) or not isinstance(value, int):
            return DEFAULT_CONTEXT_CAPACITY
        return max(MIN_CONTEXT_CAPACITY, min(MAX_CONTEXT_CAPACITY, value))

    @context_capacity.setter
    def context_capacity(self, value: Any) -> None:
        """Set semantic-search candidate context capacity.

        Args:
            value: Integer-like capacity; clamped to [20, 5000].
        """
        self._ensure_loaded()
        try:
            capacity = int(value)
        except TypeError, ValueError:
            capacity = DEFAULT_CONTEXT_CAPACITY
        self._data["context_capacity"] = max(
            MIN_CONTEXT_CAPACITY, min(MAX_CONTEXT_CAPACITY, capacity)
        )

    @property
    def data(self) -> dict[str, Any]:
        """Return the raw config data.

        Returns:
            Config dictionary (lazily loaded).

        """
        self._ensure_loaded()
        return self._data

    def update(self, d: dict[str, Any]) -> None:
        """Merge updates into the config.

        Args:
            d: Config dictionary to merge.

        """
        self._ensure_loaded()
        self._data.update(d)


_config: Config | None = None


def get_config() -> Config:
    """Return the global config singleton.

    Returns:
        A Config instance.

    """
    global _config
    if _config is None:
        _config = Config()
    return _config


def reset_config() -> None:
    """Reset the config singleton (for tests)."""
    global _config
    _config = None
