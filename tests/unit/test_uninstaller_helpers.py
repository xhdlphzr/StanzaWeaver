# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for the Linux-only uninstaller helpers."""

# mypy: disable-error-code="attr-defined,arg-type,func-returns-value"
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import uninstaller.main as ul


def test_resource_command_and_admin_helpers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Resource paths, launch commands, and root detection cover their branches."""
    assert ul.resource_path("assets", "Franx.png").name == "Franx.png"
    monkeypatch.setattr(ul.sys, "_MEIPASS", str(tmp_path), raising=False)
    assert ul.resource_path("x") == tmp_path / "x"

    monkeypatch.delattr(ul.sys, "frozen", raising=False)
    command = ul._command()
    assert command[0] == ul.sys.executable
    assert Path(command[1]).name == "main.py"
    monkeypatch.setattr(ul.sys, "frozen", True, raising=False)
    assert ul._command()[0] == ul.sys.executable

    monkeypatch.setattr(ul.os, "geteuid", lambda: 1, raising=False)
    assert ul.is_admin() is False
    monkeypatch.setattr(ul.os, "geteuid", lambda: 0, raising=False)
    assert ul.is_admin() is True
    monkeypatch.delattr(ul.os, "geteuid", raising=False)
    assert ul.is_admin() is False


def test_pkexec_relaunch_and_ensure_admin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pkexec launches the uninstaller; failures surface a graphical error."""
    calls: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(ul, "_command", lambda: ["/app/uninstaller", "--x"])
    monkeypatch.setattr(ul.shutil, "which", lambda _name: None)
    assert ul._relaunch_elevated() is False

    monkeypatch.setattr(ul.shutil, "which", lambda _name: "/usr/bin/pkexec")
    monkeypatch.setenv("DISPLAY", ":99")
    monkeypatch.setenv("XAUTHORITY", "/tmp/xauthority")
    monkeypatch.setattr(
        ul.subprocess,
        "Popen",
        lambda command, **kwargs: calls.append((command, kwargs)),
    )
    assert ul._relaunch_elevated() is True
    assert calls[0][0] == [
        "/usr/bin/pkexec",
        "/usr/bin/env",
        "DISPLAY=:99",
        "XAUTHORITY=/tmp/xauthority",
        "/app/uninstaller",
        "--x",
    ]

    monkeypatch.setattr(ul, "is_admin", lambda: True)
    ul.ensure_admin()
    monkeypatch.setattr(ul, "is_admin", lambda: False)
    monkeypatch.setattr(ul, "_relaunch_elevated", lambda: True)
    with pytest.raises(SystemExit) as elevated:
        ul.ensure_admin()
    assert elevated.value.code == 0
    errors: list[tuple[Any, ...]] = []
    monkeypatch.setattr(ul, "_relaunch_elevated", lambda: False)
    monkeypatch.setattr(ul.messagebox, "showerror", lambda *a: errors.append(a))
    with pytest.raises(SystemExit) as denied:
        ul.ensure_admin()
    assert denied.value.code == 1
    assert errors


def test_set_icon_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Missing icons, Tk errors, and successful icon loading are handled."""
    icon = tmp_path / "Franx.png"
    monkeypatch.setattr(ul, "resource_path", lambda *_a: icon)
    assert ul._set_icon(Any) is None
    icon.write_text("png", encoding="utf-8")
    calls: list[object] = []

    def _image(**_kwargs: Any) -> object:
        return object()

    monkeypatch.setattr(ul.tk, "PhotoImage", _image)
    loaded = ul._set_icon(SimpleNamespace(iconphoto=lambda *a: calls.append(a)))
    assert loaded is not None and calls
    monkeypatch.setattr(
        ul.tk,
        "PhotoImage",
        lambda **_k: (_ for _ in ()).throw(ul.tk.TclError("x")),
    )
    assert ul._set_icon(SimpleNamespace(iconphoto=lambda *a: None)) is None


def test_linux_desktop_path_and_shortcut_removal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Desktop path resolution uses uid lookup and removes only that launcher."""
    uids: list[int] = []
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(
            getpwuid=lambda uid: (
                uids.append(uid) or SimpleNamespace(pw_dir=str(tmp_path))
            )
        ),
    )
    monkeypatch.delenv("PKEXEC_UID", raising=False)
    monkeypatch.delenv("SUDO_UID", raising=False)
    monkeypatch.setattr(ul.os, "getuid", lambda: 1000, raising=False)
    desktop = ul._linux_desktop_file()
    assert (
        desktop
        == tmp_path / ".local" / "share" / "applications" / "stanzaweaver.desktop"
    )
    assert uids == [1000]

    monkeypatch.setenv("PKEXEC_UID", "1234")
    assert ul._linux_desktop_file() is not None
    assert uids[-1] == 1234
    monkeypatch.setenv("PKEXEC_UID", "bad")
    assert ul._linux_desktop_file() is None
    monkeypatch.setitem(
        sys.modules,
        "pwd",
        SimpleNamespace(getpwuid=lambda _uid: (_ for _ in ()).throw(KeyError())),
    )
    monkeypatch.setenv("PKEXEC_UID", "1000")
    assert ul._linux_desktop_file() is None

    monkeypatch.setattr(ul, "_linux_desktop_file", lambda: None)
    assert ul._remove_shortcuts() == []
    assert desktop is not None
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text("desktop", encoding="utf-8")
    monkeypatch.setattr(ul, "_linux_desktop_file", lambda: desktop)
    assert ul._remove_shortcuts() == []
    assert not desktop.exists()
    desktop.write_text("desktop", encoding="utf-8")
    monkeypatch.setattr(
        Path,
        "unlink",
        lambda self, missing_ok=False: (_ for _ in ()).throw(OSError("denied")),
    )
    assert ul._remove_shortcuts()


