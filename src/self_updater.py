# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Download, verify and launch StanzaWeaver self-updates."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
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

#: Only abandoned update work directories older than this are cleaned up, so
#: another running instance's staged payload or detached helper is untouched.
STALE_UPDATE_DIR_AGE_SECONDS = 24 * 60 * 60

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


def result_file() -> Path:
    """Return the path where update helpers record their final result.

    Returns:
        Path to ``~/.stanza_weaver/update-result.json``.
    """
    return Path.home() / ".stanza_weaver" / "update-result.json"


def read_update_result(consume: bool = True) -> dict[str, str] | None:
    """Read the result written by the detached update helper.

    Args:
        consume: Remove the result file after reading when True.

    Returns:
        ``{"status": "success"|"failed", "version", "message"}`` or None when
        no valid result exists.
    """
    path = result_file()
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return None
    if consume:
        with suppress(OSError):
            path.unlink(missing_ok=True)
    try:
        data: Any = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    status = data.get("status")
    if status not in ("success", "failed"):
        return None
    return {
        "status": str(status),
        "version": str(data.get("version", "")),
        "message": str(data.get("message", "")),
    }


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
    now = time.time()
    for existing in parent.iterdir():
        if not (existing.is_dir() and existing.name.startswith("update-")):
            continue
        try:
            stale = now - existing.stat().st_mtime > STALE_UPDATE_DIR_AGE_SECONDS
        except OSError:
            stale = False
        if stale:
            shutil.rmtree(existing, ignore_errors=True)
    work_dir = Path(tempfile.mkdtemp(prefix="update-", dir=str(parent)))
    try:
        checksums = _fetch_checksums(checksum_url, opener)
        paths: list[Path] = []
        checksums_by_name: dict[str, str] = {}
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
            checksums_by_name[name] = expected.lower()
            completed_bytes += int(entry["size"]) or path.stat().st_size
        return {
            "platform": platform_name,
            "version": str(update_info.get("latest_version", "")),
            "tag_name": str(update_info.get("tag_name", "")),
            "work_dir": work_dir,
            "paths": paths,
            "checksums": checksums_by_name,
        }
    except Exception:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


def _ps_quote(value: str | Path) -> str:
    """Quote a value as a single-quoted PowerShell/POSIX-safe literal."""
    return "'" + str(value).replace("'", "''") + "'"


def _write_script(path: Path, content: str) -> Path:
    """Write an executable helper script."""
    encoding = "utf-8-sig" if path.suffix == ".ps1" else "utf-8"
    path.write_text(content, encoding=encoding, newline="\n")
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
        # DETACHED_PROCESS causes powershell.exe to exit without running -File.
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "CREATE_NO_WINDOW", 0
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


def _shell_result_lines(result_path: Path, version: str) -> list[str]:
    """Return POSIX shell helpers that persist the update result."""
    return [
        f"RESULT={shlex.quote(str(result_path))}",
        f"VERSION_JSON={shlex.quote(json.dumps(version))}",
        "write_result() {",
        (
            '    printf \'{"status":"%s","version":%s,"message":"%s"}\\n\' '
            '"$1" "$VERSION_JSON" "$2" > "$RESULT.tmp" 2>/dev/null || return 0'
        ),
        '    mv -f "$RESULT.tmp" "$RESULT" 2>/dev/null || true',
        "}",
    ]


