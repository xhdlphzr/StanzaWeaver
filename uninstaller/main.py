# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Linux uninstaller for StanzaWeaver portable zip installations.

Windows installations are uninstalled through Windows Installer (MSI), and
macOS users remove StanzaWeaver.app with the Finder. This Linux-only helper
asks for confirmation, copies itself to a temporary location, then removes
StanzaWeaver-owned application files and the desktop launcher while preserving
user data in ``~/.stanza_weaver``.
"""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, cast

APP_TITLE = "StanzaWeaver Uninstaller"
MARKER_NAME = ".stanzaweaver-install"
#: Top-level entries owned by a StanzaWeaver Linux installation.
OWNED_FILES: tuple[str, ...] = (
    "StanzaWeaver",
    "StanzaWeaver-Uninstaller",
    MARKER_NAME,
)
OWNED_DIRS: tuple[str, ...] = ("_internal",)
OWNED_NAMES: frozenset[str] = frozenset((*OWNED_FILES, *OWNED_DIRS))
CONFIRM_TEXT = (
    "Uninstall StanzaWeaver?\n\n"
    "This removes the application files. Your configuration, history and "
    "custom templates in ~/.stanza_weaver are kept."
)


def resource_path(*parts: str) -> Path:
    """Resolve a bundled resource path.

    Args:
        *parts: Path components below the resource root.

    Returns:
        Resource path.
    """
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return root.joinpath(*parts)


def is_admin() -> bool:
    """Return whether the process is elevated.

    Returns:
        True when running as root.
    """
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid and geteuid() == 0)


def _command() -> list[str]:
    """Return the command to relaunch this uninstaller."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *sys.argv[1:]]
    return [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]]


def _relaunch_elevated() -> bool:
    """Request elevated privileges with pkexec."""
    command = _command()
    pkexec = shutil.which("pkexec")
    if pkexec is None:
        return False
    # pkexec sanitizes the caller environment; pass X11 display/auth through.
    env_args = [
        f"DISPLAY={os.environ.get('DISPLAY', '')}",
        f"XAUTHORITY={os.environ.get('XAUTHORITY', '')}",
    ]
    subprocess.Popen([pkexec, "/usr/bin/env", *env_args, *command])
    return True


def ensure_admin() -> None:
    """Ensure the uninstaller is elevated."""
    if is_admin():
        return
    if _relaunch_elevated():
        raise SystemExit(0)
    messagebox.showerror(
        APP_TITLE, "Administrator privileges are required to uninstall."
    )
    raise SystemExit(1)


def _set_icon(root: tk.Tk) -> tk.PhotoImage | None:
    """Apply the application icon when available."""
    icon_path = resource_path("assets", "Franx.png")
    if not icon_path.is_file():
        return None
    try:
        image = tk.PhotoImage(file=str(icon_path))
        root.iconphoto(True, image)
        return image
    except tk.TclError:
        return None


def _linux_desktop_file() -> Path | None:
    """Return the current user's freedesktop entry for StanzaWeaver."""
    import pwd

    raw_uid = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID")
    try:
        uid = int(raw_uid) if raw_uid else int(getattr(os, "getuid", lambda: 0)())
        home = Path(cast(Any, pwd).getpwuid(uid).pw_dir)
    except ValueError, KeyError:
        return None
    return home / ".local" / "share" / "applications" / "stanzaweaver.desktop"


def _remove_shortcuts() -> list[str]:
    """Remove the freedesktop launcher and return non-fatal errors."""
    desktop = _linux_desktop_file()
    if desktop is None:
        return []
    try:
        desktop.unlink(missing_ok=True)
    except OSError as e:
        return [f"{desktop}: {e}"]
    return []


def _retry_remove_file(path: Path) -> None:
    """Remove one file with retries for transient locks."""
    last_error: OSError | None = None
    for _ in range(10):
        try:
            path.unlink(missing_ok=True)
            return
        except OSError as e:
            last_error = e
            try:
                os.chmod(path, 0o700)
            except OSError:
                pass
            time.sleep(0.2)
    if last_error is not None:  # pragma: no branch - loop always sets an error
        raise last_error


def _owned_entries(root: Path) -> list[Path]:
    """Return only files/directories owned by the app installation."""
    entries: list[Path] = []
    for name in (*OWNED_FILES, *OWNED_DIRS):
        candidate = root / name
        if candidate.is_dir() and not candidate.is_symlink():
            for dirpath, dirnames, filenames in os.walk(candidate, topdown=False):
                current = Path(dirpath)
                entries.extend(current / child for child in filenames)
                entries.extend(current / child for child in dirnames)
            entries.append(candidate)
        elif candidate.exists() or candidate.is_symlink():
            entries.append(candidate)
    return entries


def _delete_contents(root: Path, progress: Any) -> list[str]:
    """Delete only StanzaWeaver-owned entries under root.

    Args:
        root: Installation directory.
        progress: Callback ``(done, total)``.

    Returns:
        Non-fatal deletion errors.
    """
    entries = _owned_entries(root)
    total = max(len(entries), 1)
    errors: list[str] = []
    for index, path in enumerate(entries, 1):
        try:
            if path.is_dir() and not path.is_symlink():
                path.rmdir()
            else:
                _retry_remove_file(path)
        except FileNotFoundError:
            pass
        except OSError as e:
            errors.append(f"{path}: {e}")
        progress(index, total)
    return errors


