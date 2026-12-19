# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Check GitHub Releases for newer StanzaWeaver versions and their update assets.

The checker only describes releases and selects trusted update/checksum assets;
download, verification and installation live in :mod:`src.self_updater`.
"""

from __future__ import annotations

import json
import platform
import re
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

#: Native installer filename patterns for each platform.
INSTALLER_PATTERNS: dict[str, str] = {
    "Windows": "StanzaWeaver-Windows-{version}.msi",
    "macOS": "StanzaWeaver-macOS-{version}.dmg",
}

#: Linux release is a split zip; the main archive is the final part.
LINUX_ZIP_PATTERN = "StanzaWeaver-Linux-{version}.zip"

#: Per-platform checksum manifest assets published by CD.
CHECKSUM_PATTERNS: dict[str, str] = {
    "Windows": "SHA256SUMS-Windows",
    "macOS": "SHA256SUMS-macOS",
    "Linux": "SHA256SUMS-Linux",
}

FetchJson = Callable[[], dict[str, Any]]

#: ``(checked_at, token, channel, current_version, result)``.
_CACHE: tuple[float, str, str, str, dict[str, Any]] | None = None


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


def normalize_channel(channel: str) -> str:
    """Normalize an update-channel name.

    Args:
        channel: Channel value.

    Returns:
        ``stable`` or ``prerelease``.
    """
    return channel if channel in ("stable", "prerelease") else "stable"


def is_release_allowed(payload: dict[str, Any], channel: str = "stable") -> bool:
    """Return whether a release is visible for an update channel.

    Args:
        payload: GitHub release JSON.
        channel: ``stable`` or ``prerelease``.

    Returns:
        True when the release is non-draft, has a valid tag, and matches the
        channel's prerelease policy.
    """
    if payload.get("draft"):
        return False
    parsed = parse_version(payload.get("tag_name"))
    if parsed is None:
        return False
    if normalize_channel(channel) == "stable":
        return not parsed.is_prerelease and not bool(payload.get("prerelease"))
    return True


def _fetch_latest_release(token: str = "", channel: str = "stable") -> dict[str, Any]:
    """Fetch the newest stable release from GitHub.

    Args:
        token: Optional GitHub API token used to raise rate limits.
        channel: Update channel (``stable`` or ``prerelease``).

    Returns:
        Parsed release dictionary for the requested channel.

    Raises:
        UpdateError: When the request or response cannot be read, or no
            matching release exists.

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
    channel = normalize_channel(channel)
    allowed = [
        item
        for item in payload
        if isinstance(item, dict) and is_release_allowed(item, channel)
    ]
    if not allowed:
        raise UpdateError(f"No release available for the {channel} channel")
    return max(allowed, key=lambda item: parse_version(item["tag_name"]))  # type: ignore[arg-type, return-value]


def find_installer_asset(
    assets: Any, platform_name: str, version: str
) -> dict[str, Any] | None:
    """Find the native installer asset for a platform.

    Linux uses a split zip, which is not useful as a single update download;
    the UI falls back to the release page for Linux.

    Args:
        assets: Release ``assets`` list from the GitHub API.
        platform_name: Platform name such as ``Windows`` or ``macOS``.
        version: Release version used in the asset name.

    Returns:
        Matching asset dictionary, or None when it is absent.
    """
    pattern = INSTALLER_PATTERNS.get(platform_name)
    if pattern is None or not isinstance(assets, list):
        return None
    expected = pattern.format(version=version)
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") == expected:
            return asset
    return None


def _asset_entry(asset: Any) -> dict[str, Any] | None:
    """Return a normalized download entry for a valid release asset.

    Args:
        asset: One GitHub release asset dictionary.

    Returns:
        ``{"name", "url", "size"}`` or None when required fields are invalid.
    """
    if not isinstance(asset, dict):
        return None
    name = asset.get("name")
    url = asset.get("browser_download_url")
    if not isinstance(name, str) or not name or not isinstance(url, str) or not url:
        return None
    raw_size = asset.get("size")
    size = raw_size if isinstance(raw_size, int) and raw_size >= 0 else 0
    return {"name": name, "url": url, "size": size}


def _selected_downloads(
    assets: Any, platform_name: str, asset_version: str
) -> list[dict[str, Any]]:
    """Select the installable assets for the current platform.

    Args:
        assets: Release ``assets`` list.
        platform_name: Release platform name.
        asset_version: Raw version used in CI asset names.

    Returns:
        Ordered download descriptors; empty when no usable asset exists.
    """
    if not isinstance(assets, list):
        return []
    if platform_name in INSTALLER_PATTERNS:
        installer = find_installer_asset(assets, platform_name, asset_version)
        entry = _asset_entry(installer)
        return [entry] if entry is not None else []
    if platform_name != "Linux":
        return []
    base_name = LINUX_ZIP_PATTERN.format(version=asset_version)
    part_prefix = base_name[: -len(".zip")]
    part_re = re.compile(rf"^{re.escape(part_prefix)}\.z\d+$")
    parts: list[dict[str, Any]] = []
    base: dict[str, Any] | None = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        if not isinstance(name, str):
            continue
        if name == base_name:
            base = _asset_entry(asset)
        elif part_re.fullmatch(name):
            entry = _asset_entry(asset)
            if entry is not None:
                parts.append(entry)
    if base is None:
        return []
    parts.sort(key=lambda item: str(item["name"]))
    return [*parts, base]


