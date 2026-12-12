# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Core logic for the standalone StanzaWeaver downloader.

The downloader is a small GUI wrapper around these deterministic helpers:
select all release volumes for one platform, download them with resume,
verify their SHA-256 digests, and extract the application safely.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import tempfile
import zlib
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, BinaryIO
from urllib.request import Request, urlopen

#: Repository that publishes release assets.
REPO = "xhdlphzr/StanzaWeaver"

#: Release API prefix.
RELEASE_API = f"https://api.github.com/repos/{REPO}/releases/tags/v"

#: Accepted split-volume/platform asset names produced by the release workflow.
ASSET_PATTERN = re.compile(
    r"^StanzaWeaver-(?P<platform>[A-Za-z]+)\.(?P<part>z\d+|zip)$"
)

_LOCAL_HEADER = b"PK\x03\x04"
_CENTRAL_HEADER = b"PK\x01\x02"
_SPANNING_MARKER = b"PK\x07\x08"
_DATA_DESCRIPTOR = b"PK\x07\x08"

ProgressCallback = Callable[[int, int | None], None]
Opener = Callable[[Request], Any]
JsonFetcher = Callable[[str], dict[str, Any]]
CancelCallback = Callable[[], bool]


class DownloaderError(RuntimeError):
    """Raised when a release cannot be downloaded or extracted safely."""


class DownloaderCancelled(DownloaderError):
    """Raised when the user cancels an in-progress download."""


def _check_cancel(cancel: CancelCallback | None) -> None:
    """Raise DownloaderCancelled when the callback reports cancellation.

    Args:
        cancel: Optional cancellation predicate.

    Raises:
        DownloaderCancelled: When cancellation was requested.

    """
    if cancel is not None and cancel():
        raise DownloaderCancelled("Download cancelled")


def partial_download_bytes(assets: list[dict[str, Any]], directory: Path) -> int:
    """Return the number of bytes already downloaded into ``.part`` files.

    Args:
        assets: Ordered release assets.
        directory: Cache directory holding partial files.

    Returns:
        Total partial size in bytes.

    """
    total = 0
    for asset in assets:
        name = str(asset.get("name", "asset"))
        partial = directory / (name + ".part")
        if partial.exists():
            total += partial.stat().st_size
    return total


def platform_name(system: str | None = None) -> str:
    """Map an operating-system name to the CI release platform name.

    Args:
        system: Optional platform.system() value; detected when omitted.

    Returns:
        ``Windows``, ``macOS``, ``Linux``, or the original system name.

    """
    import platform as platform_module

    name = platform_module.system() if system is None else system
    return {"Windows": "Windows", "Darwin": "macOS", "Linux": "Linux"}.get(name, name)


def asset_platform(name: str) -> str | None:
    """Return the platform encoded in an application asset name.

    Args:
        name: Release asset file name.

    Returns:
        Platform name, or None when the name is not an application asset.

    """
    match = ASSET_PATTERN.match(name)
    return match.group("platform") if match else None


def collect_platform_assets(assets: Any, platform: str) -> list[dict[str, Any]]:
    """Collect every application volume for a platform.

    The split archive is ordered ``.z01`` ... ``.zNN`` then the final
    ``.zip``. The number of volumes is never hard-coded.

    Args:
        assets: GitHub release ``assets`` list.
        platform: CI platform name (Windows/macOS/Linux).

    Returns:
        Ordered list of asset dictionaries.

    Raises:
        DownloaderError: When the list is malformed or incomplete.

    """
    if not isinstance(assets, list):
        raise DownloaderError("Release assets are missing")
    selected: list[dict[str, Any]] = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        if not isinstance(name, str) or asset_platform(name) != platform:
            continue
        selected.append(asset)
    if not selected:
        raise DownloaderError(f"No application assets found for {platform}")

    def order(item: dict[str, Any]) -> tuple[int, int]:
        name = str(item.get("name", ""))
        suffix = name.rsplit(".", 1)[-1]
        if suffix == "zip":
            return (1, 0)
        return (0, int(suffix[1:]))

    selected.sort(key=order)
    if not str(selected[-1].get("name", "")).endswith(".zip"):
        raise DownloaderError("Release assets have no final .zip volume")
    split_numbers = [
        int(str(asset.get("name", "")).rsplit(".", 1)[-1][1:])
        for asset in selected
        if str(asset.get("name", "")).rsplit(".", 1)[-1] != "zip"
    ]
    if split_numbers and split_numbers != list(range(1, len(split_numbers) + 1)):
        raise DownloaderError("Release archive volumes are missing or duplicated")
    for asset in selected:
        if not isinstance(asset.get("browser_download_url"), str):
            raise DownloaderError("Release asset is missing a download URL")
    return selected


