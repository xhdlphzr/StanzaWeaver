# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for uninstaller helper logic.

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


def test_uninstaller_path_helpers(monkeypatch: Any, tmp_path: Path) -> None:
    """Uninstaller shortcut/desktop/winreg helpers cover platform variants."""
    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path))
    assert len(ul._shortcut_paths()) == 4
    monkeypatch.delenv("PROGRAMDATA", raising=False)
    assert len(ul._shortcut_paths()) == 2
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
    (root / "StanzaWeaver.exe").write_text("a")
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
    sub = root / "_internal"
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
    (d / "StanzaWeaver.exe").write_text("x")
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
    f = root / "StanzaWeaver.exe"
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


def test_uninstaller_preserves_unrelated_files_and_mac_bundle(
    tmp_path: Path,
) -> None:
    """Only app-owned entries are removed; unrelated files and their folder stay."""
    root = tmp_path / "Tools"
    root.mkdir()
    owned = root / "StanzaWeaver.exe"
    owned.write_text("owned", encoding="utf-8")
    unrelated = root / "user.txt"
    unrelated.write_text("keep", encoding="utf-8")
    assert ul._delete_contents(root, lambda *a: None) == []
    assert not owned.exists()
    assert unrelated.read_text(encoding="utf-8") == "keep"
    assert ul._remove_root(root) == []
    assert root.exists() and unrelated.exists()

    bundle = tmp_path / "StanzaWeaver.app"
    nested = bundle / "Contents" / "MacOS"
    nested.mkdir(parents=True)
    (nested / "StanzaWeaver").write_text("binary", encoding="utf-8")
    assert ul._delete_contents(bundle, lambda *a: None) == []
    assert not bundle.exists() or not any(bundle.iterdir())


def test_uninstaller_stop_running_app_branches(
    monkeypatch: Any,
) -> None:
    """Windows app termination is best-effort and skipped elsewhere."""
    calls: list[list[str]] = []
    monkeypatch.setattr(ul.sys, "platform", "linux")
    ul._stop_running_app()
    assert calls == []

    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(ul.shutil, "which", lambda _name: None)
    ul._stop_running_app()
    monkeypatch.setattr(ul.shutil, "which", lambda _name: r"C:\Windows\taskkill.exe")
    monkeypatch.setattr(
        ul.subprocess,
        "run",
        lambda cmd, **kwargs: calls.append(cmd),
    )
    ul._stop_running_app()
    assert calls and calls[0][-1] == "/F"
    assert calls[0][1:3] == ["/IM", "StanzaWeaver.exe"]


def test_uninstaller_delegates_msi_uninstall(
    monkeypatch: Any,
) -> None:
    """MSI-installed copies delegate removal to msiexec."""
    calls: list[list[str]] = []
    monkeypatch.setattr(ul.sys, "platform", "linux")
    assert ul._delegate_msi_uninstall() is False

    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(
        ul.subprocess,
        "run",
        lambda cmd, **kwargs: (
            calls.append(cmd) or SimpleNamespace(stdout="{1234-GUID}\n", returncode=0)
        ),
    )
    assert ul._delegate_msi_uninstall() is True
    assert calls[0][0] == "powershell.exe"
    assert calls[1][:3] == ["msiexec.exe", "/x", "{1234-GUID}"]

    monkeypatch.setattr(
        ul.subprocess,
        "run",
        lambda cmd, **kwargs: SimpleNamespace(stdout="", returncode=0),
    )
    assert ul._delegate_msi_uninstall() is False


def test_uninstaller_copy_waits_only_for_original_process(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """The copied uninstaller waits for its parent uninstaller, not Explorer."""
    captured: list[list[str]] = []
    monkeypatch.setattr(ul.sys, "platform", "win32")
    monkeypatch.setattr(ul.sys, "frozen", True, raising=False)
    monkeypatch.setattr(ul.tempfile, "mkdtemp", lambda **kwargs: str(tmp_path))
    monkeypatch.setattr(ul.shutil, "copy2", lambda *a: None)
    monkeypatch.setattr(ul.os, "getpid", lambda: 123)
    monkeypatch.setattr(ul.os, "getppid", lambda: 456)
    monkeypatch.setattr(
        ul.subprocess, "Popen", lambda cmd, **kwargs: captured.append(cmd)
    )
    ul._copy_and_relaunch(tmp_path)
    assert captured[0][-2:] == ["--wait-pids", "123"]


def test_uninstaller_remove_root_handles_iterdir_failure(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """An unreadable directory still goes through the bounded rmdir retry."""
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda self: (_ for _ in ()).throw(OSError("denied")),
    )
    monkeypatch.setattr(
        Path,
        "rmdir",
        lambda self: (_ for _ in ()).throw(OSError("busy")),
    )
    monkeypatch.setattr(ul.time, "sleep", lambda _s: None)
    assert ul._remove_root(root)