def _install_windows(
    prepared: dict[str, Any],
    executable: Path,
    pid: int,
    work_dir: Path,
    spawn: SpawnProcess,
    result_path: Path,
) -> list[str]:
    """Create and launch the Windows PowerShell installer helper."""
    msi = Path(prepared["paths"][0])
    version = str(prepared.get("version", ""))
    digest = str((prepared.get("checksums") or {}).get(msi.name, ""))
    script = _write_script(
        work_dir / "install_update.ps1",
        "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                f"$resultPath = {_ps_quote(result_path)}",
                f"$appExe = {_ps_quote(executable)}",
                f"$waitPid = {pid}",
                "function Write-UpdateResult([string]$Status, [string]$Message) {",
                "    $payload = [ordered]@{",
                "        status = $Status",
                f"        version = {_ps_quote(version)}",
                "        message = $Message",
                "    } | ConvertTo-Json -Compress",
                "    try {",
                (
                    "        Set-Content -LiteralPath ($resultPath + '.tmp') "
                    "-Value $payload -Encoding UTF8"
                ),
                (
                    "        Move-Item -LiteralPath ($resultPath + '.tmp') "
                    "-Destination $resultPath -Force"
                ),
                "    } catch { }",
                "}",
                "function Restart-OldApp {",
                "    try { Start-Process -FilePath $appExe } catch { }",
                "}",
                "try {",
                "    while (Get-Process -Id $waitPid -ErrorAction SilentlyContinue) {",
                "        Start-Sleep -Milliseconds 200",
                "    }",
                f"    $actualHash = (Get-FileHash -Algorithm SHA256 -LiteralPath {_ps_quote(msi)}).Hash.ToLower()",
                f"    if ($actualHash -ne {_ps_quote(digest)}) {{ throw 'Update file checksum changed before installation' }}",
                f"    $arguments = '/i \"{str(msi).replace(chr(39), chr(39) * 2)}\" /passive /norestart'",
                (
                    "    $installer = Start-Process -FilePath 'msiexec.exe' "
                    "-ArgumentList $arguments -Verb RunAs -Wait -PassThru "
                    "-ErrorAction Stop"
                ),
                "    if ($installer.ExitCode -eq 0 -or $installer.ExitCode -eq 3010) {",
                "        Write-UpdateResult 'success' ''",
                "        Start-Process -FilePath $appExe",
                "    } else {",
                "        Write-UpdateResult 'failed' \"msiexec exited with code $($installer.ExitCode)\"",
                "        Restart-OldApp",
                "    }",
                "} catch {",
                "    Write-UpdateResult 'failed' (\"Update helper failed: \" + $_.Exception.Message)",
                "    Restart-OldApp",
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
    result_path: Path,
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
    digest = str((prepared.get("checksums") or {}).get(dmg.name, ""))
    mount = work_dir / "mount"
    staged = bundle.with_name(bundle.name + ".new")
    backup = bundle.with_name(bundle.name + ".old")
    version = str(prepared.get("version", ""))
    script = _write_script(
        work_dir / "install_update.sh",
        "\n".join(
            [
                "#!/bin/sh",
                f"MOUNT={shlex.quote(str(mount))}",
                f"DMG={shlex.quote(str(dmg))}",
                f"TARGET={shlex.quote(str(bundle))}",
                f"STAGED={shlex.quote(str(staged))}",
                f"BACKUP={shlex.quote(str(backup))}",
                *_shell_result_lines(result_path, version),
                "fail() {",
                '    write_result failed "$1"',
                '    open "$TARGET" >/dev/null 2>&1 || true',
                "    exit 1",
                "}",
                f"while kill -0 {pid} 2>/dev/null; do sleep 0.2; done",
                "ACTUAL=$(shasum -a 256 \"$DMG\" | awk '{print $1}')",
                f'[ "$ACTUAL" = {shlex.quote(digest)} ] || fail "Update file checksum changed before installation"',
                'rm -rf "$STAGED" "$BACKUP" >/dev/null 2>&1 || true',
                'mkdir -p "$MOUNT" || fail "Cannot create mount directory"',
                f'hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT" {shlex.quote(str(dmg))} >/dev/null || fail "Cannot mount DMG"',
                'if ! ditto "$MOUNT/StanzaWeaver.app" "$STAGED"; then',
                '    hdiutil detach "$MOUNT" >/dev/null 2>&1 || true',
                '    fail "Cannot stage application bundle"',
                "fi",
                'hdiutil detach "$MOUNT" >/dev/null 2>&1 || true',
                'mv "$TARGET" "$BACKUP" || fail "Cannot back up current application"',
                'if ! mv "$STAGED" "$TARGET"; then',
                '    mv "$BACKUP" "$TARGET" >/dev/null 2>&1 || true',
                '    fail "Cannot install new application bundle"',
                "fi",
                'rm -rf "$BACKUP" >/dev/null 2>&1 || true',
                'write_result success ""',
                'open "$TARGET" >/dev/null 2>&1 || true',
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
    result_path: Path,
) -> list[str]:
    """Create and launch the Linux split-zip replacement helper."""
    unzip_path = which("unzip")
    if not unzip_path:
        raise UpdateInstallError(
            "unzip is required for Linux self-update but was not found"
        )
    zip_path = which("zip")
    if not zip_path:
        raise UpdateInstallError(
            "zip is required for Linux split-archive self-update but was not found"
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
    merged = work_dir / "merged-update.zip"
    checksums = prepared.get("checksums") or {}
    verify_lines: list[str] = []
    for path in prepared["paths"]:
        expected = str(checksums.get(path.name, ""))
        verify_lines.extend(
            [
                f"ACTUAL=$(sha256sum {shlex.quote(str(path))} | awk '{{print $1}}')",
                f'[ "$ACTUAL" = {shlex.quote(expected)} ] || fail "Update file checksum changed before installation"',
            ]
        )
    stage = install_dir.with_name(install_dir.name + ".update-stage")
    backup = install_dir.with_name(install_dir.name + ".update-backup")
    version = str(prepared.get("version", ""))
    script = _write_script(
        work_dir / "install_update.sh",
        "\n".join(
            [
                "#!/bin/sh",
                f"STAGE={shlex.quote(str(stage))}",
                f"BACKUP={shlex.quote(str(backup))}",
                f"INSTALL={shlex.quote(str(install_dir))}",
                f"ARCHIVE={shlex.quote(str(archive))}",
                f"MERGED={shlex.quote(str(merged))}",
                f"ZIP={shlex.quote(zip_path)}",
                *_shell_result_lines(result_path, version),
                "launch_app() {",
                '    if [ -x "$INSTALL/StanzaWeaver" ]; then',
                '        "$INSTALL/StanzaWeaver" >/dev/null 2>&1 &',
                "    fi",
                "}",
                "fail() {",
                '    write_result failed "$1"',
                "    launch_app",
                "    exit 1",
                "}",
                f"while kill -0 {pid} 2>/dev/null; do sleep 0.2; done",
                *verify_lines,
                'rm -rf "$STAGE" "$BACKUP" >/dev/null 2>&1 || true',
                'mkdir -p "$STAGE" || fail "Cannot create staging directory"',
                'rm -f "$MERGED" >/dev/null 2>&1 || true',
                '"$ZIP" -s 0 "$ARCHIVE" --out "$MERGED" >/dev/null 2>&1 || fail "Cannot merge split update archive"',
                f'{shlex.quote(unzip_path)} -q -o "$MERGED" -d "$STAGE" || {{ rm -rf "$STAGE"; fail "Cannot extract update archive"; }}',
                'NEW_APP="$STAGE/StanzaWeaver"',
                'if [ ! -x "$NEW_APP/StanzaWeaver" ]; then',
                '    rm -rf "$STAGE" >/dev/null 2>&1 || true',
                '    fail "Update archive is missing StanzaWeaver executable"',
                "fi",
                'mv "$INSTALL" "$BACKUP" || fail "Cannot back up current installation"',
                'if ! mv "$NEW_APP" "$INSTALL"; then',
                '    mv "$BACKUP" "$INSTALL" >/dev/null 2>&1 || true',
                '    fail "Cannot install new application files"',
                "fi",
                'rm -rf "$BACKUP" "$STAGE" >/dev/null 2>&1 || true',
                'write_result success ""',
                '"$INSTALL/StanzaWeaver" >/dev/null 2>&1 &',
            ]
        )
        + "\n",
    )
    command = ["/bin/sh", str(script)]
    _spawn_helper(command, work_dir, spawn, windows=False)
    return command


def _run_checked(command: list[str], run: Callable[..., Any], what: str) -> None:
    """Run a verification command and raise a readable error on failure."""
    try:
        completed = run(
            command,
            capture_output=True,
            text=True,
            timeout=120,
            # gh/powershell are console programs; hide their windows in the
            # windowed desktop app while keeping the verification active.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise UpdateInstallError(f"{what} could not run: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        raise UpdateInstallError(f"{what} failed: {detail or 'command failed'}")


def _verify_windows_signature(msi: Path, run: Callable[..., Any]) -> None:
    """Require a valid Authenticode signature on the downloaded MSI."""
    script = (
        "$sig = Get-AuthenticodeSignature -LiteralPath "
        f"{_ps_quote(msi)}; "
        "if ($sig.Status -ne 'Valid') { Write-Output $sig.Status; exit 1 }"
    )
    _run_checked(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            script,
        ],
        run,
        "Windows Authenticode verification",
    )


def _verify_macos_signature(dmg: Path, work_dir: Path, run: Callable[..., Any]) -> None:
    """Mount the DMG and verify codesign plus Gatekeeper/notarization."""
    mount = work_dir / "verify-mount"
    try:
        mount.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise UpdateInstallError(
            f"Unable to create macOS verification mountpoint: {exc}"
        ) from exc
    _run_checked(
        [
            "hdiutil",
            "attach",
            "-nobrowse",
            "-readonly",
            "-mountpoint",
            str(mount),
            str(dmg),
        ],
        run,
        "macOS DMG mount",
    )
    try:
        app_bundle = mount / "StanzaWeaver.app"
        _run_checked(
            [
                "codesign",
                "--verify",
                "--deep",
                "--strict",
                "--verbose=2",
                str(app_bundle),
            ],
            run,
            "macOS code signature verification",
        )
        _run_checked(
            [
                "spctl",
                "--assess",
                "--type",
                "execute",
                "--verbose=4",
                str(app_bundle),
            ],
            run,
            "macOS Gatekeeper assessment",
        )
    finally:
        try:
            run(
                ["hdiutil", "detach", str(mount)],
                capture_output=True,
                text=True,
                timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError, subprocess.TimeoutExpired:
            pass


def _verify_attestations(
    paths: list[Path],
    run: Callable[..., Any],
    which: Callable[[str], str | None],
    source_tag: str,
) -> None:
    """Verify every downloaded asset against GitHub build provenance."""
    if not source_tag:
        raise UpdateInstallError(
            "No release tag is available to bind GitHub provenance verification"
        )
    source_ref = (
        source_tag if source_tag.startswith("refs/") else f"refs/tags/{source_tag}"
    )
    gh = which("gh")
    if not gh:
        raise UpdateInstallError(
            "GitHub CLI (gh) is required to verify build provenance"
        )
    for path in paths:
        _run_checked(
            [
                gh,
                "attestation",
                "verify",
                str(path),
                "--repo",
                "xhdlphzr/StanzaWeaver",
                "--signer-workflow",
                "xhdlphzr/StanzaWeaver/.github/workflows/ci.yml",
                "--source-ref",
                source_ref,
                "--deny-self-hosted-runners",
            ],
            run,
            f"GitHub build provenance verification for {path.name}",
        )


def verify_prepared(
    prepared: dict[str, Any],
    *,
    run: Callable[..., Any] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, Any]:
    """Verify platform signatures or GitHub provenance before installation.

    Windows checks Authenticode on the MSI, macOS checks codesign and Gatekeeper
    on the mounted app bundle, and Linux uses GitHub CLI attestation
    verification. If verification cannot be established, returns an
    unverified result so the caller can ask the user for explicit consent.

    Args:
        prepared: Prepared update dictionary.
        run: Subprocess runner (injectable for tests).
        which: Command lookup function (injectable for tests).

    Returns:
        ``{"verified": bool, "method": str, "reason": str}`` describing
        whether authenticity was verified.

    Raises:
        UpdateInstallError: When assets or the platform are invalid.
    """
    platform_name = str(prepared.get("platform", ""))
    paths = [Path(item) for item in prepared.get("paths", [])]
    source_tag = str(prepared.get("tag_name", ""))
    if not paths:
        raise UpdateInstallError("No downloaded assets are available to verify")
    if platform_name == "Linux":
        try:
            _verify_attestations(paths, run, which, source_tag)
        except UpdateInstallError as exc:
            return {
                "verified": False,
                "method": "none",
                "kind": "unsigned",
                "reason": str(exc),
            }
        return {
            "verified": True,
            "method": "github-attestation",
            "kind": "verified",
            "reason": "",
        }
    if platform_name not in ("Windows", "macOS"):
        raise UpdateInstallError(
            f"Self-update verification is not supported on platform {platform_name!r}"
        )
    try:
        if platform_name == "Windows":
            _verify_windows_signature(paths[0], run)
            native_method = "authenticode"
        else:
            _verify_macos_signature(paths[0], Path(prepared["work_dir"]), run)
            native_method = "macos-codesign"
    except UpdateInstallError as native_error:
        if platform_name == "Windows":
            unsigned = "NotSigned" in str(native_error)
        else:
            unsigned = "not signed" in str(native_error).lower()
        if not unsigned:
            raise UpdateInstallError(
                f"Update signature verification failed: {native_error}"
            ) from native_error
        try:
            _verify_attestations(paths, run, which, source_tag)
        except UpdateInstallError as provenance_error:
            return {
                "verified": False,
                "method": "none",
                "kind": "unsigned",
                "reason": (
                    "Update is unsigned or provenance could not be verified: "
                    f"{native_error}; GitHub attestation failed: "
                    f"{provenance_error}"
                ),
            }
        return {
            "verified": True,
            "method": "github-attestation",
            "kind": "verified",
            "reason": "",
        }
    try:
        _verify_attestations(paths, run, which, source_tag)
    except UpdateInstallError as provenance_error:
        return {
            "verified": False,
            "method": "none",
            "kind": "unsigned",
            "reason": (
                f"{native_method} signature is valid, but GitHub provenance "
                f"verification failed: {provenance_error}"
            ),
        }
    return {
        "verified": True,
        "method": f"{native_method}+github-attestation",
        "kind": "verified",
        "reason": "",
    }


def install_prepared(
    prepared: dict[str, Any],
    *,
    executable: str | Path | None = None,
    pid: int | None = None,
    result_path: Path | None = None,
    spawn: SpawnProcess = subprocess.Popen,
    which: Callable[[str], str | None] = shutil.which,
) -> list[str]:
    """Launch a detached helper that waits for this process and installs.

    Args:
        prepared: Return value from :func:`prepare_update`.
        executable: Current application executable (defaults to sys.executable).
        pid: Current process id (defaults to os.getpid()).
        result_path: Result status path (defaults to :func:`result_file`).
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
    result = Path(result_path) if result_path is not None else result_file()
    result.parent.mkdir(parents=True, exist_ok=True)
    with suppress(OSError):
        result.unlink(missing_ok=True)
    if platform_name == "Windows":
        return _install_windows(prepared, exe, current_pid, work_dir, spawn, result)
    if platform_name == "macOS":
        return _install_macos(prepared, exe, current_pid, work_dir, spawn, result)
    if platform_name == "Linux":
        return _install_linux(
            prepared, exe, current_pid, work_dir, spawn, which, result
        )
    raise UpdateInstallError(
        f"Self-update is not supported on platform {platform_name!r}"
    )
