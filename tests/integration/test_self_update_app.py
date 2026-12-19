# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Integration tests for the self-update installation endpoints."""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from flask.testing import FlaskClient

import app as app_module
from src import self_updater as self_updater_module
from src.self_updater import UpdateInstallError
from src.update import UpdateError


@pytest.fixture()
def client() -> Iterator[FlaskClient]:
    """Provide a Flask test client."""
    app_module.app.testing = True
    with app_module.app.test_client() as flask_client:
        yield flask_client


@pytest.fixture(autouse=True)
def _reset_update_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Isolate the self-update state between tests."""
    monkeypatch.setattr(
        app_module,
        "_update_install_state",
        {
            "status": "idle",
            "progress": 0,
            "message": "",
            "version": "",
        },
    )
    monkeypatch.setattr(app_module, "_pending_update_prepared", None)
    yield


def _csrf() -> dict[str, str]:
    """Return CSRF headers for JSON POSTs."""
    return {"X-CSRF-Token": app_module._CSRF_TOKEN}


def _enable_update(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend the app is a frozen packaged build with an update available."""
    monkeypatch.delenv("STANZAWEAVER_UPDATE_DISABLED", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_module, "get_version", lambda: "1.0.0")


def _update_result(**overrides: Any) -> dict[str, Any]:
    """Build a self-updatable check result."""
    result: dict[str, Any] = {
        "status": "ok",
        "available": True,
        "can_update": True,
        "latest_version": "9.9.9",
        "tag_name": "v9.9.9",
        "platform": "Windows",
        "downloads": [],
        "checksum_url": "https://github.com/xhdlphzr/StanzaWeaver/releases/download/v9.9.9/SHA256SUMS-Windows",
    }
    result.update(overrides)
    return result


def _wait_status(value: str, timeout: float = 3.0) -> dict[str, Any]:
    """Wait until the install status reaches a value and return its snapshot."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        with app_module._update_install_lock:
            snapshot = dict(app_module._update_install_state)
        if snapshot["status"] == value:
            return snapshot
        time.sleep(0.01)
    raise AssertionError(f"status never reached {value!r}: {snapshot!r}")


def test_update_install_status_starts_idle(client: FlaskClient) -> None:
    """The status endpoint reports an idle state before any update."""
    resp = client.get("/api/update/install/status")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "idle"


def test_update_install_requires_csrf(client: FlaskClient) -> None:
    """Installation requests require the CSRF header."""
    resp = client.post("/api/update/install")
    assert resp.status_code == 403
    assert resp.get_json()["status"] == "error"


def test_update_install_disabled_in_source_mode(client: FlaskClient) -> None:
    """Installation is unavailable outside packaged builds."""
    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 400
    assert resp.get_json()["status"] == "error"
    assert "packaged" in resp.get_json()["message"]


def test_update_install_rejects_busy_state(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concurrent update request is rejected while downloading/installing."""
    _enable_update(monkeypatch)
    app_module._update_install_state["status"] = "downloading"
    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 409
    assert "already in progress" in resp.get_json()["message"]


