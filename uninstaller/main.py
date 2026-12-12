# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""StanzaWeaver uninstaller.

The uninstaller lives inside the application directory. It asks for
confirmation, copies itself to a temporary location so Windows can release the
running executable, then removes the application directory. User data in
``~/.stanza_weaver`` is intentionally preserved.
"""

from __future__ import annotations

import ctypes
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from typing import Any

APP_TITLE = "StanzaWeaver Uninstaller"
MARKER_NAME = ".stanzaweaver-install"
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
        True when elevated.
    """
    if sys.platform == "win32":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:  # noqa: BLE001 - best-effort permission check
            return False
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid and geteuid() == 0)


def _command() -> list[str]:
    """Return the command to relaunch this uninstaller."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *sys.argv[1:]]
    return [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]]


def _relaunch_elevated() -> bool:
    """Request elevated privileges from the operating system."""
    command = _command()
    if sys.platform == "win32":
        result = ctypes.windll.shell32.ShellExecuteW(
            None,
            "runas",
            command[0],
            subprocess.list2cmdline(command[1:]),
            None,
            1,
        )
        return bool(int(result) > 32)
    if sys.platform == "darwin":
        command_text = " ".join(shlex.quote(part) for part in command)
        script = f'do shell script "{command_text}" with administrator privileges'
        subprocess.Popen(["osascript", "-e", script])
        return True
    pkexec = shutil.which("pkexec")
    if pkexec is None:
        return False
    subprocess.Popen([pkexec, *command])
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


def _delete_root(root: Path) -> None:
    """Delete an installation directory, retrying transient Windows locks.

    Args:
        root: Installation directory.
    """
    try:
        os.chdir(tempfile.gettempdir())
    except OSError:
        pass

    def _on_remove_error(
        function: Any, path: str, _error: BaseException
    ) -> None:
        try:
            os.chmod(path, 0o700)
            function(path)
        except OSError:
            pass

    last_error: Exception | None = None
    for _ in range(20):
        try:
            shutil.rmtree(root, onexc=_on_remove_error)
            return
        except FileNotFoundError:
            return
        except OSError as e:
            last_error = e
            time.sleep(0.3)
    # The contents may be gone while Windows still holds the directory handle.
    # Remove the now-empty directory explicitly once more.
    for _ in range(20):
        if not root.exists():
            return
        try:
            root.rmdir()
            return
        except OSError as e:
            last_error = e
            time.sleep(0.3)
    if last_error is not None:
        raise last_error


def _perform_delete(root: Path) -> None:
    """Delete the installation directory and report the result.

    Args:
        root: Installation directory.
    """
    try:
        _delete_root(root)
    except OSError as e:
        hidden = tk.Tk()
        hidden.withdraw()
        messagebox.showerror(APP_TITLE, f"Uninstall failed:\n{e}")
        hidden.destroy()
        raise SystemExit(1) from e


def _run_delete_mode(root: Path) -> None:
    """Run the temporary copy that removes the old installation."""
    _perform_delete(root)


def _copy_and_relaunch(root: Path) -> None:
    """Copy the uninstaller to a temp directory and relaunch in delete mode.

    Args:
        root: Installation directory.
    """
    temp_dir = Path(tempfile.mkdtemp(prefix="stanzaweaver-uninstall-"))
    target = temp_dir / Path(sys.executable).name
    shutil.copy2(sys.executable, target)
    if sys.platform != "win32":
        target.chmod(0o755)
    subprocess.Popen(
        [str(target), "--delete-root", str(root)],
        cwd=str(temp_dir),
    )


def main() -> None:
    """Confirm and uninstall StanzaWeaver."""
    if len(sys.argv) >= 3 and sys.argv[1] == "--delete-root":
        _run_delete_mode(Path(sys.argv[2]))
        return

    root = Path(sys.executable).resolve().parent
    if not (root / MARKER_NAME).exists():
        hidden = tk.Tk()
        hidden.withdraw()
        messagebox.showerror(
            APP_TITLE,
            "This uninstaller is not inside a StanzaWeaver installation.",
        )
        hidden.destroy()
        raise SystemExit(1)

    ensure_admin()
    root_window = tk.Tk()
    root_window.withdraw()
    _set_icon(root_window)
    confirmed = messagebox.askyesno(APP_TITLE, CONFIRM_TEXT, icon=messagebox.WARNING)
    root_window.destroy()
    if not confirmed:
        return
    _copy_and_relaunch(root)


if __name__ == "__main__":
    main()
