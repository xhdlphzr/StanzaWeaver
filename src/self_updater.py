# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Download, verify and launch StanzaWeaver self-updates."""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from .logging_setup import get_logger

logger = get_logger(__name__)

#: Only GitHub release assets from this project may be downloaded.
RELEASE_DOWNLOAD_PREFIX = "https://github.com/xhdlphzr/StanzaWeaver/releases/download/"

#: Streaming download chunk size (bytes).
DOWNLOAD_CHUNK_SIZE = 1024 * 1024

ProgressCallback = Callable[[int, int, str], None] | None
OpenUrl = Callable[..., Any]
SpawnProcess = Callable[..., Any]


class UpdateInstallError(RuntimeError):
    """Raised when an update cannot be downloaded, verified or launched."""


def updates_root() -> Path:
    """Return the directory used for downloaded update files.

    Returns:
        User data update directory.
    """
    return Path.home() / ".stanza_weaver" / "updates"


def parse_checksums(text: str) -> dict[str, str]:
    """Parse a ``sha256sum``-style manifest into a name -> digest mapping.

    Args:
        text: Checksum manifest content.

    Returns:
        Mapping of file name to lowercase SHA-256 hex digest.
    """
    result: dict[str, str] = {}
    hex_chars = frozenset("0123456789abcdef")
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        digest = parts[0].lower()
        name = parts[1].strip().lstrip("*")
        if len(digest) != 64 or any(ch not in hex_chars for ch in digest):
            continue
        if not name:
            continue
        result[name] = digest
    return result


def _validated_url(url: Any) -> str:
    """Validate that a URL is a GitHub release download for this project.

    Args:
        url: Candidate download URL.

    Returns:
        The validated URL string.

    Raises:
        UpdateInstallError: When the URL is not an allowed release URL.
    """
    if not isinstance(url, str) or not url.startswith(RELEASE_DOWNLOAD_PREFIX):
        raise UpdateInstallError("Refusing to download from an untrusted URL")
    return url


def _progress(callback: ProgressCallback, done: int, total: int, label: str) -> None:
    """Invoke a progress callback when present."""
    if callback is not None:
        callback(done, total, label)


def download_file(
    url: str,
    dest: Path,
    expected_sha256: str,
    *,
    total_bytes: int = 0,
    opener: OpenUrl = urlopen,
    progress: ProgressCallback = None,
    label: str | None = None,
    timeout: float = 60.0,
    chunk_size: int = DOWNLOAD_CHUNK_SIZE,
) -> Path:
    """Stream a file to disk and verify its SHA-256 digest.

    Args:
        url: Trusted GitHub release asset URL.
        dest: Destination file path.
        expected_sha256: Expected lowercase/uppercase SHA-256 hex digest.
        total_bytes: Expected total size for progress reporting (0 unknown).
        opener: URL opener (injectable for tests).
        progress: Progress callback ``(downloaded, total, label)``.
        label: Display label (defaults to destination name).
        timeout: Network timeout in seconds.
        chunk_size: Read chunk size in bytes.

    Returns:
        The destination path after a successful verified download.

    Raises:
        UpdateInstallError: On network failure or checksum mismatch.
    """
    url = _validated_url(url)
    dest = Path(dest)
    part = dest.with_name(f"{dest.name}.part")
    display = label or dest.name
    request = Request(url, headers={"User-Agent": "StanzaWeaver-SelfUpdater"})
    digest = hashlib.sha256()
    downloaded = 0
    try:
        with opener(request, timeout=timeout) as response, part.open("wb") as handle:
            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                handle.write(chunk)
                digest.update(chunk)
                downloaded += len(chunk)
                _progress(progress, downloaded, total_bytes, display)
    except Exception as exc:  # wrap any network/IO failure
        with suppress(OSError):
            part.unlink(missing_ok=True)
        raise UpdateInstallError(f"Download failed for {dest.name}: {exc}") from exc
    if digest.hexdigest().lower() != expected_sha256.lower():
        with suppress(OSError):
            part.unlink(missing_ok=True)
        raise UpdateInstallError(f"Checksum mismatch for {dest.name}")
    os.replace(part, dest)
    return dest