def test_update_install_rejects_unavailable_and_uncapable_release(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Routes reject no-update and releases lacking self-update assets."""
    _enable_update(monkeypatch)
    monkeypatch.setattr(
        app_module,
        "check_for_update",
        lambda *_a, **_k: _update_result(available=False),
    )
    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 400
    assert "No update" in resp.get_json()["message"]

    monkeypatch.setattr(
        app_module,
        "check_for_update",
        lambda *_a, **_k: _update_result(can_update=False),
    )
    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 400
    assert "self-update" in resp.get_json()["message"]


def test_update_install_reports_check_errors(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Update check failures surface as JSON errors without starting a job."""
    _enable_update(monkeypatch)

    def _fail(*_a: Any, **_k: Any) -> Any:
        raise UpdateError("offline")

    monkeypatch.setattr(app_module, "check_for_update", _fail)
    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 502
    assert resp.get_json()["status"] == "error"
    assert "offline" in resp.get_json()["message"]

    def _crash(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(app_module, "check_for_update", _crash)
    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 500
    assert resp.get_json()["status"] == "error"
    assert "unexpected" in resp.get_json()["message"]


def test_update_install_passes_config_and_starts_worker(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The install route passes config to the check and launches the worker."""
    from src.config import get_config

    _enable_update(monkeypatch)
    cfg = get_config()
    cfg.github_token = "tok"
    cfg.update_channel = "prerelease"
    seen: list[dict[str, Any]] = []

    def _check(_version: str, **kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs)
        return _update_result()

    exit_called = threading.Event()
    install_called = threading.Event()
    prepared = object()
    verified: list[Any] = []

    def _prepare(info: dict[str, Any], *, progress: Any = None) -> Any:
        assert info["latest_version"] == "9.9.9"
        assert progress is not None
        progress(50, 100, "a.bin")
        progress(1, 0, "b.bin")
        return prepared

    def _install(p: Any, **kwargs: Any) -> None:
        assert p is prepared
        assert "executable" in kwargs and "pid" in kwargs
        install_called.set()

    def _verify(prepared_obj: Any) -> dict[str, Any]:
        verified.append(prepared_obj)
        return {"verified": True, "method": "test", "reason": ""}

    monkeypatch.setattr(app_module, "check_for_update", _check)
    monkeypatch.setattr(self_updater_module, "prepare_update", _prepare)
    monkeypatch.setattr(self_updater_module, "verify_prepared", _verify)
    monkeypatch.setattr(self_updater_module, "install_prepared", _install)
    monkeypatch.setattr(app_module, "_exit_desktop", exit_called.set)
    monkeypatch.setattr(app_module, "UPDATE_RESTART_DELAY", 0.0)

    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 202
    assert seen and seen[0]["token"] == "tok"
    assert seen[0]["channel"] == "prerelease"
    assert install_called.wait(3)
    assert exit_called.wait(3)
    snapshot = _wait_status("restarting")
    assert snapshot["version"] == "9.9.9"
    assert snapshot["progress"] == 100
    assert verified == [prepared]


def test_update_install_failure_records_error_and_allows_retry(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed download/install sets an error state without exiting."""
    _enable_update(monkeypatch)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: _update_result()
    )

    def _fail(_info: dict[str, Any], *, progress: Any = None) -> Any:
        raise UpdateInstallError("checksum mismatch")

    monkeypatch.setattr(self_updater_module, "prepare_update", _fail)
    monkeypatch.setattr(
        self_updater_module,
        "verify_prepared",
        lambda *_a, **_k: {"verified": True, "method": "test", "reason": ""},
    )
    monkeypatch.setattr(self_updater_module, "install_prepared", lambda *a, **k: None)
    exited = threading.Event()
    monkeypatch.setattr(app_module, "_exit_desktop", exited.set)
    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 202
    snapshot = _wait_status("error")
    assert "checksum mismatch" in snapshot["message"]
    assert not exited.is_set()

    # An error state is not busy, so a later request can retry.
    app_module._update_install_state["status"] = "error"
    assert client.post("/api/update/install", headers=_csrf()).status_code == 202


def test_unsigned_update_requires_explicit_confirmation(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unverified build waits for explicit confirmation before install."""
    _enable_update(monkeypatch)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: _update_result()
    )
    prepared = {"platform": "Windows", "paths": []}
    installed: list[Any] = []
    exited = threading.Event()
    reason = "Authenticode NotSigned; GitHub CLI (gh) unavailable"
    monkeypatch.setattr(
        self_updater_module,
        "prepare_update",
        lambda *_a, **_k: prepared,
    )
    monkeypatch.setattr(
        self_updater_module,
        "verify_prepared",
        lambda _p: {"verified": False, "method": "none", "reason": reason},
    )

    def _install(p: Any, **_kwargs: Any) -> None:
        installed.append(p)

    monkeypatch.setattr(self_updater_module, "install_prepared", _install)
    monkeypatch.setattr(app_module, "_exit_desktop", exited.set)
    monkeypatch.setattr(app_module, "UPDATE_RESTART_DELAY", 0.0)

    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 202
    waiting = _wait_status("needs_confirmation")
    assert waiting["progress"] == 100
    assert reason in waiting["message"]
    assert app_module._pending_update_prepared is prepared
    assert installed == []
    assert not exited.is_set()

    # Starting a new check while confirmation is pending returns the warning.
    again = client.post("/api/update/install", headers=_csrf())
    assert again.status_code == 409
    assert again.get_json()["status"] == "needs_confirmation"
    assert reason in again.get_json()["message"]

    # Confirmation requires CSRF.
    assert client.post("/api/update/install/confirm").status_code == 403

    confirmed = client.post("/api/update/install/confirm", headers=_csrf())
    assert confirmed.status_code == 202
    assert installed == [prepared]
    assert exited.wait(3)
    assert _wait_status("restarting")["progress"] == 100
    assert app_module._pending_update_prepared is None


def test_update_confirm_without_pending_update_is_rejected(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """There is nothing to confirm before an unsigned update is staged."""
    resp = client.post("/api/update/install/confirm", headers=_csrf())
    assert resp.status_code == 409
    assert resp.get_json()["status"] == "error"
    assert "No update" in resp.get_json()["message"]


def test_confirmed_install_failure_records_error(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A launch failure after confirmation is reported without exiting."""
    _enable_update(monkeypatch)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: _update_result()
    )
    prepared = {"platform": "Windows", "paths": []}
    monkeypatch.setattr(
        self_updater_module, "prepare_update", lambda *_a, **_k: prepared
    )
    monkeypatch.setattr(
        self_updater_module,
        "verify_prepared",
        lambda _p: {"verified": False, "method": "none", "reason": "unsigned"},
    )

    def _fail_install(*_a: Any, **_k: Any) -> None:
        raise UpdateInstallError("cannot launch helper")

    monkeypatch.setattr(self_updater_module, "install_prepared", _fail_install)
    exited = threading.Event()
    monkeypatch.setattr(app_module, "_exit_desktop", exited.set)
    assert client.post("/api/update/install", headers=_csrf()).status_code == 202
    _wait_status("needs_confirmation")
    assert (
        client.post("/api/update/install/confirm", headers=_csrf()).status_code == 202
    )
    snapshot = _wait_status("error")
    assert "cannot launch helper" in snapshot["message"]
    assert not exited.is_set()


def test_update_result_endpoint_reports_and_ignores_missing(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The startup result endpoint returns helper outcomes and none on failure."""
    result = {
        "status": "failed",
        "version": "9.9.9",
        "message": "installer failed",
    }
    monkeypatch.setattr(self_updater_module, "read_update_result", lambda: result)
    resp = client.get("/api/update/result")
    assert resp.status_code == 200
    assert resp.get_json() == result

    monkeypatch.setattr(self_updater_module, "read_update_result", lambda: None)
    assert client.get("/api/update/result").get_json() == {"status": "none"}

    def _boom() -> Any:
        raise RuntimeError("bad result file")

    monkeypatch.setattr(self_updater_module, "read_update_result", _boom)
    resp = client.get("/api/update/result")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "none"}


def test_update_install_cancel_clears_pending_staged_update(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Cancelling a needs_confirmation update clears state and staged files."""
    _enable_update(monkeypatch)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: _update_result()
    )
    work_dir = tmp_path / "update-work"
    work_dir.mkdir()
    (work_dir / "staged.msi").write_bytes(b"x")
    prepared = {"platform": "Windows", "paths": [], "work_dir": work_dir}
    monkeypatch.setattr(
        self_updater_module, "prepare_update", lambda *_a, **_k: prepared
    )
    monkeypatch.setattr(
        self_updater_module,
        "verify_prepared",
        lambda _p: {"verified": False, "method": "none", "reason": "unsigned"},
    )
    assert client.post("/api/update/install", headers=_csrf()).status_code == 202
    _wait_status("needs_confirmation")

    assert client.post("/api/update/install/cancel").status_code == 403
    resp = client.post("/api/update/install/cancel", headers=_csrf())
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "idle"
    assert resp.get_json()["progress"] == 0
    assert app_module._pending_update_prepared is None
    assert not work_dir.exists()

    # A second cancel has nothing left to cancel.
    again = client.post("/api/update/install/cancel", headers=_csrf())
    assert again.status_code == 409
    assert "awaiting confirmation" in again.get_json()["message"]


def test_update_verification_or_launch_failure_cleans_staged_files(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Verification/launch failures remove the downloaded update directory."""
    import shutil

    _enable_update(monkeypatch)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: _update_result()
    )
    work_dir = tmp_path / "staged"
    work_dir.mkdir()
    (work_dir / "setup.msi").write_bytes(b"x")
    prepared = {"platform": "Windows", "paths": [], "work_dir": work_dir}
    monkeypatch.setattr(
        self_updater_module, "prepare_update", lambda *_a, **_k: prepared
    )
    monkeypatch.setattr(
        self_updater_module,
        "verify_prepared",
        lambda _p: (_ for _ in ()).throw(UpdateInstallError("bad signature")),
    )
    assert client.post("/api/update/install", headers=_csrf()).status_code == 202
    assert "bad signature" in _wait_status("error")["message"]
    assert not work_dir.exists()

    shutil.rmtree(work_dir, ignore_errors=True)
    work_dir.mkdir()
    (work_dir / "setup.msi").write_bytes(b"x")
    monkeypatch.setattr(
        self_updater_module,
        "verify_prepared",
        lambda _p: {"verified": True, "method": "test", "reason": ""},
    )
    monkeypatch.setattr(
        self_updater_module,
        "install_prepared",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("spawn failed")),
    )
    app_module._update_install_state["status"] = "idle"
    assert client.post("/api/update/install", headers=_csrf()).status_code == 202
    assert "spawn failed" in _wait_status("error")["message"]
    assert not work_dir.exists()


def test_update_install_thread_start_failure_is_not_stuck(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed worker start returns JSON 500 and leaves a retryable error state."""
    _enable_update(monkeypatch)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: _update_result()
    )

    class _BadThread:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("no thread")

    monkeypatch.setattr(app_module.threading, "Thread", _BadThread)
    resp = client.post("/api/update/install", headers=_csrf())
    assert resp.status_code == 500
    assert resp.is_json
    assert "no thread" in resp.get_json()["message"]
    assert app_module._update_install_state["status"] == "error"


def test_update_confirm_thread_start_failure_restores_confirmation(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed confirm worker start keeps the staged payload confirmable."""
    _enable_update(monkeypatch)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: _update_result()
    )
    prepared = {
        "platform": "Windows",
        "paths": [],
        "work_dir": Path(__file__).resolve().parent / "does-not-exist-append",
    }
    installed: list[Any] = []
    monkeypatch.setattr(
        self_updater_module, "prepare_update", lambda *_a, **_k: prepared
    )
    monkeypatch.setattr(
        self_updater_module,
        "verify_prepared",
        lambda _p: {"verified": False, "method": "none", "reason": "unsigned"},
    )
    monkeypatch.setattr(
        self_updater_module, "install_prepared", lambda p, **_k: installed.append(p)
    )
    monkeypatch.setattr(app_module, "UPDATE_RESTART_DELAY", 0.0)
    monkeypatch.setattr(app_module, "_exit_desktop", lambda: None)
    assert client.post("/api/update/install", headers=_csrf()).status_code == 202
    _wait_status("needs_confirmation")

    real_thread = threading.Thread
    fails = [True]

    class _FailOnceThread:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._inner = real_thread(*args, **kwargs)

        def start(self) -> None:
            if fails[0]:
                fails[0] = False
                raise RuntimeError("thread limit")
            self._inner.start()

    monkeypatch.setattr(app_module.threading, "Thread", _FailOnceThread)
    resp = client.post("/api/update/install/confirm", headers=_csrf())
    assert resp.status_code == 500
    assert resp.is_json
    assert app_module._pending_update_prepared is prepared
    assert app_module._update_install_state["status"] == "needs_confirmation"
    retry = client.post("/api/update/install/confirm", headers=_csrf())
    assert retry.status_code == 202
    deadline = time.time() + 3
    while not installed and time.time() < deadline:
        time.sleep(0.01)
    assert installed == [prepared]