def _remove_root(root: Path) -> list[str]:
    """Remove the installation root only when no unrelated files remain.

    Args:
        root: Installation directory.

    Returns:
        Error messages when the root could not be removed.
    """
    last_error: OSError | None = None
    if root.is_dir():
        try:
            children = list(root.iterdir())
        except OSError:
            children = []
        if children and not any(child.name in OWNED_NAMES for child in children):
            # Unrelated files remain in a user-chosen directory; keep the root.
            return []
    for _ in range(40):
        if not root.exists():
            return []
        try:
            root.rmdir()
            return []
        except OSError as e:
            last_error = e
            time.sleep(0.25)
    detail = f": {last_error}" if last_error is not None else ""
    return [f"{root}: installation folder is still in use{detail}"]


class _UninstallWindow:  # pragma: no cover
    """Progress window for the temporary uninstaller process."""

    def __init__(self, root: Path) -> None:
        """Create the progress window and start deletion.

        Args:
            root: Installation directory.
        """
        self.install_root = root
        self.window = tk.Tk()
        self.window.title(APP_TITLE)
        self.window.geometry("460x160")
        self.window.resizable(False, False)
        self.icon = _set_icon(self.window)
        self.status = tk.StringVar(value="Removing application files...")
        self.progress = tk.DoubleVar(value=0.0)
        ttk.Label(
            self.window,
            text="Uninstalling StanzaWeaver",
            font=("", 14, "bold"),
        ).pack(anchor=tk.W, padx=20, pady=(18, 4))
        ttk.Label(self.window, textvariable=self.status).pack(anchor=tk.W, padx=20)
        ttk.Progressbar(
            self.window,
            variable=self.progress,
            maximum=100.0,
            mode="determinate",
        ).pack(fill=tk.X, padx=20, pady=10)
        self.messages: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.window.after(80, self._poll)
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        """Delete files in a background thread."""
        shortcut_errors = _remove_shortcuts()
        errors = _delete_contents(
            self.install_root,
            lambda done, total: self.messages.put(("progress", (done, total))),
        )
        self.messages.put(("status", "Removing installation folder..."))
        errors.extend(_remove_root(self.install_root))
        self.messages.put(("done", shortcut_errors + errors))

    def _poll(self) -> None:
        """Update the progress UI from worker messages."""
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                if kind == "progress":
                    done, total = payload
                    self.progress.set(min(100.0, done * 100.0 / total))
                    self.status.set(f"Removing application files... {done}/{total}")
                elif kind == "status":
                    self.status.set(str(payload))
                elif kind == "done":
                    self.progress.set(100.0)
                    errors = list(payload)
                    if errors:
                        self.status.set("Uninstall completed with errors")
                        messagebox.showerror(
                            APP_TITLE,
                            "Some files could not be removed:\n\n"
                            + "\n".join(errors[:8]),
                        )
                    else:
                        self.status.set("Uninstall complete")
                        messagebox.showinfo(
                            APP_TITLE,
                            "StanzaWeaver has been uninstalled.",
                        )
                    self.window.destroy()
                    return
        except queue.Empty:
            pass
        self.window.after(80, self._poll)

    def run(self) -> None:
        """Run the progress window."""
        self.window.mainloop()


def _copy_and_relaunch(root: Path) -> None:
    """Copy the uninstaller to a temp directory and relaunch in delete mode.

    Args:
        root: Installation directory.
    """
    temp_dir = Path(tempfile.mkdtemp(prefix="stanzaweaver-uninstall-"))
    target = temp_dir / Path(sys.executable).name
    shutil.copy2(sys.executable, target)
    target.chmod(0o755)
    subprocess.Popen([str(target), "--delete-root", str(root)], cwd=str(temp_dir))


def _run_delete_mode(root: Path) -> None:
    """Run the temporary copy that removes the old installation."""
    _UninstallWindow(root).run()


def main() -> None:  # pragma: no cover
    """Confirm and uninstall StanzaWeaver on Linux."""
    if len(sys.argv) >= 3 and sys.argv[1] == "--delete-root":
        root = Path(sys.argv[2])
        if not (root / MARKER_NAME).exists():
            return
        ensure_admin()
        _run_delete_mode(root)
        return

    executable_dir = Path(sys.executable).resolve().parent
    if not (executable_dir / MARKER_NAME).exists():
        hidden = tk.Tk()
        hidden.withdraw()
        messagebox.showerror(
            APP_TITLE,
            "This uninstaller is not inside a StanzaWeaver installation.",
        )
        hidden.destroy()
        raise SystemExit(1)
    root = executable_dir
    ensure_admin()
    root_window = tk.Tk()
    root_window.withdraw()
    _set_icon(root_window)
    confirmed = messagebox.askyesno(APP_TITLE, CONFIRM_TEXT, icon=messagebox.WARNING)
    root_window.destroy()
    if not confirmed:
        return
    _copy_and_relaunch(root)


if __name__ == "__main__":  # pragma: no cover
    main()
