# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Application logging (logging + RotatingFileHandler).

- File output: ~/.stanza_weaver/logs/stanza.log, rotated by RotatingFileHandler:
  once a log file reaches max_bytes it rotates, keeping backup_count backups
  (stanza.log.1, stanza.log.2 ...); the oldest backups beyond that count are
  overwritten, i.e. "new logs overwrite the oldest ones once the quota is
  reached, keeping a fixed number of backups".
- Console output: kept as well (visible when the desktop app starts).
- File logging is best-effort: if the log directory or file cannot be opened
  (read-only home, permission error, path collision), setup falls back to
  console logging instead of aborting application startup.
- Each module gets a named logger via get_logger(__name__); the log directory
  can be overridden with the STANZAWEAVER_LOG_DIR environment variable.
"""

import getpass
import logging
import logging.handlers
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

DEFAULT_DIR = Path.home() / ".stanza_weaver" / "logs"
DEFAULT_FILENAME = "stanza.log"
DEFAULT_MAX_BYTES = 1 * 1024 * 1024  # Max size of a single log file: 1 MiB
DEFAULT_BACKUP_COUNT = 5  # Number of rotated backups to keep

_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_configured = False
_CONFIG_LOCK = threading.Lock()


def get_logs_dir() -> Path:
    """Return the log directory (overridable via STANZAWEAVER_LOG_DIR).

    Returns:
        Log directory path.

    """
    env = os.environ.get("STANZAWEAVER_LOG_DIR")
    if env:
        return Path(env)
    return DEFAULT_DIR


def _set_mode(path: Path, mode: int) -> bool:
    """Restrict ``path`` to ``mode`` where the platform permits it.

    Args:
        path: File or directory path.
        mode: Permission bits for ``os.chmod``.

    Returns:
        True when the chmod succeeded, False otherwise.

    """
    if sys.platform == "win32":
        # os.chmod only toggles the read-only bit on Windows; restrict the ACL
        # to the current user, SYSTEM and Administrators instead.
        domain = os.environ.get("USERDOMAIN")
        user = getpass.getuser()
        account = f"{domain}\\{user}" if domain else user
        grant = f"{account}:"
        grant += "(OI)(CI)F" if path.is_dir() else "F"
        command = [
            "icacls",
            str(path),
            "/inheritance:r",
            "/grant:r",
            grant,
            "*S-1-5-18:F",
            "*S-1-5-32-544:F",
        ]
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError:
            return False
        return completed.returncode == 0
    try:
        os.chmod(path, mode)
    except OSError:
        return False
    return True


class _SecureRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Rotating file handler that re-applies 0600 on every (re)open."""

    def _open(self) -> Any:
        """Open the active log file and restrict its permissions."""
        stream = super()._open()
        _set_mode(Path(self.baseFilename), 0o600)
        return stream


def setup_logging(
    logs_dir: Path | None = None,
    level: int = logging.INFO,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backup_count: int = DEFAULT_BACKUP_COUNT,
) -> logging.Logger:
    """Configure the global logging system (idempotent; first call wins).

    Mount both a RotatingFileHandler and a console StreamHandler on the root
    logger; each module's named logger propagates to both. If the log
    directory/file cannot be created, only the console handler is mounted and
    a warning is emitted after setup — the function does not raise for
    filesystem permission/layout problems, so logging problems cannot prevent
    the application from starting.

    Args:
        logs_dir: Log directory (defaults to get_logs_dir()).
        level: Log level.
        max_bytes: Max size of a single log file (rotation is triggered on reaching it).
        backup_count: Number of rotated backups to keep (older ones are overwritten).

    Returns:
        The application's root logger (named "stanzaweaver").

    """
    global _configured
    if _configured:
        return logging.getLogger("stanzaweaver")
    with _CONFIG_LOCK:
        if _configured:
            return logging.getLogger("stanzaweaver")

        logs_dir = logs_dir or get_logs_dir()
        log_file = logs_dir / DEFAULT_FILENAME
        formatter = logging.Formatter(_FORMAT, datefmt=_DATEFMT)
        file_handler: logging.handlers.RotatingFileHandler | None = None
        file_error: OSError | None = None
        permission_error = False

        created_dir = not logs_dir.exists()
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
            if created_dir and not _set_mode(logs_dir, 0o700):
                permission_error = True
            file_handler = _SecureRotatingFileHandler(
                log_file,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
            file_handler.setFormatter(formatter)
        except OSError as exc:
            file_error = exc
            file_handler = None

        if file_handler is not None and not _set_mode(log_file, 0o600):
            permission_error = True

        root = logging.getLogger()
        root.setLevel(level)
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)
        if file_handler is not None:
            root.addHandler(file_handler)
        _configured = True

        app_logger = logging.getLogger("stanzaweaver")
        if file_error is not None:
            app_logger.warning(
                "File logging unavailable (%s); using console logging only",
                file_error,
            )
        elif permission_error:
            app_logger.warning(
                "Could not restrict log file permissions under %s", logs_dir
            )
        else:
            app_logger.debug(
                "Logging system initialized: %s (max_bytes=%s, backup_count=%s)",
                log_file,
                max_bytes,
                backup_count,
            )
        return app_logger


def get_logger(name: str) -> logging.Logger:
    """Return a named logger (organized by module name).

    Args:
        name: Logger name; conventionally __name__.

    Returns:
        A logging.Logger instance.

    """
    return logging.getLogger(name)
