# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Check GitHub Releases for a newer StanzaWeaver version.

The application only checks and links to the matching single-file downloader;
it never downloads or installs release assets itself.
"""

from __future__ import annotations

import json
import platform
import time
from collections.abc import Callable
from typing import Any
from urllib.request import Request, urlopen

from packaging.version import InvalidVersion, Version

#: Repository that publishes release assets.
REPO = "xhdlphzr/StanzaWeaver"

#: GitHub API endpoint for the release list.
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=100"

#: Default network timeout for update checks.
REQUEST_TIMEOUT = 8.0

#: Cache lifetime for a successful update check.
CACHE_TTL = 3600.0

#: Maps ``platform.system()`` values to the CI asset platform names.
PLATFORM_NAMES: dict[str, str] = {
    "Windows": "Windows",
    "Darwin": "macOS",
    "Linux": "Linux",
}

#: Single-file downloader names uploaded by the release workflow.
DOWNLOADER_NAMES: dict[str, str] = {
    "Windows": "StanzaWeaver-Downloader-Windows.exe",
    "macOS": "StanzaWeaver-Downloader-macOS",
    "Linux": "StanzaWeaver-Downloader-Linux",
}

FetchJson = Callable[[], dict[str, Any]]

_CACHE: tuple[float, str, dict[str, Any]] | None = None


class UpdateError(RuntimeError):
    """Raised when a release check cannot produce a usable result."""


def clear_update_cache() -> None:
    """Clear the in-process update-check cache (used by tests)."""
    global _CACHE
    _CACHE = None


def detect_platform() -> str:
    """Return the release platform name for the current OS.

    Returns:
        ``Windows``, ``macOS``, ``Linux``, or the raw platform system name.

    """
    system = platform.system()
    return PLATFORM_NAMES.get(system, system)


def parse_version(raw: Any) -> Version | None:
    """Parse a release tag or application version.

    Args:
        raw: Version-like value, optionally prefixed by ``v``.

    Returns:
        Parsed Version, or None when the value is invalid.

    """
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    value = value.removeprefix("v")
    if not value:
        return None
    try:
        return Version(value)
    except InvalidVersion:
        return None


def is_stable_release(payload: dict[str, Any]) -> bool:
    """Return whether a release payload represents a stable release.

    Args:
        payload: GitHub release JSON.

    Returns:
        True for non-draft, non-prerelease releases with stable version tags.
    """
    if payload.get("draft") or payload.get("prerelease"):
        return False
    parsed = parse_version(payload.get("tag_name"))
    return parsed is not None and not parsed.is_prerelease


def _fetch_latest_release(token: str = "") -> dict[str, Any]:
    """Fetch the newest stable release from GitHub.

    Args:
        token: Optional GitHub API token used to raise rate limits.

    Returns:
        Parsed stable release dictionary.

    Raises:
        UpdateError: When the request or response cannot be read, or no stable
            release exists.

    """
    token = token.strip()
    if "\n" in token or "\r" in token:
        raise UpdateError("Invalid GitHub token")
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "StanzaWeaver-UpdateCheck",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(RELEASES_URL, headers=headers)
    try:
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as e:
        raise UpdateError(f"Unable to reach GitHub Releases: {e}") from e
    if not isinstance(payload, list):
        raise UpdateError("GitHub Releases returned an unexpected response")
    stable = [
        item for item in payload if isinstance(item, dict) and is_stable_release(item)
    ]
    if not stable:
        raise UpdateError("No stable release available")
    return max(stable, key=lambda item: parse_version(item["tag_name"]))  # type: ignore[arg-type, return-value]


def find_downloader_asset(assets: Any, platform_name: str) -> dict[str, Any] | None:
    """Find the single-file downloader asset for a platform.

    Args:
        assets: Release ``assets`` list from the GitHub API.
        platform_name: Platform name such as ``Windows`` or ``macOS``.

    Returns:
        Matching asset dictionary, or None when it is absent.

    """
    expected = DOWNLOADER_NAMES.get(platform_name)
    if expected is None or not isinstance(assets, list):
        return None
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") == expected:
            return asset
    return None


def _build_result(payload: dict[str, Any], current_version: str) -> dict[str, Any]:
    """Build the public update-check result from a release payload.

    Args:
        payload: GitHub release JSON.
        current_version: Currently running application version.

    Returns:
        JSON-serializable update result.

    Raises:
        UpdateError: When the release tag cannot be parsed.

    """
    if not is_stable_release(payload):
        raise UpdateError("Latest release is not a stable release")
    latest = parse_version(payload.get("tag_name"))
    assert latest is not None  # guaranteed by is_stable_release
    current = parse_version(current_version)
    platform_name = detect_platform()
    downloader = find_downloader_asset(payload.get("assets"), platform_name)
    downloader_url = None
    if downloader is not None:
        raw_url = downloader.get("browser_download_url")
        if isinstance(raw_url, str):
            downloader_url = raw_url
    release_url = payload.get("html_url")
    notes = payload.get("body")
    return {
        "status": "ok",
        "current_version": current_version,
        "latest_version": str(latest),
        "available": current is None or latest > current,
        "platform": platform_name,
        "downloader_name": DOWNLOADER_NAMES.get(platform_name),
        "downloader_url": downloader_url,
        "release_url": release_url if isinstance(release_url, str) else "",
        "notes": notes if isinstance(notes, str) else "",
    }


def check_for_update(
    current_version: str,
    *,
    fetch: FetchJson | None = None,
    now: float | None = None,
    token: str = "",
) -> dict[str, Any]:
    """Check GitHub Releases for a newer version.

    Args:
        current_version: Currently running application version.
        fetch: Optional fake release fetch used by tests.
        now: Optional monotonic-style timestamp used by tests.
        token: Optional GitHub API token used to raise rate limits.

    Returns:
        Update result dictionary with ``status``, ``available`` and links.

    Raises:
        UpdateError: When the release cannot be fetched or parsed.

    """
    global _CACHE
    moment = time.time() if now is None else now
    normalized_token = token.strip()
    if (
        _CACHE is not None
        and _CACHE[1] == normalized_token
        and moment - _CACHE[0] < CACHE_TTL
    ):
        return dict(_CACHE[2])
    payload = fetch() if fetch is not None else _fetch_latest_release(normalized_token)
    result = _build_result(payload, current_version)
    _CACHE = (moment, normalized_token, dict(result))
    return result
