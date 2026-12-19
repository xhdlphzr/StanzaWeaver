# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""StanzaWeaver uninstaller.

The uninstaller lives inside the application directory. It asks for
confirmation, copies itself to a temporary location so Windows can release the
running executable, then shows a progress window while removing every file in
the application directory. User data in ``~/.stanza_weaver`` is intentionally
preserved.
"""

from __future__ import annotations

import ctypes
import importlib
import os
import queue
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from contextlib import suppress
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, cast

APP_TITLE = "StanzaWeaver Uninstaller"
MARKER_NAME = ".stanzaweaver-install"
#: Top-level entries owned by a StanzaWeaver onedir installation.
OWNED_FILES: tuple[str, ...] = (
    "StanzaWeaver.exe",
    "StanzaWeaver",
    "StanzaWeaver-Uninstaller",
    "StanzaWeaver-Uninstaller.exe",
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


def _shortcut_paths() -> list[Path]:
    """Return Start Menu shortcut paths created by the installer."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return []
    programs = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    paths = [
        programs / "StanzaWeaver.lnk",
        programs / "StanzaWeaver" / "StanzaWeaver.lnk",
    ]
    programdata = os.environ.get("PROGRAMDATA")
    if programdata:
        all_programs = (
            Path(programdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
        )
        paths.extend(
            [
                all_programs / "StanzaWeaver.lnk",
                all_programs / "StanzaWeaver" / "StanzaWeaver.lnk",
            ]
        )
    return paths


def _remove_windows_uninstall_entry() -> list[str]:
    """Remove Windows Settings > Apps registry entries."""
    errors: list[str] = []
    try:
        winreg = cast(Any, importlib.import_module("winreg"))
    except ImportError:
        return errors
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\StanzaWeaver"
    for root, access in (
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
        (winreg.HKEY_CURRENT_USER, 0),
    ):
        try:
            winreg.DeleteKeyEx(root, key_path, access, 0)
        except FileNotFoundError:
            pass
        except OSError as e:
            errors.append(f"Uninstall registry entry: {e}")
    return errors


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


def _remove_shortcuts(root: Path) -> list[str]:
    """Remove platform launchers and return non-fatal errors."""
    errors: list[str] = []
    if sys.platform == "win32":
        errors.extend(_remove_windows_uninstall_entry())
        for path in _shortcut_paths():
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                errors.append(f"{path}: {e}")
            if path.parent.name == "StanzaWeaver":
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
    elif sys.platform == "darwin" and root.suffix != ".app":
        bundle = root.parent / "StanzaWeaver.app"
        try:
            shutil.rmtree(bundle, ignore_errors=True)
        except OSError as e:
            errors.append(f"{bundle}: {e}")
    else:
        desktop = _linux_desktop_file()
        if desktop is not None:
            try:
                desktop.unlink(missing_ok=True)
            except OSError as e:
                errors.append(f"{desktop}: {e}")
    return errors


def _retry_remove_file(path: Path) -> None:
    """Remove one file with retries for transient Windows locks."""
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
    if root.name == "StanzaWeaver.app":
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            current = Path(dirpath)
            entries.extend(current / name for name in filenames)
            entries.extend(current / name for name in dirnames)
        return entries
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


def _stop_running_app() -> None:
    """Terminate a running StanzaWeaver process on Windows before deleting files."""
    if sys.platform != "win32":
        return
    taskkill = shutil.which("taskkill")
    if not taskkill:
        return
    with suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [taskkill, "/IM", "StanzaWeaver.exe", "/F"],
            capture_output=True,
            timeout=10,
            check=False,
        )


