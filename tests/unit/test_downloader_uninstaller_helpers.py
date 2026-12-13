# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for downloader and uninstaller helper logic.

The Tk windows themselves are covered by smoke builds; these tests exercise the
platform integration, path, privilege and deletion helpers.
"""

# mypy: disable-error-code="attr-defined,arg-type,func-returns-value"
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import pytest

import downloader.main as dl
import uninstaller.main as ul


class _FakeWinreg:
    HKEY_LOCAL_MACHINE = 1
    HKEY_CURRENT_USER = 2
    KEY_WOW64_64KEY = 4
    KEY_WOW64_32KEY = 8
    KEY_WRITE = 16
    REG_SZ = 1
    REG_DWORD = 2

    def __init__(self) -> None:
        self.values: list[tuple[Any, ...]] = []

    def CreateKeyEx(self, *_args: Any) -> Any:
        class _Key:
            def __enter__(self) -> Self:
                return self

            def __exit__(self, *args: object) -> None:
                return None

        return _Key()

    def SetValueEx(self, *args: Any) -> None:
        self.values.append(args)

    def DeleteKeyEx(self, *_args: Any) -> None:
        return None


def test_resource_path_detect_language_and_targets(monkeypatch: Any) -> None:
    """Resource paths, language detection and per-platform defaults work."""
    assert dl.resource_path("assets", "x").name == "x"
    monkeypatch.setenv("STANZAWEAVER_LANG", "zh")
    assert dl.detect_language() == "zh"
    monkeypatch.setenv("STANZAWEAVER_LANG", "en")
    assert dl.detect_language() == "en"
    monkeypatch.delenv("STANZAWEAVER_LANG", raising=False)
    monkeypatch.setattr(dl.locale, "getlocale", lambda: ("zh_CN", "UTF-8"))
    assert dl.detect_language() == "zh"
    monkeypatch.setattr(dl.locale, "getlocale", lambda: (None, None))
    assert dl.detect_language() == "en"
    monkeypatch.setattr(dl.sys, "platform", "win32")
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
    assert dl.default_target() == Path(r"C:\Program Files")
    monkeypatch.setattr(dl.sys, "platform", "darwin")
    assert dl.default_target() == Path("/Applications")
    monkeypatch.setattr(dl.sys, "platform", "linux")
    assert dl.default_target() == Path("/opt")


def test_admin_and_command_paths(monkeypatch: Any) -> None:
    """Admin checks and command construction cover frozen/source modes."""
    fake_ctypes = SimpleNamespace(
        windll=SimpleNamespace(
            shell32=SimpleNamespace(
                IsUserAnAdmin=lambda: True,
                ShellExecuteW=lambda *_args: 33,
            )
        )
    )
    monkeypatch.setattr(dl, "ctypes", fake_ctypes)
    monkeypatch.setattr(dl.sys, "platform", "win32")
    assert dl.is_admin()
    monkeypatch.setattr(dl.sys, "frozen", True, raising=False)
    monkeypatch.setattr(dl.sys, "executable", "exe")
    monkeypatch.setattr(dl.sys, "argv", ["exe", "--x"])
    assert dl._command() == ["exe", "--x"]
    monkeypatch.delattr(dl.sys, "frozen", raising=False)
    assert dl._command()[1].endswith("main.py")
    monkeypatch.setattr(dl, "is_admin", lambda: False)
    monkeypatch.setattr(dl, "_relaunch_elevated", lambda: True)
    with pytest.raises(SystemExit):
        dl.ensure_admin()
    monkeypatch.setattr(dl, "_relaunch_elevated", lambda: False)
    monkeypatch.setattr(dl, "_show_admin_error", lambda: None)
    monkeypatch.setattr(dl, "is_admin", lambda: False)
    with pytest.raises(SystemExit):
        dl.ensure_admin()
    monkeypatch.setattr(dl, "is_admin", lambda: True)
    dl.ensure_admin()


def test_admin_elevation_branches(monkeypatch: Any) -> None:
    """Windows/macOS/Linux elevation paths are exercised with fakes."""
    calls: list[Any] = []
    fake_ctypes = SimpleNamespace(
        windll=SimpleNamespace(shell32=SimpleNamespace(ShellExecuteW=lambda *a: 33))
    )
    monkeypatch.setattr(dl, "ctypes", fake_ctypes)
    monkeypatch.setattr(dl.sys, "platform", "win32")
    monkeypatch.setattr(dl.sys, "frozen", True, raising=False)
    monkeypatch.setattr(dl.sys, "executable", "exe")
    monkeypatch.setattr(dl.sys, "argv", ["exe"])
    assert dl._relaunch_elevated()
    monkeypatch.setattr(dl.sys, "platform", "darwin")
    monkeypatch.setattr(
        dl.subprocess, "Popen", lambda args, **kwargs: calls.append(args)
    )
    assert dl._relaunch_elevated()
    monkeypatch.setattr(dl.sys, "platform", "linux")
    monkeypatch.setattr(dl.shutil, "which", lambda name: "/pkexec")
    assert dl._relaunch_elevated()
    monkeypatch.setattr(dl.shutil, "which", lambda name: None)
    assert not dl._relaunch_elevated()


def test_find_executable_and_quoting(tmp_path: Path) -> None:
    """Executable lookup supports both archive layouts."""
    assert dl.find_executable(tmp_path) is None
    nested = tmp_path / "StanzaWeaver"
    nested.mkdir()
    exe = nested / "StanzaWeaver.exe"
    exe.write_text("x")
    assert dl.find_executable(tmp_path) == exe
    assert dl._powershell_quote("a'b") == "'a''b'"


def test_start_menu_shortcut(monkeypatch: Any, tmp_path: Path) -> None:
    """Shortcut creation reports missing paths and PowerShell failures."""
    target = tmp_path
    (target / "StanzaWeaver").mkdir()
    (target / "StanzaWeaver" / "StanzaWeaver.exe").write_text("x")
    monkeypatch.delenv("APPDATA", raising=False)
    with pytest.raises(RuntimeError):
        dl.create_start_menu_shortcut(target)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    completed = SimpleNamespace(returncode=0, stderr="")
    monkeypatch.setattr(dl.subprocess, "run", lambda *a, **k: completed)
    shortcut = dl.create_start_menu_shortcut(target)
    assert shortcut.name == "StanzaWeaver.lnk"
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stderr="bad"),
    )
    with pytest.raises(RuntimeError):
        dl.create_start_menu_shortcut(target)


def test_register_windows_uninstall(monkeypatch: Any, tmp_path: Path) -> None:
    """The Windows uninstall registry entry is written with expected values."""
    target = tmp_path
    app = target / "StanzaWeaver"
    app.mkdir()
    (app / "StanzaWeaver.exe").write_text("x")
    (app / "StanzaWeaver-Uninstaller.exe").write_text("u")
    fake = _FakeWinreg()
    monkeypatch.setattr(
        dl.importlib, "import_module", lambda name: fake if name == "winreg" else None
    )
    dl.register_windows_uninstall(target)
    assert any(value[1] == "DisplayName" for value in fake.values)


def test_macos_helpers(monkeypatch: Any, tmp_path: Path) -> None:
    """Apple app bundle creation and Dock attempts are exercised."""
    target = tmp_path
    app = target / "StanzaWeaver"
    app.mkdir()
    (app / "StanzaWeaver").write_text("x")
    assert dl._macos_console_user() is None
    monkeypatch.setattr(dl, "_macos_console_user", lambda: "user")
    monkeypatch.setattr(
        dl.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="", returncode=0)
    )
    dl._macos_add_to_dock(target / "StanzaWeaver.app")
    monkeypatch.setattr(dl, "_macos_add_to_dock", lambda _bundle: None)
    existing = target / "StanzaWeaver.app"
    existing.mkdir()
    assert dl.create_macos_app_bundle(target) == existing
    existing.rmdir()
    bundle = dl.create_macos_app_bundle(target)
    assert (bundle / "Contents" / "Info.plist").exists()


def test_linux_helpers(monkeypatch: Any, tmp_path: Path) -> None:
    """Linux desktop entries and GNOME favorite handling are exercised."""
    target = tmp_path
    app = target / "StanzaWeaver"
    app.mkdir()
    (app / "StanzaWeaver").write_text("x")
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(
            getpwuid=lambda uid: SimpleNamespace(pw_dir=str(tmp_path), pw_gid=1)
        ),
    )
    monkeypatch.setenv("PKEXEC_UID", "1000")
    assert dl._linux_desktop_user() == (1000, 1, tmp_path)
    monkeypatch.setattr(dl, "_gnome_add_favorite", lambda *a: None)
    desktop = dl.create_linux_desktop_entry(target)
    assert desktop.name == "stanzaweaver.desktop"
    assert dl._desktop_quote('a"b') == '"a\\"b"'


def test_integrate_platform(monkeypatch: Any, tmp_path: Path) -> None:
    """Platform dispatch selects each integration helper."""
    monkeypatch.setattr(dl.sys, "platform", "win32")
    monkeypatch.setattr(dl, "create_start_menu_shortcut", lambda _t: tmp_path / "w")
    monkeypatch.setattr(dl, "register_windows_uninstall", lambda _t: None)
    assert dl.integrate_platform(tmp_path) == tmp_path / "w"
    monkeypatch.setattr(dl.sys, "platform", "darwin")
    monkeypatch.setattr(dl, "create_macos_app_bundle", lambda _t: tmp_path / "m")
    assert dl.integrate_platform(tmp_path) == tmp_path / "m"
    monkeypatch.setattr(dl.sys, "platform", "linux")
    monkeypatch.setattr(dl, "create_linux_desktop_entry", lambda _t: tmp_path / "l")
    assert dl.integrate_platform(tmp_path) == tmp_path / "l"
    monkeypatch.setattr(dl.sys, "platform", "freebsd")
    with pytest.raises(RuntimeError):
        dl.integrate_platform(tmp_path)


def test_uninstaller_path_helpers(monkeypatch: Any, tmp_path: Path) -> None:
    """Uninstaller shortcut/desktop/winreg helpers cover platform variants."""
    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert ul._shortcut_paths()
    fake = _FakeWinreg()
    monkeypatch.setattr(
        ul.importlib, "import_module", lambda name: fake if name == "winreg" else None
    )
    assert ul._remove_windows_uninstall_entry() == []
    monkeypatch.setattr(ul.sys, "platform", "darwin")
    root = tmp_path / "StanzaWeaver"
    root.mkdir()
    assert ul._remove_shortcuts(root) == []
    monkeypatch.setattr(ul.sys, "platform", "linux")
    monkeypatch.setattr(ul, "_linux_desktop_file", lambda: tmp_path / "x.desktop")
    assert ul._remove_shortcuts(root) == []


def test_uninstaller_delete_helpers(monkeypatch: Any, tmp_path: Path) -> None:
    """Delete/wait/root helper branches are exercised with temp files."""
    root = tmp_path / "StanzaWeaver"
    root.mkdir()
    (root / "a").write_text("a")
    seen: list[tuple[int, int]] = []
    assert ul._delete_contents(root, lambda d, t: seen.append((d, t))) == []
    assert seen
    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(
        ul,
        "ctypes",
        SimpleNamespace(
            windll=SimpleNamespace(
                kernel32=SimpleNamespace(
                    OpenProcess=lambda *a: None,
                    WaitForSingleObject=lambda *a: 0,
                    CloseHandle=lambda *a: None,
                )
            )
        ),
    )
    ul._wait_for_processes([1, 2])
    empty = tmp_path / "Empty"
    empty.mkdir()
    assert ul._remove_root(empty) == []
    assert ul._parse_wait_pids(["--wait-pids", "1,2"]) == [1, 2]
    assert ul._parse_wait_pids(["--wait-pids"]) == []
    assert ul._parse_wait_pids(["x"]) == []


def test_downloader_more_edges(monkeypatch: Any, tmp_path: Path) -> None:
    """Additional platform/error branches in downloader helpers."""
    monkeypatch.setattr(
        dl.locale,
        "getlocale",
        lambda: (_ for _ in ()).throw(ValueError("x")),
    )
    assert dl.detect_language() == "en"

    monkeypatch.setattr(dl.sys, "platform", "linux")
    monkeypatch.setattr(dl.os, "geteuid", lambda: 1, raising=False)
    assert not dl.is_admin()
    monkeypatch.setattr(dl.os, "geteuid", lambda: 0, raising=False)
    assert dl.is_admin()

    calls: list[Any] = []
    monkeypatch.setattr(dl.sys, "platform", "win32")
    monkeypatch.setattr(
        dl,
        "ctypes",
        SimpleNamespace(
            windll=SimpleNamespace(
                user32=SimpleNamespace(MessageBoxW=lambda *a: calls.append(a))
            )
        ),
    )
    dl._show_admin_error()
    monkeypatch.setattr(dl.sys, "platform", "darwin")
    monkeypatch.setattr(dl.subprocess, "Popen", lambda a: calls.append(a))
    dl._show_admin_error()
    monkeypatch.setattr(dl.sys, "platform", "linux")
    dl._show_admin_error()

    monkeypatch.setattr(dl, "find_executable", lambda _t: None)
    with pytest.raises(RuntimeError):
        dl.create_start_menu_shortcut(tmp_path)
    with pytest.raises(RuntimeError):
        dl.create_linux_desktop_entry(tmp_path)
    with pytest.raises(RuntimeError):
        dl.create_macos_app_bundle(tmp_path)


def test_more_downloader_integrations(monkeypatch: Any, tmp_path: Path) -> None:
    """macOS/Linux launcher edge branches."""
    monkeypatch.setattr(dl.sys, "platform", "darwin")
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(OSError("x")),
    )
    assert dl._macos_console_user() is None
    monkeypatch.setattr(dl, "_macos_console_user", lambda: "user")
    monkeypatch.setattr(dl, "_macos_add_to_dock", lambda _b: None)
    app = tmp_path / "StanzaWeaver"
    app.mkdir()
    (app / "StanzaWeaver").write_text("x")
    monkeypatch.setattr(dl, "resource_path", lambda *a: tmp_path / "missing")
    bundle = dl.create_macos_app_bundle(tmp_path)
    assert bundle.exists()

    monkeypatch.setattr(dl, "_linux_desktop_user", lambda: None)
    with pytest.raises(RuntimeError):
        dl.create_linux_desktop_entry(tmp_path)
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(getpwuid=lambda _u: (_ for _ in ()).throw(KeyError("x"))),
    )
    monkeypatch.setenv("PKEXEC_UID", "1000")
    assert dl._linux_desktop_user() is None
    monkeypatch.setenv("PKEXEC_UID", "bad")
    assert dl._linux_desktop_user() is None
    monkeypatch.setenv("PKEXEC_UID", "0")
    assert dl._linux_desktop_user() is None


def test_gnome_favorite_branches(monkeypatch: Any) -> None:
    """GNOME favorite updates handle missing/empty/invalid values."""

    def fake_run(args: list[str], **_kwargs: Any) -> Any:
        if args[1] == "get":
            return SimpleNamespace(returncode=0, stdout="['a.desktop']")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(dl.subprocess, "run", fake_run)
    dl._gnome_add_favorite(1000, 1000, "stanzaweaver.desktop")
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=0, stdout="[]"),
    )
    dl._gnome_add_favorite(1000, 1000, "stanzaweaver.desktop")
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=1, stdout=""),
    )
    dl._gnome_add_favorite(1000, 1000, "stanzaweaver.desktop")
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *_a, **_k: SimpleNamespace(returncode=0, stdout="bad"),
    )
    dl._gnome_add_favorite(1000, 1000, "stanzaweaver.desktop")
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("x")),
    )
    dl._gnome_add_favorite(1000, 1000, "stanzaweaver.desktop")


def test_uninstaller_more_edges(monkeypatch: Any, tmp_path: Path) -> None:
    """Uninstaller privilege/launcher/error branches."""
    monkeypatch.setattr(ul.sys, "platform", "linux")
    monkeypatch.setattr(ul.os, "geteuid", lambda: 1, raising=False)
    assert not ul.is_admin()
    monkeypatch.setattr(ul.os, "geteuid", lambda: 0, raising=False)
    assert ul.is_admin()
    monkeypatch.setattr(ul, "is_admin", lambda: False)
    monkeypatch.setattr(ul, "_relaunch_elevated", lambda: True)
    with pytest.raises(SystemExit):
        ul.ensure_admin()
    monkeypatch.setattr(ul, "_relaunch_elevated", lambda: False)
    monkeypatch.setattr(ul.messagebox, "showerror", lambda *a: None)
    with pytest.raises(SystemExit):
        ul.ensure_admin()
    monkeypatch.setattr(ul, "is_admin", lambda: True)
    ul.ensure_admin()

    monkeypatch.delenv("APPDATA", raising=False)
    assert ul._shortcut_paths() == []
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(getpwuid=lambda _u: SimpleNamespace(pw_dir=str(tmp_path))),
    )
    assert ul._linux_desktop_file() is not None
    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(
        ul,
        "importlib",
        SimpleNamespace(import_module=lambda _n: (_ for _ in ()).throw(ImportError())),
    )
    assert ul._remove_windows_uninstall_entry() == []
    monkeypatch.setattr(ul, "_shortcut_paths", lambda: [tmp_path / "x.lnk"])
    monkeypatch.setattr(ul, "_remove_windows_uninstall_entry", lambda: ["err"])
    assert ul._remove_shortcuts(tmp_path) == ["err"]
    monkeypatch.setattr(ul.sys, "platform", "darwin")
    monkeypatch.setattr(
        ul.shutil, "rmtree", lambda *a, **k: (_ for _ in ()).throw(OSError("x"))
    )
    assert ul._remove_shortcuts(tmp_path)


def test_uninstaller_delete_edges(monkeypatch: Any, tmp_path: Path) -> None:
    """Uninstaller deletion failure and wait branches."""
    missing = tmp_path / "missing"
    assert ul._retry_remove_file(missing) is None
    locked = tmp_path / "locked"
    locked.write_text("x")
    monkeypatch.setattr(
        Path,
        "unlink",
        lambda self, missing_ok=False: (_ for _ in ()).throw(OSError("lock")),
    )
    with pytest.raises(OSError):
        ul._retry_remove_file(locked)

    root = tmp_path / "root"
    root.mkdir()
    sub = root / "sub"
    sub.mkdir()
    (sub / "f").write_text("x")
    monkeypatch.setattr(
        ul, "_retry_remove_file", lambda path: (_ for _ in ()).throw(OSError("x"))
    )
    errors = ul._delete_contents(root, lambda *a: None)
    assert errors

    monkeypatch.setattr(ul.sys, "platform", "win32")

    class _K:
        def OpenProcess(self, *a: Any) -> int:
            return 1

        def WaitForSingleObject(self, *a: Any) -> int:
            return 0

        def CloseHandle(self, *a: Any) -> None:
            return None

    monkeypatch.setattr(
        ul, "ctypes", SimpleNamespace(windll=SimpleNamespace(kernel32=_K()))
    )
    ul._wait_for_processes([0, -1, ul.os.getpid(), 999])
    monkeypatch.setattr(ul, "_remove_root", lambda _r: ["err"])
    assert ul._remove_root is not None
    monkeypatch.setattr(ul.sys, "platform", "darwin")
    ul._wait_for_processes([1])


def test_downloader_final_branches(monkeypatch: Any, tmp_path: Path) -> None:
    """Cover remaining downloader error and integration branches."""

    # Windows admin probe exception.
    class _Boom:
        def __getattr__(self, name: str) -> Any:
            raise RuntimeError("x")

    monkeypatch.setattr(dl.sys, "platform", "win32")
    monkeypatch.setattr(dl, "ctypes", SimpleNamespace(windll=_Boom()))
    assert not dl.is_admin()

    # Registry errors when executable/uninstaller are missing.
    monkeypatch.setattr(dl.importlib, "import_module", lambda _n: _FakeWinreg())
    app = tmp_path / "StanzaWeaver"
    app.mkdir()
    with pytest.raises(RuntimeError):
        dl.register_windows_uninstall(tmp_path)
    (app / "StanzaWeaver.exe").write_text("x")
    with pytest.raises(RuntimeError):
        dl.register_windows_uninstall(tmp_path)

    # macOS console user edge values.
    monkeypatch.setattr(dl.sys, "platform", "darwin")
    monkeypatch.setattr(
        dl.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="")
    )
    assert dl._macos_console_user() is None
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="root"),
    )
    assert dl._macos_console_user() is None

    # Existing Dock entry and subprocess failure.
    monkeypatch.setattr(dl, "_macos_console_user", lambda: "user")
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=str(tmp_path)),
    )
    dl._macos_add_to_dock(tmp_path)
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *a, **k: (_ for _ in ()).throw(OSError("x")),
    )
    dl._macos_add_to_dock(tmp_path)

    # Linux user errors and icon/chown branches.
    monkeypatch.setattr(dl.sys, "platform", "linux")
    monkeypatch.setenv("PKEXEC_UID", "1000")
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(getpwuid=lambda _u: (_ for _ in ()).throw(KeyError("x"))),
    )
    assert dl._linux_desktop_user() is None
    monkeypatch.setenv("PKEXEC_UID", "bad")
    assert dl._linux_desktop_user() is None
    monkeypatch.setenv("PKEXEC_UID", "0")
    assert dl._linux_desktop_user() is None
    monkeypatch.setenv("PKEXEC_UID", "1000")
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(
            getpwuid=lambda _u: SimpleNamespace(pw_dir=str(tmp_path), pw_gid=1)
        ),
    )
    monkeypatch.setattr(dl, "_gnome_add_favorite", lambda *a: None)
    exe = tmp_path / "StanzaWeaver"
    exe.mkdir(exist_ok=True)
    (exe / "StanzaWeaver").write_text("x")
    monkeypatch.setattr(dl, "resource_path", lambda *_a: tmp_path / "missing")
    dl.create_linux_desktop_entry(tmp_path)

    # GNOME branches.
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout="['stanzaweaver.desktop']"
        ),
    )
    dl._gnome_add_favorite(1000, 1000, "stanzaweaver.desktop")


def test_uninstaller_final_branches(monkeypatch: Any, tmp_path: Path) -> None:
    """Cover remaining uninstaller helper branches."""
    monkeypatch.setattr(ul.sys, "platform", "win32")

    class _Boom:
        def __getattr__(self, name: str) -> Any:
            raise RuntimeError("x")

    monkeypatch.setattr(ul, "ctypes", SimpleNamespace(windll=_Boom()))
    assert not ul.is_admin()
    monkeypatch.setattr(ul.sys, "platform", "linux")
    monkeypatch.setattr(ul.os, "geteuid", lambda: 0, raising=False)
    assert ul.is_admin()

    monkeypatch.setattr(ul.sys, "frozen", True, raising=False)
    assert ul._command()
    monkeypatch.delattr(ul.sys, "frozen", raising=False)
    assert ul._command()

    fake_ctypes = SimpleNamespace(
        windll=SimpleNamespace(shell32=SimpleNamespace(ShellExecuteW=lambda *a: 33))
    )
    monkeypatch.setattr(ul, "ctypes", fake_ctypes)
    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(ul, "_command", lambda: ["exe"])
    assert ul._relaunch_elevated()
    monkeypatch.setattr(ul.sys, "platform", "darwin")
    monkeypatch.setattr(ul.subprocess, "Popen", lambda a: None)
    assert ul._relaunch_elevated()
    monkeypatch.setattr(ul.sys, "platform", "linux")
    monkeypatch.setattr(ul.shutil, "which", lambda _n: "/pkexec")
    assert ul._relaunch_elevated()
    monkeypatch.setattr(ul.shutil, "which", lambda _n: None)
    assert not ul._relaunch_elevated()

    monkeypatch.setattr(ul, "resource_path", lambda *_a: tmp_path / "missing")
    assert ul._set_icon(SimpleNamespace()) is None

    class _Tk:
        class TclError(Exception):
            pass

    (tmp_path / "missing").write_text("x")
    monkeypatch.setattr(ul, "resource_path", lambda *_a: tmp_path / "missing")
    monkeypatch.setattr(ul.tk, "PhotoImage", lambda **_k: object())
    assert ul._set_icon(SimpleNamespace(iconphoto=lambda *a: None)) is not None
    monkeypatch.setattr(
        ul.tk,
        "PhotoImage",
        lambda **_k: (_ for _ in ()).throw(ul.tk.TclError("x")),
    )
    assert ul._set_icon(SimpleNamespace(iconphoto=lambda *a: None)) is None

    # Registry error variants.
    class _W:
        HKEY_LOCAL_MACHINE = 1
        HKEY_CURRENT_USER = 2
        KEY_WOW64_64KEY = 4
        KEY_WOW64_32KEY = 8

        def DeleteKeyEx(self, *_a: Any) -> None:
            raise OSError("x")

    monkeypatch.setattr(ul, "importlib", SimpleNamespace(import_module=lambda _n: _W()))
    assert ul._remove_windows_uninstall_entry()

    # Linux desktop invalid IDs.
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(getpwuid=lambda _u: (_ for _ in ()).throw(KeyError("x"))),
    )
    monkeypatch.setenv("PKEXEC_UID", "1000")
    assert ul._linux_desktop_file() is None
    monkeypatch.setenv("PKEXEC_UID", "bad")
    assert ul._linux_desktop_file() is None

    # File/dir deletion branches.
    missing = tmp_path / "missing"
    assert ul._retry_remove_file(missing) is None
    d = tmp_path / "d"
    d.mkdir()
    (d / "f").write_text("x")
    monkeypatch.setattr(ul, "_retry_remove_file", lambda _p: None)
    ul._delete_contents(d, lambda *a: None)

    # Shortcut removal failures.
    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(
        ul,
        "_shortcut_paths",
        lambda: [tmp_path / "x.lnk", tmp_path / "StanzaWeaver" / "y.lnk"],
    )
    monkeypatch.setattr(ul, "_remove_windows_uninstall_entry", list)
    monkeypatch.setattr(
        Path,
        "unlink",
        lambda self, missing_ok=False: (_ for _ in ()).throw(OSError("x")),
    )
    assert ul._remove_shortcuts(tmp_path)
    monkeypatch.setattr(ul.sys, "platform", "darwin")
    monkeypatch.setattr(
        ul.shutil, "rmtree", lambda *a, **k: (_ for _ in ()).throw(OSError("x"))
    )
    assert ul._remove_shortcuts(tmp_path)

    # Wait/root helper branches.
    class _K:
        def OpenProcess(self, *_a: Any) -> int:
            return 1

        def WaitForSingleObject(self, *_a: Any) -> int:
            return 0

        def CloseHandle(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(
        ul, "ctypes", SimpleNamespace(windll=SimpleNamespace(kernel32=_K()))
    )
    ul._wait_for_processes([1], timeout_seconds=0)
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setattr(Path, "rmdir", lambda self: (_ for _ in ()).throw(OSError("x")))
    assert ul._remove_root(root)

    # Parse and relaunch branches.
    assert ul._parse_wait_pids(["--wait-pids", "1,x,2"]) == [1, 2]
    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(ul.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ul.os, "getpid", lambda: 1)
    monkeypatch.setattr(ul.os, "getppid", lambda: 2)
    monkeypatch.setattr(ul.tempfile, "mkdtemp", lambda **k: str(tmp_path))
    monkeypatch.setattr(ul.shutil, "copy2", lambda *a: None)
    monkeypatch.setattr(ul.subprocess, "Popen", lambda *a, **k: None)
    ul._copy_and_relaunch(root)
    monkeypatch.setattr(
        ul, "_UninstallWindow", lambda root, pids: SimpleNamespace(run=lambda: None)
    )
    ul._run_delete_mode(root, [])


def test_downloader_last_missing(monkeypatch: Any, tmp_path: Path) -> None:
    """Cover remaining downloader launcher branches."""
    monkeypatch.setattr(ul.sys, "platform", "darwin")  # noop; keep imports symmetric
    monkeypatch.setattr(dl.sys, "platform", "darwin")
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="user\n"),
    )
    assert dl._macos_console_user() == "user"
    monkeypatch.setattr(dl, "_macos_console_user", lambda: None)
    dl._macos_add_to_dock(tmp_path)

    # GNOME already-favorite branch.
    monkeypatch.setattr(
        dl.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout="['stanzaweaver.desktop']"
        ),
    )
    dl._gnome_add_favorite(1, 1, "stanzaweaver.desktop")

    # Registry stat failure branch.
    app = tmp_path / "StanzaWeaver"
    app.mkdir(exist_ok=True)
    (app / "StanzaWeaver.exe").write_text("x")
    (app / "StanzaWeaver-Uninstaller.exe").write_text("x")
    fake = _FakeWinreg()
    monkeypatch.setattr(dl.importlib, "import_module", lambda _n: fake)
    original_stat = Path.stat
    calls = {"n": 0}

    def bad_stat(self: Path, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("x")
        return original_stat(self, **kwargs)

    monkeypatch.setattr(Path, "stat", bad_stat)
    dl.register_windows_uninstall(tmp_path)

    # chown failure branches on Linux.
    monkeypatch.setattr(dl.sys, "platform", "linux")
    monkeypatch.setenv("PKEXEC_UID", "1000")
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(
            getpwuid=lambda _u: SimpleNamespace(pw_dir=str(tmp_path), pw_gid=1)
        ),
    )
    monkeypatch.setattr(dl, "_gnome_add_favorite", lambda *a: None)
    (app / "StanzaWeaver").write_text("x")
    monkeypatch.setattr(
        dl.os, "chown", lambda *_a: (_ for _ in ()).throw(OSError("x")), raising=False
    )
    dl.create_linux_desktop_entry(tmp_path)
    monkeypatch.setattr(dl.os, "chown", None, raising=False)
    dl.create_linux_desktop_entry(tmp_path)


def test_uninstaller_last_missing(monkeypatch: Any, tmp_path: Path) -> None:
    """Cover remaining uninstaller helper branches."""
    assert ul.resource_path("x").name == "x"

    class _W:
        HKEY_LOCAL_MACHINE = 1
        HKEY_CURRENT_USER = 2
        KEY_WOW64_64KEY = 4
        KEY_WOW64_32KEY = 8

        def DeleteKeyEx(self, *_a: Any) -> None:
            raise FileNotFoundError()

    monkeypatch.setattr(ul, "importlib", SimpleNamespace(import_module=lambda _n: _W()))
    assert ul._remove_windows_uninstall_entry() == []

    # Linux desktop unlink failure.
    monkeypatch.setattr(ul.sys, "platform", "linux")
    monkeypatch.setattr(ul, "_linux_desktop_file", lambda: tmp_path / "x.desktop")
    monkeypatch.setattr(
        Path,
        "unlink",
        lambda self, missing_ok=False: (_ for _ in ()).throw(OSError("x")),
    )
    assert ul._remove_shortcuts(tmp_path)

    # retry chmod failure and deleted file branch.
    target = tmp_path / "x"
    target.write_text("x")

    def bad_unlink(self: Path, missing_ok: bool = False) -> None:
        raise OSError("x")

    monkeypatch.setattr(Path, "unlink", bad_unlink)
    monkeypatch.setattr(ul.os, "chmod", lambda *_a: (_ for _ in ()).throw(OSError("x")))
    with pytest.raises(OSError):
        ul._retry_remove_file(target)

    # wait timeout / missing root.
    monkeypatch.setattr(ul.sys, "platform", "win32")

    class _K0:
        def OpenProcess(self, *_a: Any) -> int:
            return 0

        def WaitForSingleObject(self, *_a: Any) -> int:
            return 0

        def CloseHandle(self, *_a: Any) -> None:
            return None

    monkeypatch.setattr(
        ul, "ctypes", SimpleNamespace(windll=SimpleNamespace(kernel32=_K0()))
    )
    ul._wait_for_processes([1], timeout_seconds=0)
    assert ul._remove_root(tmp_path / "missing") == []

    # Unix chmod in copy+relaunch and pids branches.
    monkeypatch.setattr(ul.sys, "platform", "linux")
    monkeypatch.setattr(ul.tempfile, "mkdtemp", lambda **k: str(tmp_path))
    monkeypatch.setattr(ul.shutil, "copy2", lambda *a: None)
    monkeypatch.setattr(ul.os, "chmod", lambda *_a, **_k: None)
    monkeypatch.setattr(ul.subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(ul.sys, "frozen", True, raising=False)
    ul._copy_and_relaunch(tmp_path)


def test_uninstaller_very_last(monkeypatch: Any, tmp_path: Path) -> None:
    """Cover missing Linux/file-race branches."""
    monkeypatch.setattr(ul.sys, "platform", "linux")
    monkeypatch.setattr(ul, "_linux_desktop_file", lambda: None)
    assert ul._remove_shortcuts(tmp_path) == []

    root = tmp_path / "root"
    root.mkdir()
    f = root / "f"
    f.write_text("x")
    monkeypatch.setattr(
        Path,
        "unlink",
        lambda self, missing_ok=False: (_ for _ in ()).throw(FileNotFoundError()),
    )
    assert ul._delete_contents(root, lambda *a: None) == []

    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(ul.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ul.os, "getpid", lambda: 0)
    monkeypatch.setattr(ul.os, "getppid", lambda: 0)
    monkeypatch.setattr(ul.tempfile, "mkdtemp", lambda **k: str(tmp_path))
    monkeypatch.setattr(ul.shutil, "copy2", lambda *a: None)
    monkeypatch.setattr(ul.subprocess, "Popen", lambda *a, **k: None)
    ul._copy_and_relaunch(root)