def _digest_value(asset: dict[str, Any]) -> str:
    """Return and validate an asset's GitHub SHA-256 digest.

    Args:
        asset: Release asset dictionary.

    Returns:
        Bare lowercase SHA-256 hex digest.

    Raises:
        DownloaderError: When the digest is absent or malformed.

    """
    raw = asset.get("digest")
    if not isinstance(raw, str) or not raw.startswith("sha256:"):
        raise DownloaderError("Release asset has no sha256 digest")
    value = raw.split(":", 1)[1].strip().lower()
    if len(value) != 64 or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise DownloaderError("Release asset digest is malformed")
    return value


def _sha256_file(path: Path) -> str:
    """Compute a file's SHA-256 digest.

    Args:
        path: File path.

    Returns:
        Hex digest.

    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _default_opener(request: Request) -> Any:
    """Open an HTTP request using urllib.

    Args:
        request: HTTP request.

    Returns:
        Response context manager.

    """
    return urlopen(request, timeout=60)


def _download_one(
    asset: dict[str, Any],
    destination: Path,
    progress: ProgressCallback | None,
    opener: Opener | None,
    *,
    cancel: CancelCallback | None = None,
    token: str = "",
) -> Path:
    """Download and verify one release volume, resuming a partial file.

    Args:
        asset: Release asset dictionary.
        destination: Final file path.
        progress: Optional cumulative progress callback.
        opener: Optional injected opener for tests.
        cancel: Optional cancellation predicate.
        token: Optional GitHub token for authenticated requests.

    Returns:
        Destination path.

    Raises:
        DownloaderError: When verification fails or the response is invalid.
        DownloaderCancelled: When cancellation is requested.

    """
    expected = _digest_value(asset)
    url = str(asset["browser_download_url"])
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    offset = partial.stat().st_size if partial.exists() else 0
    headers = {"User-Agent": "StanzaWeaver-Downloader"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = Request(url, headers=headers)
    open_url = opener or _default_opener
    try:
        with open_url(request) as response:
            status = getattr(response, "status", 200)
            if offset and status == 200:
                offset = 0
            length = response.headers.get("Content-Length")
            total = offset + int(length) if length else None
            mode = "ab" if offset else "wb"
            with partial.open(mode) as handle:
                while True:
                    _check_cancel(cancel)
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    if progress:
                        progress(len(chunk), total)
    except DownloaderError:
        raise
    except Exception as e:
        raise DownloaderError(f"Download failed for {url}: {e}") from e
    if _sha256_file(partial) != expected:
        raise DownloaderError(f"SHA-256 mismatch for {asset.get('name', url)}")
    partial.replace(destination)
    return destination


def download_release_assets(
    assets: list[dict[str, Any]],
    directory: Path,
    *,
    progress: ProgressCallback | None = None,
    opener: Opener | None = None,
    cancel: CancelCallback | None = None,
    token: str = "",
) -> list[Path]:
    """Download every asset in order and verify each digest.

    Args:
        assets: Ordered release assets.
        directory: Destination directory.
        progress: Optional cumulative progress callback.
        opener: Optional injected opener for tests.
        cancel: Optional cancellation predicate.
        token: Optional GitHub token for API/asset requests.

    Returns:
        Paths of downloaded volumes in order.

    Raises:
        DownloaderError: On any failed download or digest mismatch.
        DownloaderCancelled: When cancellation is requested.

    """
    paths: list[Path] = []
    for asset in assets:
        _check_cancel(cancel)
        name = str(asset.get("name", "asset"))
        path = directory / name
        paths.append(
            _download_one(asset, path, progress, opener, cancel=cancel, token=token)
        )
    return paths


def _http_json(
    url: str, fetcher: JsonFetcher | None = None, *, token: str = ""
) -> dict[str, Any]:
    """Fetch a JSON object from GitHub.

    Args:
        url: HTTPS URL.
        fetcher: Optional injected fetcher for tests.
        token: Optional GitHub token for authenticated requests.

    Returns:
        Parsed JSON object.

    Raises:
        DownloaderError: On network or JSON failure.

    """
    if fetcher is not None:
        data = fetcher(url)
        if not isinstance(data, dict):
            raise DownloaderError("GitHub returned unexpected release metadata")
        return data
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "StanzaWeaver-Downloader",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))
    except Exception as e:
        raise DownloaderError(f"Unable to fetch release metadata: {e}") from e
    if not isinstance(data, dict):
        raise DownloaderError("GitHub returned unexpected release metadata")
    return data


def fetch_release(
    version: str,
    fetcher: JsonFetcher | None = None,
    *,
    token: str = "",
) -> dict[str, Any]:
    """Fetch the GitHub release matching the downloader version.

    Args:
        version: Application version without a leading ``v``.
        fetcher: Optional injected fetcher for tests.
        token: Optional GitHub token for authenticated requests.

    Returns:
        Release dictionary.

    Raises:
        DownloaderError: When metadata is unavailable or malformed.

    """
    url = RELEASE_API + version.lstrip("v")
    payload = _http_json(url, fetcher, token=token)
    if not isinstance(payload.get("assets"), list):
        raise DownloaderError("Release metadata has no assets")
    return payload


COMPONENT_MANIFEST_SUFFIX = "-components.json"
COMPONENT_STATE_NAME = ".stanzaweaver-components.json"


def component_manifest_asset(assets: Any, platform: str) -> dict[str, Any] | None:
    """Find the component manifest asset for a platform.

    Args:
        assets: Release assets list.
        platform: CI platform name.

    Returns:
        Manifest asset dictionary, or None when the release has no components.
    """
    if not isinstance(assets, list):
        return None
    expected = f"StanzaWeaver-{platform}{COMPONENT_MANIFEST_SUFFIX}"
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name") == expected:
            return asset
    return None


def parse_component_manifest(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a component manifest.

    Args:
        payload: Parsed JSON manifest.

    Returns:
        Normalized manifest with a components list.

    Raises:
        DownloaderError: When the manifest is malformed.
    """
    components = payload.get("components")
    if not isinstance(components, list) or not components:
        raise DownloaderError("Component manifest has no components")
    normalized: list[dict[str, Any]] = []
    for item in components:
        if not isinstance(item, dict):
            raise DownloaderError("Component manifest entry is malformed")
        name = item.get("name")
        assets = item.get("assets")
        digest = item.get("digest")
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(assets, list)
            or not assets
            or not all(isinstance(asset, str) and asset for asset in assets)
            or not isinstance(digest, str)
            or not digest
        ):
            raise DownloaderError("Component manifest entry is incomplete")
        normalized.append({"name": name, "digest": digest, "assets": list(assets)})
    return {"components": normalized}