def _wait_for_processes(pids: list[int], timeout_seconds: float = 20.0) -> None:
    """Wait for the previous uninstaller processes to exit.

    Args:
        pids: Process IDs that may still use the installation directory as cwd.
        timeout_seconds: Maximum total wait time.
    """
    if sys.platform != "win32" or not pids:
        return
    kernel32 = ctypes.windll.kernel32
    synchronize = 0x00100000
    deadline = time.monotonic() + timeout_seconds
    for pid in pids:
        if pid <= 0 or pid == os.getpid():
            continue
        remaining = int((deadline - time.monotonic()) * 1000)
        if remaining <= 0:
            break
        handle = kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            # The process already exited or is inaccessible.
            time.sleep(0.1)
            continue
        try:
            kernel32.WaitForSingleObject(handle, remaining)
        finally:
            kernel32.CloseHandle(handle)


def _remove_root(root: Path) -> list[str]:
    """Remove the now-empty installation root directory.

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

    def __init__(self, root: Path, wait_pids: list[int]) -> None:
        """Create the progress window and start deletion.

        Args:
            root: Installation directory.
            wait_pids: Previous uninstaller process IDs to wait for.
        """
        self.install_root = root
        self.wait_pids = wait_pids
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
        _stop_running_app()
        shortcut_errors = _remove_shortcuts(self.install_root)
        errors = _delete_contents(
            self.install_root,
            lambda done, total: self.messages.put(("progress", (done, total))),
        )
        self.messages.put(("status", "Waiting for the uninstaller process to exit..."))
        _wait_for_processes(self.wait_pids)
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
    if sys.platform != "win32":
        target.chmod(0o755)
    command = [str(target), "--delete-root", str(root)]
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        pid = os.getpid()
        if pid > 0:
            command.extend(["--wait-pids", str(pid)])
    subprocess.Popen(command, cwd=str(temp_dir))


def _parse_wait_pids(argv: list[str]) -> list[int]:
    """Parse the optional --wait-pids argument.

    Args:
        argv: Command-line arguments.

    Returns:
        Process IDs to wait for.
    """
    if "--wait-pids" not in argv:
        return []
    index = argv.index("--wait-pids")
    if index + 1 >= len(argv):
        return []
    pids: list[int] = []
    for value in argv[index + 1].split(","):
        try:
            pids.append(int(value))
        except ValueError:
            continue
    return pids


def _run_delete_mode(root: Path, wait_pids: list[int]) -> None:
    """Run the temporary copy that removes the old installation."""
    _UninstallWindow(root, wait_pids).run()


def _delegate_msi_uninstall() -> bool:
    """Uninstall via Windows Installer when installed by the MSI."""
    if sys.platform != "win32":
        return False
    script = (
        "Get-ItemProperty "
        "'HKLM:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
        "'HKLM:\\Software\\WOW6432Node\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*',"
        "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\*' "
        "-ErrorAction SilentlyContinue | "
        "Where-Object { $_.DisplayName -eq 'StanzaWeaver' -and "
        "$_.WindowsInstaller -eq 1 } | "
        "Select-Object -First 1 -ExpandProperty PSChildName"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    product_code = result.stdout.strip()
    if not product_code:
        return False
    subprocess.run(
        ["msiexec.exe", "/x", product_code, "/passive", "/norestart"],
        check=False,
    )
    return True


def main() -> None:  # pragma: no cover
    """Confirm and uninstall StanzaWeaver."""
    if len(sys.argv) >= 3 and sys.argv[1] == "--delete-root":
        root = Path(sys.argv[2])
        if not (root / MARKER_NAME).exists():
            return
        ensure_admin()
        _run_delete_mode(root, _parse_wait_pids(sys.argv))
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
    for parent in executable_dir.parents:
        if parent.suffix == ".app":
            root = parent
            break

    ensure_admin()
    root_window = tk.Tk()
    root_window.withdraw()
    _set_icon(root_window)
    confirmed = messagebox.askyesno(APP_TITLE, CONFIRM_TEXT, icon=messagebox.WARNING)
    root_window.destroy()
    if not confirmed:
        return
    if _delegate_msi_uninstall():
        return
    _copy_and_relaunch(root)


if __name__ == "__main__":  # pragma: no cover
    main()
