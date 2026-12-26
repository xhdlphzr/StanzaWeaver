# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Check and apply updates for bundled lexicon snapshots."""

from __future__ import annotations

import gzip
import http.client
import io
import threading
import time
import urllib.request
import zipfile
from typing import Any

from ..logging_setup import get_logger
from . import importer

logger = get_logger(__name__)

#: Automatic checks are throttled to avoid contacting every upstream on each open.
CHECK_INTERVAL_SECONDS = 6 * 60 * 60
REMOTE_TIMEOUT_SECONDS = 10

_STATE_LOCK = threading.RLock()
#: Serializes upstream checks without blocking status readers on ``_STATE_LOCK``.
_CHECK_LOCK = threading.RLock()
_LEXICON_STATE: dict[str, Any] = {
    "updating": False,
    "checking": False,
    "checked_at": 0.0,
    "available": {},
    "last_error": "",
}


def _status_unlocked() -> dict[str, Any]:
    """Build the public status payload; caller must hold ``_STATE_LOCK``."""
    available = _LEXICON_STATE["available"]
    languages = [
        {
            "code": code,
            "name": str(info.get("name", "")),
            "version": str(info.get("version", "")),
        }
        for code, info in sorted(available.items())
    ]
    return {
        "updating": bool(_LEXICON_STATE["updating"]),
        "checking": bool(_LEXICON_STATE["checking"]),
        "checked": bool(_LEXICON_STATE["checked_at"]),
        "update_available": bool(languages),
        "languages": languages,
        "last_error": str(_LEXICON_STATE["last_error"]),
    }


def lexicon_update_status() -> dict[str, Any]:
    """Return a copy of the current lexicon update state."""
    with _STATE_LOCK:
        return _status_unlocked()


def _remote_key(url: str) -> str | None:
    """Fetch an upstream HEAD fingerprint; None when unavailable."""
    try:
        request = urllib.request.Request(
            url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"}
        )
        with urllib.request.urlopen(
            request, timeout=REMOTE_TIMEOUT_SECONDS
        ) as response:
            headers = response.headers
    except OSError, http.client.HTTPException, ValueError:
        return None
    parts = [
        headers.get("ETag", ""),
        headers.get("Last-Modified", ""),
        headers.get("Content-Length", ""),
    ]
    value = "|".join(part.strip() for part in parts if part.strip())
    return value or None


def check_lexicon_updates(force: bool = False) -> dict[str, Any]:
    """Compare upstream headers with the active snapshot and cache the result."""
    with _CHECK_LOCK:
        with _STATE_LOCK:
            now = time.time()
            if (
                not force
                and _LEXICON_STATE["checked_at"]
                and now - float(_LEXICON_STATE["checked_at"]) < CHECK_INTERVAL_SECONDS
            ):
                return _status_unlocked()
        manifest = importer._read_manifest()
        for lang, entry in manifest.items():
            if not isinstance(entry, dict):
                with _STATE_LOCK:
                    _LEXICON_STATE["available"].pop(lang, None)
                continue
            update_url = entry.get("update_url")
            if not isinstance(update_url, str) or not update_url:
                with _STATE_LOCK:
                    _LEXICON_STATE["available"].pop(lang, None)
                continue
            remote = _remote_key(update_url)
            if remote is None:
                continue
            current = importer.snapshot_update_key(lang) or entry.get("remote_key")
            if current and remote != current:
                info = {
                    "code": lang,
                    "name": str(entry.get("name", "")),
                    "version": str(entry.get("version", "")),
                    "remote_key": remote,
                }
                # Publish each hit immediately so the UI can show its red prompt
                # without waiting for the remaining upstreams to respond.
                with _STATE_LOCK:
                    _LEXICON_STATE["available"][lang] = info
            else:
                with _STATE_LOCK:
                    _LEXICON_STATE["available"].pop(lang, None)
        with _STATE_LOCK:
            _LEXICON_STATE["checked_at"] = time.time()
            _LEXICON_STATE["last_error"] = ""
            return _status_unlocked()


def _prepare_snapshot(entry: dict[str, Any], raw: bytes) -> bytes | None:
    """Convert downloaded upstream bytes into the stored snapshot format."""
    remote_compression = entry.get("remote_compression")
    compression = entry.get("compression")
    if remote_compression == compression:
        return raw
    if remote_compression == "none" and compression == "gzip":
        return gzip.compress(raw, mtime=0)
    if remote_compression == "zip-cmudict" and compression == "gzip":
        try:
            with (
                zipfile.ZipFile(io.BytesIO(raw)) as archive,
                archive.open("cmudict/cmudict") as member,
            ):
                chunks: list[bytes] = []
                total = 0
                while True:
                    remaining = importer.MAX_DECOMPRESSED_BYTES - total
                    chunk = member.read(min(64 * 1024, remaining + 1))
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > importer.MAX_DECOMPRESSED_BYTES:
                        return None
                    chunks.append(chunk)
                logical = b"".join(chunks)
        except zipfile.BadZipFile, KeyError, OSError, RuntimeError:
            return None
        return gzip.compress(logical, mtime=0)
    return None