def read_component_state(target_dir: Path) -> dict[str, str]:
    """Read installed component digests.

    Args:
        target_dir: Application installation directory.

    Returns:
        Mapping of component name to digest; empty when absent/malformed.
    """
    path = target_dir / COMPONENT_STATE_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    components = data.get("components") if isinstance(data, dict) else None
    if not isinstance(components, dict):
        return {}
    return {
        str(name): str(digest)
        for name, digest in components.items()
        if isinstance(name, str) and isinstance(digest, str)
    }


def write_component_state(target_dir: Path, components: dict[str, str]) -> None:
    """Persist installed component digests atomically.

    Args:
        target_dir: Application installation directory.
        components: Mapping of component name to digest.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / COMPONENT_STATE_NAME
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps({"components": components}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def collect_component_assets(
    component: dict[str, Any], release_assets: Any
) -> list[dict[str, Any]]:
    """Collect the release assets belonging to one component.

    Args:
        component: Normalized component entry.
        release_assets: GitHub release assets list.

    Returns:
        Ordered asset dictionaries.

    Raises:
        DownloaderError: When an asset is missing.
    """
    if not isinstance(release_assets, list):
        raise DownloaderError("Release assets are missing")
    by_name = {
        str(asset.get("name")): asset
        for asset in release_assets
        if isinstance(asset, dict)
    }
    selected: list[dict[str, Any]] = []
    for name in component["assets"]:
        asset = by_name.get(name)
        if asset is None:
            raise DownloaderError(f"Component asset missing: {name}")
        selected.append(asset)
    return selected


def download_components(
    manifest: dict[str, Any],
    release_assets: list[dict[str, Any]],
    target_dir: Path,
    *,
    progress: ProgressCallback | None = None,
    opener: Opener | None = None,
    cancel: CancelCallback | None = None,
    token: str = "",
) -> list[str]:
    """Install only components whose digest changed.

    Args:
        manifest: Normalized component manifest.
        release_assets: Release assets list.
        target_dir: Application installation directory.
        progress: Optional progress callback.
        opener: Optional injected opener for tests.
        cancel: Optional cancellation predicate.
        token: Optional GitHub token.

    Returns:
        Names of components that were installed.

    Raises:
        DownloaderError: On malformed/missing assets or extraction failure.
        DownloaderCancelled: When cancellation is requested.
    """
    state = read_component_state(target_dir)
    installed: list[str] = []
    for component in manifest["components"]:
        _check_cancel(cancel)
        if state.get(component["name"]) == component["digest"]:
            continue
        assets = collect_component_assets(component, release_assets)
        with tempfile.TemporaryDirectory(prefix="stanzaweaver-component-") as temp:
            parts = download_release_assets(
                assets,
                Path(temp),
                progress=progress,
                opener=opener,
                cancel=cancel,
                token=token,
            )
            extract_release(parts, target_dir)
        state[component["name"]] = component["digest"]
        write_component_state(target_dir, state)
        installed.append(component["name"])
    return installed


def _safe_target(root: Path, name: str) -> Path:
    """Resolve an archive member path under a target directory.

    Args:
        root: Extraction root.
        name: Archive member name.

    Returns:
        Safe absolute target path.

    Raises:
        DownloaderError: On absolute paths, ``..`` or escape attempts.

    """
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise DownloaderError(f"Unsafe absolute path in archive: {name}")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise DownloaderError(f"Unsafe parent path in archive: {name}")
    if not parts:
        raise DownloaderError(f"Empty archive member name: {name}")
    target = root.joinpath(*parts)
    try:
        target.resolve().relative_to(root.resolve())
    except (OSError, ValueError) as e:
        raise DownloaderError(f"Archive member escapes target: {name}") from e
    return target


def _chmod_file(path: Path) -> None:
    """Apply a usable permission mode to an extracted file.

    Args:
        path: Extracted file path.

    """
    if os.name == "nt":
        return
    mode = 0o755 if path.name in {"StanzaWeaver", "StanzaWeaver.sh"} else 0o644
    path.chmod(mode)


def _extract_standard_zip(zip_path: Path, target_dir: Path) -> None:
    """Extract a normal ZIP archive with path validation.

    Args:
        zip_path: ZIP file.
        target_dir: Extraction root.

    Raises:
        DownloaderError: On unsafe paths or malformed archives.

    """
    import zipfile

    target_dir.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as archive:
            for info in archive.infolist():
                target = _safe_target(target_dir, info.filename)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open("wb") as output:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
                _chmod_file(target)
    except DownloaderError:
        raise
    except Exception as e:
        raise DownloaderError(f"Unable to extract archive: {e}") from e


def _zip64_sizes(
    extra: bytes, compressed: int, uncompressed: int
) -> tuple[int, int, bool]:
    """Read Zip64 size fields from an extra block when present.

    Args:
        extra: Extra field bytes.
        compressed: Original compressed size field.
        uncompressed: Original uncompressed size field.

    Returns:
        (uncompressed, compressed, is_zip64).

    """
    if compressed != 0xFFFFFFFF and uncompressed != 0xFFFFFFFF:
        return uncompressed, compressed, False
    position = 0
    while position + 4 <= len(extra):
        tag, size = struct.unpack_from("<HH", extra, position)
        payload = extra[position + 4 : position + 4 + size]
        if tag == 0x0001:
            values = list(struct.unpack("<" + "Q" * (len(payload) // 8), payload))
            index = 0
            if uncompressed == 0xFFFFFFFF and index < len(values):
                uncompressed = values[index]
                index += 1
            if compressed == 0xFFFFFFFF and index < len(values):
                compressed = values[index]
            return uncompressed, compressed, True
        position += 4 + size
    return uncompressed, compressed, False


def _read_exact(handle: BinaryIO, size: int) -> bytes:
    """Read exactly ``size`` bytes or raise.

    Args:
        handle: Binary file object.
        size: Number of bytes.

    Returns:
        Read bytes.

    Raises:
        DownloaderError: On truncated archive.

    """
    data = handle.read(size)
    if len(data) != size:
        raise DownloaderError("Split archive is truncated")
    return data


def _extract_split_zip(archive_path: Path, target_dir: Path) -> None:
    r"""Extract an Info-ZIP split archive by walking local file headers.

    Concatenated Info-ZIP volumes start with a ``PK\\x07\\x08`` spanning
    marker and their central directory declares multiple disks, which
    :mod:`zipfile` rejects. Walking local headers avoids that limitation and
    also supports streamed entries with data descriptors.

    Args:
        archive_path: Concatenated split archive.
        target_dir: Extraction root.

    Raises:
        DownloaderError: On malformed or unsafe archive contents.

    """
    target_dir.mkdir(parents=True, exist_ok=True)
    with archive_path.open("rb") as handle:
        marker = handle.read(4)
        if marker != _SPANNING_MARKER:
            handle.seek(0)
        while True:
            signature = handle.read(4)
            if not signature:
                break
            if signature == _SPANNING_MARKER:
                continue
            if signature == _CENTRAL_HEADER:
                break
            if signature != _LOCAL_HEADER:
                raise DownloaderError("Split archive has an invalid local header")
            fixed = _read_exact(handle, 26)
            (
                _version,
                flags,
                method,
                _mtime,
                _mdate,
                crc,
                compressed,
                uncompressed,
                name_len,
                extra_len,
            ) = struct.unpack("<HHHHHIIIHH", fixed)
            raw_name = _read_exact(handle, name_len)
            extra = _read_exact(handle, extra_len)
            name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
            uncompressed, compressed, is_zip64 = _zip64_sizes(
                extra, compressed, uncompressed
            )
            target = _safe_target(target_dir, name)
            is_directory = name.endswith("/")
            if not is_directory:
                target.parent.mkdir(parents=True, exist_ok=True)
            output_handle: BinaryIO | None = None
            crc_value = 0
            try:
                if not is_directory:
                    output_handle = target.open("wb")
                if method == 0:
                    remaining = compressed
                    while remaining:
                        chunk = _read_exact(handle, min(1024 * 1024, remaining))
                        remaining -= len(chunk)
                        if output_handle is not None:
                            output_handle.write(chunk)
                            crc_value = zlib.crc32(chunk, crc_value)
                elif method == 8:
                    decompressor = zlib.decompressobj(-15)
                    if compressed:
                        remaining = compressed
                        while remaining:
                            raw = _read_exact(handle, min(1024 * 1024, remaining))
                            remaining -= len(raw)
                            chunk = decompressor.decompress(raw)
                            if output_handle is not None:
                                output_handle.write(chunk)
                                crc_value = zlib.crc32(chunk, crc_value)
                        chunk = decompressor.flush()
                        if output_handle is not None:
                            output_handle.write(chunk)
                            crc_value = zlib.crc32(chunk, crc_value)
                    else:
                        while not decompressor.eof:
                            raw = handle.read(1024 * 1024)
                            if not raw:
                                raise DownloaderError(
                                    "Split archive entry is truncated"
                                )
                            chunk = decompressor.decompress(raw)
                            if output_handle is not None:
                                output_handle.write(chunk)
                                crc_value = zlib.crc32(chunk, crc_value)
                            if decompressor.eof and decompressor.unused_data:
                                handle.seek(-len(decompressor.unused_data), 1)
                else:
                    raise DownloaderError(
                        f"Unsupported ZIP compression method {method} in {name}"
                    )
            finally:
                if output_handle is not None:
                    output_handle.close()
            if is_directory:
                target.mkdir(parents=True, exist_ok=True)
            else:
                _chmod_file(target)
            if crc and crc_value & 0xFFFFFFFF != crc:
                raise DownloaderError(f"CRC mismatch while extracting {name}")
            if flags & 0x8:
                position = handle.tell()
                descriptor = handle.read(4)
                if descriptor == _DATA_DESCRIPTOR:
                    handle.read(20 if is_zip64 else 12)
                else:
                    # Older writers omit the optional signature; skip the
                    # fixed-size descriptor instead of treating it as a header.
                    handle.seek(position)
                    handle.read(20 if is_zip64 else 12)
    if not any(target_dir.iterdir()):
        raise DownloaderError("Archive did not contain any files")


def extract_release(parts: Iterable[Path], target_dir: Path) -> None:
    """Extract a single-volume ZIP or a concatenated split ZIP.

    Args:
        parts: Downloaded volumes in order.
        target_dir: Destination directory.

    Raises:
        DownloaderError: On missing volumes or extraction failure.

    """
    files = list(parts)
    if not files:
        raise DownloaderError("No downloaded volumes to extract")
    if len(files) == 1 and files[0].suffix.lower() == ".zip":
        _extract_standard_zip(files[0], target_dir)
        return
    with tempfile.TemporaryDirectory(prefix="stanzaweaver-archive-") as temp:
        combined = Path(temp) / "combined.zip"
        with combined.open("wb") as output:
            for part in files:
                with part.open("rb") as source:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
        _extract_split_zip(combined, target_dir)