def test_retry_remove_file_and_deletion(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Retry/error paths and owned-only recursive deletion work."""
    assert ul._retry_remove_file(tmp_path / "missing") is None
    locked = tmp_path / "locked"
    locked.write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        Path,
        "unlink",
        lambda self, missing_ok=False: (_ for _ in ()).throw(OSError("busy")),
    )
    monkeypatch.setattr(
        ul.os,
        "chmod",
        lambda *_a: (_ for _ in ()).throw(OSError("chmod denied")),
    )
    monkeypatch.setattr(ul.time, "sleep", lambda _s: None)
    with pytest.raises(OSError, match="busy"):
        ul._retry_remove_file(locked)

    monkeypatch.undo()
    root = tmp_path / "StanzaWeaver"
    root.mkdir()
    for name in ("StanzaWeaver", "StanzaWeaver-Uninstaller", ul.MARKER_NAME):
        (root / name).write_text("x", encoding="utf-8")
    internal = root / "_internal"
    internal.mkdir()
    (internal / "lib.so").write_text("x", encoding="utf-8")
    (root / "user.txt").write_text("keep", encoding="utf-8")
    seen: list[tuple[int, int]] = []
    assert ul._owned_entries(root)
    assert (
        ul._delete_contents(root, lambda done, total: seen.append((done, total))) == []
    )
    assert seen and seen[-1][0] == seen[-1][1]
    assert not internal.exists()
    assert (root / "user.txt").exists()

    root2 = tmp_path / "second"
    root2.mkdir()
    (root2 / "StanzaWeaver").write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        ul,
        "_retry_remove_file",
        lambda _p: (_ for _ in ()).throw(FileNotFoundError()),
    )
    assert ul._delete_contents(root2, lambda *a: None) == []
    monkeypatch.setattr(
        ul,
        "_retry_remove_file",
        lambda _p: (_ for _ in ()).throw(OSError("locked")),
    )
    assert ul._delete_contents(root2, lambda *a: None)


def test_remove_root_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Root removal keeps user folders, removes empty roots, and retries locks."""
    missing = tmp_path / "missing"
    assert ul._remove_root(missing) == []
    empty = tmp_path / "empty"
    empty.mkdir()
    assert ul._remove_root(empty) == []
    custom = tmp_path / "Tools"
    custom.mkdir()
    (custom / "user.txt").write_text("keep", encoding="utf-8")
    assert ul._remove_root(custom) == []
    assert custom.exists() and (custom / "user.txt").exists()

    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "StanzaWeaver").write_text("x", encoding="utf-8")
    monkeypatch.setattr(
        Path,
        "rmdir",
        lambda self: (_ for _ in ()).throw(OSError("busy")),
    )
    monkeypatch.setattr(ul.time, "sleep", lambda _s: None)
    assert "still in use" in ul._remove_root(locked)[0]

    unreadable = tmp_path / "unreadable"
    unreadable.mkdir()
    monkeypatch.setattr(
        Path,
        "iterdir",
        lambda self: (_ for _ in ()).throw(OSError("denied")),
    )
    assert ul._remove_root(unreadable)


def test_copy_and_delete_mode_relaunch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The uninstaller copies itself to temp and relaunches in delete mode."""
    copied: list[tuple[Any, ...]] = []
    chmods: list[int] = []
    popen: list[tuple[list[str], dict[str, Any]]] = []
    monkeypatch.setattr(ul.tempfile, "mkdtemp", lambda **_k: str(tmp_path))
    monkeypatch.setattr(
        ul.shutil,
        "copy2",
        lambda src, dst: copied.append((src, dst)),
    )
    monkeypatch.setattr(Path, "chmod", lambda self, mode: chmods.append(mode))
    monkeypatch.setattr(
        ul.subprocess,
        "Popen",
        lambda command, **kwargs: popen.append((command, kwargs)),
    )
    root = tmp_path / "StanzaWeaver"
    ul._copy_and_relaunch(root)
    assert copied and copied[0][0] == ul.sys.executable
    assert chmods == [0o755]
    target = tmp_path / Path(ul.sys.executable).name
    assert popen[0][0] == [str(target), "--delete-root", str(root)]
    assert popen[0][1]["cwd"] == str(tmp_path)

    windows: list[Any] = []

    class _Window:
        def __init__(self, install_root: Path) -> None:
            windows.append(install_root)

        def run(self) -> None:
            windows.append("run")

    monkeypatch.setattr(ul, "_UninstallWindow", _Window)
    ul._run_delete_mode(root)
    assert windows == [root, "run"]