def _fetch_checksums(url: str, opener: OpenUrl) -> dict[str, str]:
    """Download and parse the release checksum manifest."""
    url = _validated_url(url)
    request = Request(url, headers={"User-Agent": "StanzaWeaver-SelfUpdater"})
    try:
        with opener(request, timeout=60.0) as response:
            raw = response.read()
    except Exception as exc:  # wrap network failure
        raise UpdateInstallError(
            f"Unable to download update checksum manifest: {exc}"
        ) from exc
    return parse_checksums(raw.decode("utf-8", errors="replace"))


def _download_specs(
    update_info: dict[str, Any], platform_name: str
) -> list[dict[str, Any]]:
    """Validate and normalize the selected download descriptors."""
    raw_downloads = update_info.get("downloads")
    if not isinstance(raw_downloads, list) or not raw_downloads:
        raise UpdateInstallError("No update assets are available")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in raw_downloads:
        if not isinstance(raw, dict):
            raise UpdateInstallError("Invalid update asset entry")
        name = raw.get("name")
        url = raw.get("url")
        if (
            not isinstance(name, str)
            or not name
            or Path(name).name != name
            or name in (".", "..")
            or not isinstance(url, str)
            or not url
        ):
            raise UpdateInstallError("Invalid update asset entry")
        if name in seen:
            raise UpdateInstallError(f"Duplicate update asset {name}")
        seen.add(name)
        size = raw.get("size")
        size_int = size if isinstance(size, int) and size >= 0 else 0
        entries.append({"name": name, "url": url, "size": size_int})
    if platform_name == "Linux":
        entries.sort(key=lambda item: str(item["name"]))
        if not str(entries[-1]["name"]).endswith(".zip"):
            raise UpdateInstallError(
                "Linux update requires a .zip archive as the final asset"
            )
    return entries


def prepare_update(
    update_info: dict[str, Any],
    *,
    updates_dir: Path | None = None,
    opener: OpenUrl = urlopen,
    progress: ProgressCallback = None,
) -> dict[str, Any]:
    """Download and verify all assets needed for an update.

    Args:
        update_info: Result from :func:`src.update.check_for_update`.
        updates_dir: Directory for downloaded files (defaults to user data).
        opener: URL opener (injectable for tests).
        progress: Overall progress callback ``(downloaded, total, label)``.

    Returns:
        Prepared update dictionary with ``platform``, ``version``,
        ``work_dir`` and ordered ``paths``.

    Raises:
        UpdateInstallError: When metadata, checksums or downloads are invalid.
    """
    if not update_info.get("available"):
        raise UpdateInstallError("No update is available")
    if not update_info.get("can_update"):
        raise UpdateInstallError("This release does not provide self-update assets")
    platform_name = str(update_info.get("platform", ""))
    if platform_name not in ("Windows", "macOS", "Linux"):
        raise UpdateInstallError(
            f"Self-update is not supported on platform {platform_name!r}"
        )
    entries = _download_specs(update_info, platform_name)
    checksum_url = update_info.get("checksum_url")
    if not isinstance(checksum_url, str) or not checksum_url:
        raise UpdateInstallError("No checksum manifest URL is available")

    parent = Path(updates_dir) if updates_dir is not None else updates_root()
    parent.mkdir(parents=True, exist_ok=True)
    with suppress(OSError):
        parent.chmod(0o700)
    for existing in parent.iterdir():
        if existing.is_dir() and existing.name.startswith("update-"):
            shutil.rmtree(existing, ignore_errors=True)
    work_dir = Path(tempfile.mkdtemp(prefix="update-", dir=str(parent)))
    try:
        checksums = _fetch_checksums(checksum_url, opener)
        paths: list[Path] = []
        total_bytes = sum(int(entry["size"]) for entry in entries)
        completed_bytes = 0
        for entry in entries:
            name = str(entry["name"])
            expected = checksums.get(name)
            if expected is None:
                raise UpdateInstallError(f"No checksum published for {name}")
            base_bytes = completed_bytes

            def on_file(
                done: int, _total: int, label: str, _base: int = base_bytes
            ) -> None:
                _progress(progress, _base + done, total_bytes, label)

            path = download_file(
                str(entry["url"]),
                work_dir / name,
                expected,
                total_bytes=int(entry["size"]),
                opener=opener,
                progress=on_file if progress is not None else None,
                label=name,
            )
            paths.append(path)
            completed_bytes += int(entry["size"]) or path.stat().st_size
        return {
            "platform": platform_name,
            "version": str(update_info.get("latest_version", "")),
            "work_dir": work_dir,
            "paths": paths,
        }
    except Exception:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


