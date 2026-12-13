# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Standalone GUI downloader for StanzaWeaver releases.

The downloader embeds its own application version (read from
``pyproject.toml`` at build time), resolves the matching GitHub release, and
downloads every platform archive volume before extracting it safely. It
requests administrator privileges at startup so the default install target can
be a system application directory.
"""

from __future__ import annotations

import ctypes
import importlib
import locale
import os
import plistlib
import queue
import shlex
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, cast

from src.downloader_core import (
    DownloaderCancelled,
    collect_platform_assets,
    download_release_assets,
    extract_release,
    fetch_release,
    partial_download_bytes,
    platform_name,
)
from src.version import get_version

APP_TITLE = "StanzaWeaver Downloader"


def resource_path(*parts: str) -> Path:
    """Resolve a bundled resource path.

    Args:
        *parts: Path components below the resource root.

    Returns:
        Resource path.
    """
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
    return root.joinpath(*parts)


STRINGS: dict[str, dict[str, str]] = {
    "zh": {
        "language": "语言",
        "platform": "平台",
        "release": "发布版本",
        "save_to": "保存到",
        "browse": "浏览...",
        "token": "GitHub Token（可选）",
        "token_hint": "用于避免 GitHub API 匿名访问限流",
        "download": "下载",
        "open_folder": "打开目录",
        "launch": "启动",
        "cancel": "取消",
        "loading": "正在获取发布信息...",
        "ready": "准备下载",
        "downloading": "正在下载 {count} 个分卷...",
        "resuming": "从 {size:.1f} MB 继续下载...",
        "verifying": "正在校验并解压...",
        "complete": "下载完成",
        "cancelled": "下载已取消，已保留分卷用于续传",
        "failed": "下载失败",
        "error": "错误",
        "extracted": "已解压到",
        "shortcut_created": "已创建开始菜单快捷方式",
        "shortcut_failed": "无法创建开始菜单快捷方式：{error}",
        "integration_created": "已添加到系统启动器：{path}",
        "integration_failed": "无法添加到系统启动器：{error}",
        "target_not_empty": "目标目录不是空的：\n{path}\n\n继续并覆盖？",
        "release_info": "版本：{tag}\n平台分卷：{count}\n下载大小：{size:.1f} MB\n目标：{target}",
        "no_admin": "需要管理员权限才能安装到系统目录。",
        "confirm": "确认",
    },
    "en": {
        "language": "Language",
        "platform": "Platform",
        "release": "Release",
        "save_to": "Save to",
        "browse": "Browse...",
        "token": "GitHub token (optional)",
        "token_hint": "Avoids anonymous GitHub API rate limits",
        "download": "Download",
        "open_folder": "Open folder",
        "launch": "Launch",
        "cancel": "Cancel",
        "loading": "Loading release information...",
        "ready": "Ready to download",
        "downloading": "Downloading {count} volume(s)...",
        "resuming": "Resuming from {size:.1f} MB...",
        "verifying": "Verifying and extracting...",
        "complete": "Download complete",
        "cancelled": "Download cancelled; partial files kept for resume",
        "failed": "Download failed",
        "error": "Error",
        "extracted": "Extracted to",
        "shortcut_created": "Start Menu shortcut created",
        "shortcut_failed": "Could not create Start Menu shortcut: {error}",
        "integration_created": "Added to system launcher: {path}",
        "integration_failed": "Could not add to system launcher: {error}",
        "target_not_empty": "Target folder is not empty:\n{path}\n\nContinue and overwrite?",
        "release_info": "Release: {tag}\nPlatform assets: {count} volume(s)\nDownload size: {size:.1f} MB\nTarget: {target}",
        "no_admin": "Administrator privileges are required to install into a system directory.",
        "confirm": "Confirm",
    },
}


def detect_language() -> str:
    """Detect the initial UI language.

    Returns:
        ``zh`` or ``en``.
    """
    override = os.environ.get("STANZAWEAVER_LANG", "").strip().lower()
    if override.startswith("zh"):
        return "zh"
    if override.startswith("en"):
        return "en"
    try:
        name = locale.getlocale()[0] or ""
    except ValueError, TypeError:
        name = ""
    return "zh" if name.lower().startswith("zh") else "en"


def is_admin() -> bool:
    """Return whether the process is running with administrator privileges.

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
    """Build the command used to relaunch this downloader.

    Returns:
        Executable and arguments.
    """
    if getattr(sys, "frozen", False):
        return [sys.executable, *sys.argv[1:]]
    return [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]]