def _checksum_url(assets: Any, platform_name: str) -> str | None:
    """Find the checksum manifest URL for the platform.

    Args:
        assets: Release ``assets`` list.
        platform_name: Release platform name.

    Returns:
        Checksum asset download URL, or None when unavailable.
    """
    expected = CHECKSUM_PATTERNS.get(platform_name)
    if expected is None or not isinstance(assets, list):
        return None
    for asset in assets:
        entry = _asset_entry(asset)
        if entry is not None and entry["name"] == expected:
            return str(entry["url"])
    return None


def _asset_version(payload: dict[str, Any]) -> str:
    """Return the raw release version used in CI-built asset filenames.

    Build scripts name assets with the raw ``pyproject.toml`` version string,
    whereas :class:`packaging.version.Version` normalizes non-canonical
    spellings (for example ``6.5.0-1`` becomes ``6.5.0.post1``). Asset lookup
    therefore uses the raw tag (without a leading ``v``), not ``str(latest)``.

    Args:
        payload: GitHub release JSON.

    Returns:
        The tag with surrounding whitespace and one leading ``v`` removed.
    """
    raw = payload.get("tag_name")
    if not isinstance(raw, str):
        return ""
    value = raw.strip()
    return value.removeprefix("v")


def _build_result(
    payload: dict[str, Any],
    current_version: str,
    *,
    channel: str = "stable",
) -> dict[str, Any]:
    """Build the public update-check result from a release payload.

    Args:
        payload: GitHub release JSON.
        current_version: Currently running application version.
        channel: Update channel used for filtering.

    Returns:
        JSON-serializable update result.

    Raises:
        UpdateError: When the release tag cannot be parsed.

    """
    channel = normalize_channel(channel)
    if not is_release_allowed(payload, channel):
        raise UpdateError(f"Latest release is not allowed for the {channel} channel")
    latest = parse_version(payload.get("tag_name"))
    assert latest is not None  # guaranteed by is_release_allowed
    current = parse_version(current_version)
    current_valid = current is not None and current != Version("0.0.0")
    platform_name = detect_platform()
    asset_version = _asset_version(payload)
    assets = payload.get("assets")
    installer = find_installer_asset(assets, platform_name, asset_version)
    installer_url = None
    if installer is not None:
        raw_url = installer.get("browser_download_url")
        if isinstance(raw_url, str):
            installer_url = raw_url
    downloads = _selected_downloads(assets, platform_name, asset_version)
    checksum_url = _checksum_url(assets, platform_name)
    release_url = payload.get("html_url")
    notes = payload.get("body")
    return {
        "status": "ok",
        "current_version": current_version,
        "latest_version": str(latest),
        "tag_name": str(payload.get("tag_name", "")),
        "current_version_valid": current_valid,
        "available": current_valid and current is not None and latest > current,
        "platform": platform_name,
        "installer_name": (
            INSTALLER_PATTERNS[platform_name].format(version=asset_version)
            if platform_name in INSTALLER_PATTERNS
            else None
        ),
        "installer_url": installer_url,
        "downloads": downloads,
        "checksum_url": checksum_url,
        "can_update": bool(downloads) and checksum_url is not None,
        "release_url": release_url if isinstance(release_url, str) else "",
        "notes": notes if isinstance(notes, str) else "",
        "channel": channel,
    }


def check_for_update(
    current_version: str,
    *,
    fetch: FetchJson | None = None,
    now: float | None = None,
    token: str = "",
    channel: str = "stable",
    force: bool = False,
) -> dict[str, Any]:
    """Check GitHub Releases for a newer version.

    Args:
        current_version: Currently running application version.
        fetch: Optional fake release fetch used by tests.
        now: Optional monotonic-style timestamp used by tests.
        token: Optional GitHub API token used to raise rate limits.
        channel: Update channel (``stable`` or ``prerelease``).
        force: Bypass a warm cache entry (used by an explicit manual refresh).

    Returns:
        Update result dictionary with ``status``, ``available`` and links.

    Raises:
        UpdateError: When the release cannot be fetched or parsed.

    """
    global _CACHE
    moment = time.time() if now is None else now
    normalized_token = token.strip()
    normalized_channel = normalize_channel(channel)
    if (
        not force
        and _CACHE is not None
        and _CACHE[1] == normalized_token
        and _CACHE[2] == normalized_channel
        and _CACHE[3] == current_version
        and 0 <= moment - _CACHE[0] < CACHE_TTL
    ):
        return dict(_CACHE[4])
    payload = (
        fetch()
        if fetch is not None
        else _fetch_latest_release(normalized_token, normalized_channel)
    )
    result = _build_result(payload, current_version, channel=normalized_channel)
    _CACHE = (
        moment,
        normalized_token,
        normalized_channel,
        current_version,
        dict(result),
    )
    return result