def _ps_quote(value: str | Path) -> str:
    """Quote a value as a single-quoted PowerShell/POSIX-safe literal."""
    return "'" + str(value).replace("'", "''") + "'"


def _write_script(path: Path, content: str) -> Path:
    """Write an executable helper script."""
    path.write_text(content, encoding="utf-8")
    with suppress(OSError):
        path.chmod(0o700)
    return path


def _spawn_helper(
    command: list[str],
    work_dir: Path,
    spawn: SpawnProcess,
    *,
    windows: bool,
) -> None:
    """Launch a detached helper after the current process exits."""
    kwargs: dict[str, Any] = {
        "cwd": str(work_dir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if windows:
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    try:
        spawn(command, **kwargs)
    except OSError as exc:
        raise UpdateInstallError(
            f"Unable to start the update installer: {exc}"
        ) from exc


def _install_windows(
    prepared: dict[str, Any],
    executable: Path,
    pid: int,
    work_dir: Path,
    spawn: SpawnProcess,
) -> list[str]:
    """Create and launch the Windows PowerShell installer helper."""
    msi = Path(prepared["paths"][0])
    script = _write_script(
        work_dir / "install_update.ps1",
        "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                f"$waitPid = {pid}",
                "while (Get-Process -Id $waitPid -ErrorAction SilentlyContinue) {",
                "    Start-Sleep -Milliseconds 200",
                "}",
                f"$arguments = '/i \"{str(msi).replace(chr(39), chr(39) * 2)}\" /passive /norestart'",
                (
                    "$installer = Start-Process -FilePath 'msiexec.exe' "
                    "-ArgumentList $arguments -Verb RunAs -Wait -PassThru"
                ),
                "if ($installer.ExitCode -eq 0 -or $installer.ExitCode -eq 3010) {",
                f"    Start-Process -FilePath {_ps_quote(executable)}",
                "}",
            ]
        )
        + "\n",
    )
    command = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-File",
        str(script),
    ]
    _spawn_helper(command, work_dir, spawn, windows=True)
    return command


def _install_macos(
    prepared: dict[str, Any],
    executable: Path,
    pid: int,
    work_dir: Path,
    spawn: SpawnProcess,
) -> list[str]:
    """Create and launch the macOS bundle replacement helper."""
    bundle = next(
        (
            parent
            for parent in (executable, *executable.parents)
            if parent.suffix == ".app"
        ),
        None,
    )
    if bundle is None:
        raise UpdateInstallError(
            "Cannot locate the StanzaWeaver.app bundle for self-update"
        )
    if not os.access(bundle.parent, os.W_OK):
        raise UpdateInstallError(f"Update destination is not writable: {bundle.parent}")
    dmg = Path(prepared["paths"][0])
    mount = work_dir / "mount"
    staged = bundle.with_name(bundle.name + ".new")
    backup = bundle.with_name(bundle.name + ".old")
    script = _write_script(
        work_dir / "install_update.sh",
        "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                f"while kill -0 {pid} 2>/dev/null; do sleep 0.2; done",
                f"MOUNT={shlex.quote(str(mount))}",
                f"TARGET={shlex.quote(str(bundle))}",
                f"STAGED={shlex.quote(str(staged))}",
                f"BACKUP={shlex.quote(str(backup))}",
                'mkdir -p "$MOUNT"',
                f'hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT" {shlex.quote(str(dmg))} >/dev/null',
                "trap 'hdiutil detach \"$MOUNT\" >/dev/null 2>&1 || true' EXIT",
                'rm -rf "$STAGED" "$BACKUP"',
                'ditto "$MOUNT/StanzaWeaver.app" "$STAGED"',
                'mv "$TARGET" "$BACKUP"',
                'if mv "$STAGED" "$TARGET"; then',
                '    rm -rf "$BACKUP"',
                "else",
                '    mv "$BACKUP" "$TARGET"',
                "    exit 1",
                "fi",
                'hdiutil detach "$MOUNT" >/dev/null 2>&1 || true',
                "trap - EXIT",
                'open "$TARGET"',
            ]
        )
        + "\n",
    )
    command = ["/bin/sh", str(script)]
    _spawn_helper(command, work_dir, spawn, windows=False)
    return command