def _relaunch_elevated() -> bool:
    """Ask the OS for administrator privileges and relaunch.

    Returns:
        True when an elevation request was launched.
    """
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


def _show_admin_error() -> None:
    """Show a platform-appropriate message when elevation is unavailable."""
    text = "Administrator privileges are required to run this downloader."
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, text, APP_TITLE, 0x10)
    elif sys.platform == "darwin":
        subprocess.Popen(["osascript", "-e", f'display alert "{text}" as critical'])
    else:
        print(text, file=sys.stderr)


def ensure_admin() -> None:
    """Require elevation, relaunching with an OS permission prompt if needed."""
    if is_admin():
        return
    if _relaunch_elevated():
        sys.exit(0)
    _show_admin_error()
    raise SystemExit(1)


def default_target() -> Path:
    """Return the default system install directory for the current platform.

    Returns:
        Application directory under the platform's system program location.
    """
    if sys.platform == "win32":
        return Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    if sys.platform == "darwin":
        return Path("/Applications")
    return Path("/opt")


def find_executable(root: Path) -> Path | None:
    """Find the extracted StanzaWeaver executable.

    Args:
        root: Directory containing the extracted application tree.

    Returns:
        Executable path, or None.
    """
    candidates = [
        root / "StanzaWeaver.app" / "Contents" / "MacOS" / "StanzaWeaver",
        root / "StanzaWeaver" / "StanzaWeaver.exe",
        root / "StanzaWeaver" / "StanzaWeaver",
        root / "StanzaWeaver.exe",
        root / "StanzaWeaver",
    ]
    return next((path for path in candidates if path.is_file()), None)


def _powershell_quote(value: str) -> str:
    """Quote a value for a PowerShell single-quoted string."""
    return "'" + value.replace("'", "''") + "'"


def create_start_menu_shortcut(target: Path) -> Path:
    """Create a Start Menu shortcut for the extracted application.

    Args:
        target: Directory containing the extracted application tree.

    Returns:
        Shortcut path.

    Raises:
        RuntimeError: When the executable or Start Menu directory is missing,
            or PowerShell cannot create the shortcut.
    """
    executable = find_executable(target)
    if executable is None:
        raise RuntimeError("StanzaWeaver executable was not found")
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RuntimeError("APPDATA is not set")
    shortcut = (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "StanzaWeaver"
        / "StanzaWeaver.lnk"
    )
    shortcut.parent.mkdir(parents=True, exist_ok=True)
    script = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
        + _powershell_quote(str(shortcut))
        + ");"
        + "$s.TargetPath="
        + _powershell_quote(str(executable))
        + ";"
        + "$s.WorkingDirectory="
        + _powershell_quote(str(executable.parent))
        + ";"
        + "$s.IconLocation="
        + _powershell_quote(f"{executable},0")
        + ";"
        + "$s.Save()"
    )
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        capture_output=True,
        text=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or "PowerShell failed")
    return shortcut