def _restore_override(
    lang: str,
    entry: dict[str, Any],
    old_data: bytes | None,
    old_sidecar: str | None,
) -> None:
    """Restore the previous cache files after a failed update import."""
    data_path, sidecar_path = importer._override_paths(lang, entry)
    try:
        if old_data is not None and old_sidecar is not None:
            data_path.write_bytes(old_data)
            sidecar_path.write_text(old_sidecar, encoding="utf-8")
        else:
            importer.remove_snapshot_override(lang)
    except OSError as exc:
        logger.warning("[%s] Unable to restore snapshot after failure: %s", lang, exc)


def _apply_one(lang: str, info: dict[str, Any], entry: dict[str, Any]) -> bool:
    """Download, validate, store, and import one updated lexicon snapshot."""
    update_url = entry.get("update_url")
    if not isinstance(update_url, str) or not update_url:
        return False
    raw = importer._download_bytes(update_url, timeout=120)
    if raw is None:
        return False
    prepared = _prepare_snapshot(entry, raw)
    if prepared is None:
        return False
    data_path, sidecar_path = importer._override_paths(lang, entry)
    try:
        old_data = data_path.read_bytes() if data_path.is_file() else None
        old_sidecar = (
            sidecar_path.read_text(encoding="utf-8") if sidecar_path.is_file() else None
        )
    except OSError:
        old_data = None
        old_sidecar = None
    remote_key = str(info.get("remote_key", ""))
    if not importer.save_snapshot_override(lang, prepared, remote_key):
        _restore_override(lang, entry, old_data, old_sidecar)
        return False
    try:
        ok = importer.reload_language(lang)
    except Exception as exc:  # noqa: BLE001 - update failure must keep old cache
        logger.warning("[%s] Lexicon update import failed: %s", lang, exc)
        ok = False
    if not ok:
        _restore_override(lang, entry, old_data, old_sidecar)
    return ok


def _process_updates() -> None:
    """Apply every queued lexicon update; ``updating`` is already true."""
    try:
        manifest = importer._read_manifest()
        with _STATE_LOCK:
            available = dict(_LEXICON_STATE["available"])
        failures: list[str] = []
        for lang, info in available.items():
            entry = manifest.get(lang)
            try:
                ok = isinstance(entry, dict) and _apply_one(lang, info, entry)
            except Exception as exc:  # noqa: BLE001 - isolate each dataset update
                logger.warning("[%s] Lexicon update failed: %s", lang, exc)
                ok = False
            if ok:
                with _STATE_LOCK:
                    _LEXICON_STATE["available"].pop(lang, None)
            else:
                failures.append(lang)
        with _STATE_LOCK:
            _LEXICON_STATE["last_error"] = (
                f"Lexicon update failed: {', '.join(failures)}" if failures else ""
            )
            _LEXICON_STATE["checked_at"] = time.time()
    finally:
        with _STATE_LOCK:
            _LEXICON_STATE["updating"] = False


def update_available_lexicons() -> dict[str, Any]:
    """Synchronously apply all available lexicon updates and return status."""
    with _STATE_LOCK:
        if _LEXICON_STATE["updating"] or not _LEXICON_STATE["available"]:
            return _status_unlocked()
        _LEXICON_STATE["updating"] = True
    _process_updates()
    return lexicon_update_status()


def start_lexicon_update() -> dict[str, Any]:
    """Start a background update thread when an update is available."""
    with _STATE_LOCK:
        if _LEXICON_STATE["updating"] or not _LEXICON_STATE["available"]:
            return _status_unlocked()
        _LEXICON_STATE["updating"] = True
    try:
        threading.Thread(target=_process_updates, daemon=True).start()
    except Exception as exc:  # noqa: BLE001 - report thread-start failure safely
        with _STATE_LOCK:
            _LEXICON_STATE["updating"] = False
            _LEXICON_STATE["last_error"] = f"Unable to start lexicon update: {exc}"
    return lexicon_update_status()


def _background_check() -> None:
    """Run one remote check in the background and clear the checking flag."""
    try:
        check_lexicon_updates(force=True)
    except Exception as exc:  # noqa: BLE001 - background check must not escape
        logger.warning("Lexicon update check failed: %s", exc)
        with _STATE_LOCK:
            _LEXICON_STATE["last_error"] = f"Lexicon update check failed: {exc}"
    finally:
        with _STATE_LOCK:
            _LEXICON_STATE["checking"] = False
            _LEXICON_STATE["checked_at"] = time.time()


def start_lexicon_check(force: bool = False) -> dict[str, Any]:
    """Start a throttled background check and return the current status."""
    with _STATE_LOCK:
        now = time.time()
        if (
            _LEXICON_STATE["checking"]
            or _LEXICON_STATE["updating"]
            or (
                not force
                and _LEXICON_STATE["checked_at"]
                and now - float(_LEXICON_STATE["checked_at"]) < CHECK_INTERVAL_SECONDS
            )
        ):
            return _status_unlocked()
        _LEXICON_STATE["checking"] = True
        _LEXICON_STATE["last_error"] = ""
    try:
        threading.Thread(target=_background_check, daemon=True).start()
    except Exception as exc:  # noqa: BLE001 - report thread-start failure safely
        with _STATE_LOCK:
            _LEXICON_STATE["checking"] = False
            _LEXICON_STATE["last_error"] = f"Unable to start lexicon check: {exc}"
    return lexicon_update_status()