def _install_linux(
    prepared: dict[str, Any],
    executable: Path,
    pid: int,
    work_dir: Path,
    spawn: SpawnProcess,
    which: Callable[[str], str | None],
) -> list[str]:
    """Create and launch the Linux split-zip replacement helper."""
    unzip_path = which("unzip")
    if not unzip_path:
        raise UpdateInstallError(
            "unzip is required for Linux self-update but was not found"
        )
    install_dir = executable.parent
    if install_dir.name != "StanzaWeaver" or executable.name != "StanzaWeaver":
        raise UpdateInstallError(
            f"Not a packaged StanzaWeaver application directory: {install_dir}"
        )
    if not os.access(install_dir, os.W_OK) or not os.access(
        install_dir.parent, os.W_OK
    ):
        raise UpdateInstallError(f"Update destination is not writable: {install_dir}")
    archive = Path(prepared["paths"][-1])
    stage = install_dir.with_name(install_dir.name + ".update-stage")
    backup = install_dir.with_name(install_dir.name + ".update-backup")
    script = _write_script(
        work_dir / "install_update.sh",
        "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                f"while kill -0 {pid} 2>/dev/null; do sleep 0.2; done",
                f"STAGE={shlex.quote(str(stage))}",
                f"BACKUP={shlex.quote(str(backup))}",
                f"INSTALL={shlex.quote(str(install_dir))}",
                'rm -rf "$STAGE" "$BACKUP"',
                'mkdir -p "$STAGE"',
                f'{shlex.quote(unzip_path)} -q -o {shlex.quote(str(archive))} -d "$STAGE"',
                'NEW_APP="$STAGE/StanzaWeaver"',
                'test -x "$NEW_APP/StanzaWeaver"',
                'mv "$INSTALL" "$BACKUP"',
                'if mv "$NEW_APP" "$INSTALL"; then',
                '    rm -rf "$BACKUP" "$STAGE"',
                "else",
                '    mv "$BACKUP" "$INSTALL"',
                "    exit 1",
                "fi",
                'exec "$INSTALL/StanzaWeaver" >/dev/null 2>&1 &',
            ]
        )
        + "\n",
    )
    command = ["/bin/sh", str(script)]
    _spawn_helper(command, work_dir, spawn, windows=False)
    return command


def install_prepared(
    prepared: dict[str, Any],
    *,
    executable: str | Path | None = None,
    pid: int | None = None,
    spawn: SpawnProcess = subprocess.Popen,
    which: Callable[[str], str | None] = shutil.which,
) -> list[str]:
    """Launch a detached helper that waits for this process and installs.

    Args:
        prepared: Return value from :func:`prepare_update`.
        executable: Current application executable (defaults to sys.executable).
        pid: Current process id (defaults to os.getpid()).
        spawn: Process spawner (injectable for tests).
        which: Executable lookup function (Linux unzip detection).

    Returns:
        Command line used to launch the helper.

    Raises:
        UpdateInstallError: On unsupported platform or launch failure.
    """
    platform_name = str(prepared.get("platform", ""))
    exe = Path(executable or sys.executable).resolve()
    current_pid = os.getpid() if pid is None else int(pid)
    work_dir = Path(prepared["work_dir"])
    if platform_name == "Windows":
        return _install_windows(prepared, exe, current_pid, work_dir, spawn)
    if platform_name == "macOS":
        return _install_macos(prepared, exe, current_pid, work_dir, spawn)
    if platform_name == "Linux":
        return _install_linux(prepared, exe, current_pid, work_dir, spawn, which)
    raise UpdateInstallError(
        f"Self-update is not supported on platform {platform_name!r}"
    )