def register_windows_uninstall(target: Path) -> None:
    """Register StanzaWeaver in Windows Settings > Apps.

    Args:
        target: Directory containing the extracted application tree.

    Raises:
        RuntimeError: When the executable or uninstaller is missing.
    """
    winreg = cast(Any, importlib.import_module("winreg"))

    executable = find_executable(target)
    if executable is None:
        raise RuntimeError("StanzaWeaver executable was not found")
    uninstaller = executable.parent / "StanzaWeaver-Uninstaller.exe"
    if not uninstaller.is_file():
        raise RuntimeError("StanzaWeaver uninstaller was not found")
    estimated_size = 0
    for dirpath, _dirnames, filenames in os.walk(executable.parent):
        for name in filenames:
            try:
                estimated_size += (Path(dirpath) / name).stat().st_size
            except OSError:
                pass
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\StanzaWeaver"
    access = winreg.KEY_WRITE | winreg.KEY_WOW64_64KEY
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, key_path, 0, access) as key:
        for name, value in (
            ("DisplayName", "StanzaWeaver"),
            ("DisplayVersion", get_version()),
            ("Publisher", "xhdlphzr"),
            ("InstallLocation", str(executable.parent)),
            ("DisplayIcon", f"{executable},0"),
            ("UninstallString", f'"{uninstaller}"'),
            ("URLInfoAbout", "https://github.com/xhdlphzr/StanzaWeaver"),
            ("InstallDate", time.strftime("%Y%m%d")),
        ):
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(
            key,
            "EstimatedSize",
            0,
            winreg.REG_DWORD,
            max(1, estimated_size // 1024),
        )


def _macos_console_user() -> str | None:
    """Return the currently logged-in macOS console user."""
    try:
        completed = subprocess.run(
            ["stat", "-f", "%Su", "/dev/console"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    user = completed.stdout.strip()
    if completed.returncode != 0 or not user or user in {"root", "_windowserver"}:
        return None
    return user


def _macos_add_to_dock(app_bundle: Path) -> None:
    """Best-effort add an app bundle to the logged-in user's Dock."""
    user = _macos_console_user()
    if user is None:
        return
    try:
        read = subprocess.run(
            [
                "sudo",
                "-u",
                user,
                "defaults",
                "read",
                "com.apple.dock",
                "persistent-apps",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if str(app_bundle) in read.stdout:
            return
        entry = (
            "<dict><key>tile-data</key><dict><key>file-data</key><dict>"
            "<key>_CFURLString</key>"
            f"<string>file://{app_bundle}</string>"
            "<key>_CFURLStringType</key><integer>0</integer>"
            "</dict></dict></dict>"
        )
        subprocess.run(
            [
                "sudo",
                "-u",
                user,
                "defaults",
                "write",
                "com.apple.dock",
                "persistent-apps",
                "-array-add",
                entry,
            ],
            check=True,
        )
        subprocess.run(
            ["sudo", "-u", user, "killall", "Dock"],
            check=False,
        )
    except OSError, subprocess.CalledProcessError:
        return


def create_macos_app_bundle(target: Path) -> Path:
    """Create a macOS .app bundle and add it to the Dock.

    If the release already contains a native ``StanzaWeaver.app``, use it
    directly instead of creating a wrapper around the onedir build.

    Args:
        target: Directory containing the extracted application tree.

    Returns:
        Path to the created app bundle.

    Raises:
        RuntimeError: When the executable is missing.
    """
    existing = target / "StanzaWeaver.app"
    if existing.is_dir():
        _macos_add_to_dock(existing)
        return existing
    executable = find_executable(target)
    if executable is None:
        raise RuntimeError("StanzaWeaver executable was not found")
    app_bundle = target / "StanzaWeaver.app"
    contents = app_bundle / "Contents"
    macos = contents / "MacOS"
    resources = contents / "Resources"
    macos.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)

    launcher = macos / "StanzaWeaver"
    launcher.write_text(
        "#!/bin/sh\nexec " + shlex.quote(str(executable)) + ' "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    icon = resource_path("assets", "Franx.icns")
    if icon.is_file():
        shutil.copy2(icon, resources / "Franx.icns")
    with (contents / "Info.plist").open("wb") as plist_handle:
        plistlib.dump(
            {
                "CFBundleExecutable": "StanzaWeaver",
                "CFBundleIdentifier": "com.stanzaweaver.app",
                "CFBundleName": "StanzaWeaver",
                "CFBundleDisplayName": "StanzaWeaver",
                "CFBundleIconFile": "Franx.icns",
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": get_version(),
                "NSHighResolutionCapable": True,
            },
            plist_handle,
        )
    _macos_add_to_dock(app_bundle)
    return app_bundle


def _linux_desktop_user() -> tuple[int, int, Path] | None:
    """Return the desktop user for a root/pkexec install."""
    import pwd

    raw_uid = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID")
    try:
        uid = int(raw_uid) if raw_uid else int(getattr(os, "getuid", lambda: 0)())
    except ValueError:
        return None
    if uid == 0:
        return None
    try:
        entry = cast(Any, pwd).getpwuid(uid)
    except KeyError:
        return None
    return uid, entry.pw_gid, Path(entry.pw_dir)


def _desktop_quote(value: str) -> str:
    """Quote a value for a freedesktop Exec field."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _gnome_add_favorite(uid: int, gid: int, desktop_id: str) -> None:
    """Best-effort add a desktop file to GNOME Shell favorites."""
    runtime = Path(f"/run/user/{uid}")
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = str(runtime)
    env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={runtime}/bus"
    try:
        current = subprocess.run(
            ["gsettings", "get", "org.gnome.shell", "favorite-apps"],
            capture_output=True,
            text=True,
            check=False,
            user=uid,
            group=gid,
            env=env,
        )
        if current.returncode != 0:
            return
        value = current.stdout.strip()
        if desktop_id in value:
            return
        if value in {"[]", "@as []"}:
            updated = f"['{desktop_id}']"
        elif value.endswith("]"):
            updated = value[:-1] + f", '{desktop_id}']"
        else:
            return
        subprocess.run(
            ["gsettings", "set", "org.gnome.shell", "favorite-apps", updated],
            check=False,
            user=uid,
            group=gid,
            env=env,
        )
    except OSError:
        return


def create_linux_desktop_entry(target: Path) -> Path:
    """Create a freedesktop application entry for Linux.

    Args:
        target: Directory containing the extracted application tree.

    Returns:
        Path to the .desktop file.

    Raises:
        RuntimeError: When the executable or desktop user is unavailable.
    """
    executable = find_executable(target)
    if executable is None:
        raise RuntimeError("StanzaWeaver executable was not found")
    user = _linux_desktop_user()
    if user is None:
        raise RuntimeError("Cannot determine the desktop user for the launcher")
    uid, gid, home = user
    icon = executable.parent / "Franx.png"
    source_icon = resource_path("assets", "Franx.png")
    if source_icon.is_file():
        shutil.copy2(source_icon, icon)
        chown = getattr(os, "chown", None)
        if chown is not None:
            try:
                chown(icon, uid, gid)
            except OSError:
                pass
    applications = home / ".local" / "share" / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    desktop = applications / "stanzaweaver.desktop"
    desktop.write_text(
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        "Name=StanzaWeaver\n"
        "Comment=Generate and refine multilingual poetry\n"
        f"Exec={_desktop_quote(str(executable))} %U\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "Categories=Utility;Education;\n"
        "StartupNotify=true\n",
        encoding="utf-8",
    )
    desktop.chmod(0o755)
    chown = getattr(os, "chown", None)
    if chown is not None:
        try:
            chown(desktop, uid, gid)
        except OSError:
            pass
    _gnome_add_favorite(uid, gid, "stanzaweaver.desktop")
    return desktop


def integrate_platform(target: Path) -> Path:
    """Add the extracted application to the platform's launcher.

    Args:
        target: Directory containing the extracted application tree.

    Returns:
        Launcher path that was created.

    Raises:
        RuntimeError: When the platform has no supported integration.
    """
    if sys.platform == "win32":
        shortcut = create_start_menu_shortcut(target)
        register_windows_uninstall(target)
        return shortcut
    if sys.platform == "darwin":
        return create_macos_app_bundle(target)
    if sys.platform.startswith("linux"):
        return create_linux_desktop_entry(target)
    raise RuntimeError(f"Unsupported platform: {sys.platform}")


class DownloaderApp:  # pragma: no cover
    """Tkinter downloader window."""

    def __init__(self, root: tk.Tk) -> None:
        """Create the downloader UI.

        Args:
            root: Tk root window.
        """
        self.root = root
        self.root.geometry("760x500")
        self.root.minsize(640, 420)
        self.icon_image: tk.PhotoImage | None = None
        icon_path = resource_path("assets", "Franx.png")
        if icon_path.is_file():
            try:
                self.icon_image = tk.PhotoImage(file=str(icon_path))
                self.root.iconphoto(True, self.icon_image)
            except tk.TclError:
                self.icon_image = None
        self.version = get_version()
        self.platform = platform_name()
        self.lang = detect_language()
        self.release: dict[str, Any] | None = None
        self.assets: list[dict[str, Any]] = []
        self.target_dir = tk.StringVar(value=str(default_target()))
        self.status = tk.StringVar(value="")
        self.progress = tk.DoubleVar(value=0.0)
        self.messages: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.total_bytes = 0
        self.downloaded_bytes = 0
        self.token = tk.StringVar(value=os.environ.get("GITHUB_TOKEN", ""))
        self.cancel_event = threading.Event()
        self.status_key = "loading"
        self.status_args: dict[str, Any] = {}
        self._build_ui()
        self._apply_language()
        self.root.after(100, self._poll_messages)
        threading.Thread(target=self._load_release, daemon=True).start()

    def tr(self, key: str, **kwargs: Any) -> str:
        """Translate one UI key.

        Args:
            key: Translation key.
            **kwargs: Format arguments.

        Returns:
            Localized text.
        """
        language = STRINGS.get(self.lang, STRINGS["en"])
        template = language.get(key, STRINGS["en"].get(key, key))
        try:
            return template.format(**kwargs)
        except KeyError, ValueError:
            return template

    def _set_status(self, key: str, **kwargs: Any) -> None:
        """Set and remember a translated status message.

        Args:
            key: Translation key.
            **kwargs: Format arguments.
        """
        self.status_key = key
        self.status_args = kwargs
        self.status.set(self.tr(key, **kwargs))

    def _build_ui(self) -> None:
        """Build the widgets."""
        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)

        top = ttk.Frame(frame)
        top.pack(fill=tk.X)
        self.header = ttk.Label(
            top,
            text=f"StanzaWeaver Downloader {self.version}",
            font=("", 16, "bold"),
        )
        self.header.pack(side=tk.LEFT, anchor=tk.W)
        self.language_label = ttk.Label(top, text="")
        self.language_label.pack(side=tk.RIGHT, padx=(8, 4))
        self.language_combo = ttk.Combobox(
            top,
            state="readonly",
            width=10,
            values=("中文", "English"),
        )
        self.language_combo.pack(side=tk.RIGHT)
        self.language_combo.set("中文" if self.lang == "zh" else "English")
        self.language_combo.bind("<<ComboboxSelected>>", self._on_language)

        self.platform_label = ttk.Label(frame, text="")
        self.platform_label.pack(anchor=tk.W, pady=(2, 12))

        self.info_frame = ttk.LabelFrame(frame, text="", padding=10)
        self.info_frame.pack(fill=tk.X)
        self.info_label = ttk.Label(self.info_frame, text="...", justify=tk.LEFT)
        self.info_label.pack(anchor=tk.W, fill=tk.X)

        target_row = ttk.Frame(frame)
        target_row.pack(fill=tk.X, pady=(12, 0))
        self.save_label = ttk.Label(target_row, text="")
        self.save_label.pack(side=tk.LEFT)
        ttk.Entry(target_row, textvariable=self.target_dir).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=8
        )
        self.browse_button = ttk.Button(
            target_row, text="", command=self._browse_target
        )
        self.browse_button.pack(side=tk.LEFT)

        token_row = ttk.Frame(frame)
        token_row.pack(fill=tk.X, pady=(8, 0))
        self.token_label = ttk.Label(token_row, text="")
        self.token_label.pack(side=tk.LEFT)
        ttk.Entry(token_row, textvariable=self.token, show="*").pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=8
        )
        self.token_hint = ttk.Label(token_row, text="")
        self.token_hint.pack(side=tk.LEFT)

        bar = ttk.Progressbar(
            frame, variable=self.progress, maximum=100.0, mode="determinate"
        )
        bar.pack(fill=tk.X, pady=(16, 4))
        ttk.Label(frame, textvariable=self.status).pack(anchor=tk.W)

        self.buttons = ttk.Frame(frame)
        self.buttons.pack(fill=tk.X, pady=(16, 0))
        self.download_button = ttk.Button(
            self.buttons, text="", command=self._start_download
        )
        self.download_button.pack(side=tk.LEFT)
        self.open_button = ttk.Button(
            self.buttons,
            text="",
            command=self._open_folder,
            state=tk.DISABLED,
        )
        self.open_button.pack(side=tk.LEFT, padx=8)
        self.launch_button = ttk.Button(
            self.buttons,
            text="",
            command=self._launch,
            state=tk.DISABLED,
        )
        self.launch_button.pack(side=tk.LEFT)
        self.cancel_button = ttk.Button(
            self.buttons,
            text="",
            command=self._cancel_download,
            state=tk.DISABLED,
        )
        self.cancel_button.pack(side=tk.LEFT, padx=8)

        self.log = tk.Text(frame, height=6, state=tk.DISABLED, wrap=tk.WORD)
        self.log.pack(fill=tk.BOTH, expand=True, pady=(12, 0))

    def _on_language(self, _event: object = None) -> None:
        """Switch the UI language from the selector.

        Args:
            _event: Tk event (unused).
        """
        self.lang = "zh" if self.language_combo.get() == "中文" else "en"
        self._apply_language()

    def _apply_language(self) -> None:
        """Apply the selected language to all widgets."""
        self.root.title(f"{APP_TITLE} ({'中文' if self.lang == 'zh' else 'English'})")
        self.language_label.configure(text=f"{self.tr('language')}:")
        self.platform_label.configure(text=f"{self.tr('platform')}: {self.platform}")
        self.info_frame.configure(text=self.tr("release"))
        self.save_label.configure(text=f"{self.tr('save_to')}:")
        self.browse_button.configure(text=self.tr("browse"))
        self.token_label.configure(text=f"{self.tr('token')}:")
        self.token_hint.configure(text=self.tr("token_hint"))
        self.download_button.configure(text=self.tr("download"))
        self.open_button.configure(text=self.tr("open_folder"))
        self.launch_button.configure(text=self.tr("launch"))
        self.cancel_button.configure(text=self.tr("cancel"))
        self.status.set(self.tr(self.status_key, **self.status_args))
        self._update_info_text()

    def _update_info_text(self) -> None:
        """Refresh the release info panel in the current language."""
        if self.release is None:
            return
        tags = self.release.get("tag_name", self.version)
        self.info_label.configure(
            text=self.tr(
                "release_info",
                tag=tags,
                count=len(self.assets),
                size=self.total_bytes / (1024 * 1024),
                target=self.target_dir.get(),
            )
        )

    def _append_log(self, message: str) -> None:
        """Append a line to the log pane.

        Args:
            message: Text to append.
        """
        self.log.configure(state=tk.NORMAL)
        self.log.insert(tk.END, message + "\n")
        self.log.see(tk.END)
        self.log.configure(state=tk.DISABLED)

    def _browse_target(self) -> None:
        """Ask the user for an extraction directory."""
        selected = filedialog.askdirectory(initialdir=str(Path.home()))
        if selected:
            self.target_dir.set(selected)

    def _load_release(self) -> None:
        """Fetch release metadata in a background thread."""
        try:
            release = fetch_release(self.version, token=self.token.get().strip())
            assets = collect_platform_assets(release.get("assets"), self.platform)
        except Exception as e:  # noqa: BLE001 - shown in the GUI
            self.messages.put(("error", str(e)))
            return
        self.messages.put(("release", (release, assets)))

    def _poll_messages(self) -> None:
        """Drain worker messages on the Tk thread."""
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                if kind == "release":
                    self.release, self.assets = payload
                    self._show_release()
                elif kind == "error":
                    self._set_status("failed")
                    self._append_log(str(payload))
                    messagebox.showerror(APP_TITLE, f"{self.tr('error')}: {payload}")
                elif kind == "progress":
                    current, total = payload
                    self.downloaded_bytes += current
                    if total:
                        self.progress.set(
                            min(100.0, self.downloaded_bytes * 100.0 / total)
                        )
                    else:
                        self._set_status("downloading", count=len(self.assets))
                elif kind == "status":
                    if isinstance(payload, dict):
                        key = str(payload.get("key", "ready"))
                        args = payload.get("args")
                        self._set_status(
                            key, **(args if isinstance(args, dict) else {})
                        )
                        self._append_log(
                            self.tr(
                                key,
                                **(args if isinstance(args, dict) else {}),
                            )
                        )
                    else:
                        self._set_status(str(payload))
                        self._append_log(self.tr(str(payload)))
                elif kind == "done":
                    self.progress.set(100.0)
                    self._set_status("complete")
                    self._append_log(f"{self.tr('extracted')} {payload}")
                    self.open_button.configure(state=tk.NORMAL)
                    self.launch_button.configure(state=tk.NORMAL)
                    self.download_button.configure(state=tk.NORMAL)
                    self.cancel_button.configure(state=tk.DISABLED)
                    messagebox.showinfo(
                        APP_TITLE, f"{self.tr('extracted')}:\n{payload}"
                    )
                elif kind == "cancelled":
                    self._set_status("cancelled")
                    self._append_log(self.tr("cancelled"))
                    self.download_button.configure(state=tk.NORMAL)
                    self.cancel_button.configure(state=tk.DISABLED)
                elif kind == "failed":
                    self._set_status("failed")
                    self._append_log(str(payload))
                    self.download_button.configure(state=tk.NORMAL)
                    self.cancel_button.configure(state=tk.DISABLED)
                    messagebox.showerror(APP_TITLE, f"{self.tr('error')}: {payload}")
        except queue.Empty:
            pass
        self.root.after(100, self._poll_messages)

    def _show_release(self) -> None:
        """Display release and volume information."""
        if self.release is None:
            return
        self.total_bytes = sum(int(a.get("size", 0)) for a in self.assets)
        self._set_status("ready")
        self._update_info_text()
        self.download_button.configure(state=tk.NORMAL)

    def _start_download(self) -> None:
        """Start downloading and extracting in a worker thread."""
        if self.release is None or not self.assets:
            return
        target = Path(self.target_dir.get()).expanduser()
        if (
            target.exists()
            and any(target.iterdir())
            and not messagebox.askyesno(
                APP_TITLE,
                self.tr("target_not_empty", path=target),
            )
        ):
            return
        self.download_button.configure(state=tk.DISABLED)
        self.open_button.configure(state=tk.DISABLED)
        self.launch_button.configure(state=tk.DISABLED)
        self.cancel_event.clear()
        self.cancel_button.configure(state=tk.NORMAL)
        cache = target / ".download"
        self.downloaded_bytes = partial_download_bytes(self.assets, cache)
        self.progress.set(
            min(100.0, self.downloaded_bytes * 100.0 / self.total_bytes)
            if self.total_bytes
            else 0.0
        )
        threading.Thread(
            target=self._download_worker,
            args=(target,),
            daemon=True,
        ).start()

    def _download_worker(self, target: Path) -> None:
        """Download all volumes and extract them.

        Args:
            target: Extraction directory.
        """
        try:
            target.mkdir(parents=True, exist_ok=True)
            cache = target / ".download"
            cache.mkdir(parents=True, exist_ok=True)
            resume_bytes = partial_download_bytes(self.assets, cache)
            if resume_bytes:
                self.messages.put(
                    (
                        "status",
                        {
                            "key": "resuming",
                            "args": {"size": resume_bytes / (1024 * 1024)},
                        },
                    )
                )
            else:
                self.messages.put(
                    (
                        "status",
                        {"key": "downloading", "args": {"count": len(self.assets)}},
                    )
                )
            parts = download_release_assets(
                self.assets,
                cache,
                progress=lambda current, _total: self.messages.put(
                    ("progress", (current, self.total_bytes or None))
                ),
                cancel=self.cancel_event.is_set,
                token=self.token.get().strip(),
            )
            self.messages.put(("status", {"key": "verifying", "args": {}}))
            extract_release(parts, target)
            try:
                launcher = integrate_platform(target)
                self.messages.put(
                    (
                        "status",
                        {
                            "key": "integration_created",
                            "args": {"path": str(launcher)},
                        },
                    )
                )
            except Exception as e:  # noqa: BLE001 - launcher is best effort
                self.messages.put(
                    (
                        "status",
                        {
                            "key": "integration_failed",
                            "args": {"error": str(e)},
                        },
                    )
                )
            shutil.rmtree(cache, ignore_errors=True)
            self.messages.put(("done", str(target)))
        except DownloaderCancelled:
            self.messages.put(("cancelled", ""))
        except Exception as e:  # noqa: BLE001 - shown in the GUI
            self.messages.put(("failed", str(e)))

    def _cancel_download(self) -> None:
        """Request cancellation of the current download."""
        self.cancel_event.set()
        self.cancel_button.configure(state=tk.DISABLED)
        self._set_status("cancelled")

    def _open_folder(self) -> None:
        """Open the extraction directory in the platform file manager."""
        path = Path(self.target_dir.get()).expanduser()
        if not path.exists():
            return
        try:
            if sys.platform == "win32":
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as e:  # noqa: BLE001 - optional convenience
            messagebox.showerror(APP_TITLE, str(e))

    def _launch(self) -> None:
        """Launch the extracted application executable."""
        root = Path(self.target_dir.get()).expanduser()
        executable = find_executable(root)
        if executable is None:
            messagebox.showerror(APP_TITLE, "Could not find StanzaWeaver executable")
            return
        try:
            subprocess.Popen([str(executable)])
        except Exception as e:  # noqa: BLE001 - optional convenience
            messagebox.showerror(APP_TITLE, str(e))


def main() -> None:  # pragma: no cover
    """Require elevation and run the downloader GUI."""
    ensure_admin()
    root = tk.Tk()
    DownloaderApp(root)
    root.mainloop()


if __name__ == "__main__":  # pragma: no cover
    main()
