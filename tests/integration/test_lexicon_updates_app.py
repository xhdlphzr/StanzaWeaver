# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Flask integration tests for lexicon snapshot update endpoints."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from flask.testing import FlaskClient

import app as app_module
from src.knowledge import lexicon_updates


def _csrf() -> dict[str, str]:
    """Return CSRF headers for JSON POST requests."""
    return {"X-CSRF-Token": app_module._CSRF_TOKEN}


def _state(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "updating": False,
        "checking": False,
        "update_available": True,
        "languages": [{"code": "zh", "name": "CC-CEDICT", "version": "v1"}],
        "last_error": "",
    }
    value.update(overrides)
    return value


@pytest.fixture()
def client() -> Iterator[FlaskClient]:
    """Provide a Flask test client."""
    app_module.app.testing = True
    with app_module.app.test_client() as flask_client:
        yield flask_client


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "_vocab_importing", False)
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
    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: _state(update_available=False, languages=[]),
    )
    monkeypatch.setattr(
        lexicon_updates,
        "start_lexicon_check",
        lambda force=False: _state(
            update_available=False, languages=[], checking=False
        ),
    )


def test_lexicon_update_status_reports_and_refreshes(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET status returns idle state; refresh forces a remote check."""
    resp = client.get("/api/lexicon/update/status")
    assert resp.status_code == 200
    assert resp.get_json()["update_available"] is False

    calls: list[bool] = []

    def _start_check(force: bool = False) -> dict[str, Any]:
        calls.append(force)
        return _state(checking=True)

    monkeypatch.setattr(lexicon_updates, "start_lexicon_check", _start_check)
    automatic = client.get("/api/lexicon/update/status")
    assert automatic.status_code == 200
    assert calls == [False]
    assert automatic.get_json()["checking"] is True

    refreshed = client.get("/api/lexicon/update/status?refresh=1")
    assert refreshed.status_code == 200
    assert calls == [False, True]
    assert refreshed.get_json()["languages"][0]["code"] == "zh"


def test_lexicon_update_status_handles_exception(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unexpected status errors degrade to a safe empty payload."""
    monkeypatch.setattr(
        lexicon_updates,
        "start_lexicon_check",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("status boom")),
    )
    resp = client.get("/api/lexicon/update/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["update_available"] is False
    assert "status boom" in data["last_error"]


def test_lexicon_update_post_validation_and_start(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST requires CSRF, idle import, availability, and starts once."""
    assert client.post("/api/lexicon/update").status_code == 403

    monkeypatch.setattr(app_module, "_vocab_importing", True)
    importing = client.post("/api/lexicon/update", headers=_csrf())
    assert importing.status_code == 409
    assert "import" in importing.get_json()["message"].lower()
    monkeypatch.setattr(app_module, "_vocab_importing", False)

    # No updates available.
    unavailable = client.post("/api/lexicon/update", headers=_csrf())
    assert unavailable.status_code == 409
    assert "No lexicon updates" in unavailable.get_json()["message"]

    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: _state(updating=True),
    )
    busy = client.post("/api/lexicon/update", headers=_csrf())
    assert busy.status_code == 409
    assert "already in progress" in busy.get_json()["message"]

    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: _state(),
    )
    starts: list[bool] = []

    def _start() -> dict[str, Any]:
        starts.append(True)
        return _state(updating=True)

    monkeypatch.setattr(lexicon_updates, "start_lexicon_update", _start)
    started = client.post("/api/lexicon/update", headers=_csrf())
    assert started.status_code == 202
    assert starts == [True]
    assert started.get_json()["updating"] is True

    monkeypatch.setattr(
        lexicon_updates,
        "start_lexicon_update",
        lambda: _state(updating=False, last_error="worker start failed"),
    )
    failed = client.post("/api/lexicon/update", headers=_csrf())
    assert failed.status_code == 500
    assert "worker start failed" in failed.get_json()["message"]


def test_lexicon_update_post_rejects_checks_and_active_generation(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST is rejected while a check or active generation is in flight."""
    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: _state(checking=True),
    )
    checking = client.post("/api/lexicon/update", headers=_csrf())
    assert checking.status_code == 409
    assert "check is still in progress" in checking.get_json()["message"]

    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: _state(),
    )
    app_module._active_jobs["lexicon-test-session"] = object()
    try:
        generating = client.post("/api/lexicon/update", headers=_csrf())
    finally:
        app_module._active_jobs.pop("lexicon-test-session", None)
    assert generating.status_code == 409
    assert "generation is in progress" in generating.get_json()["message"]


def test_vocabulary_busy_blocks_generation_handlers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Initial import/lexicon updates block generate, sequence, and feedback."""
    monkeypatch.setattr(app_module, "_vocab_importing", True)
    assert app_module._vocabulary_busy() is True
    monkeypatch.setattr(app_module, "_vocab_importing", False)
    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: {"updating": True},
    )
    assert app_module._vocabulary_busy() is True
    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: {"updating": False},
    )
    assert app_module._vocabulary_busy() is False
    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: (_ for _ in ()).throw(RuntimeError("status unavailable")),
    )
    assert app_module._vocabulary_busy() is False

    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        app_module,
        "emit",
        lambda event, payload: calls.append((event, payload)),
    )
    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid="busy-sid"))
    monkeypatch.setattr(app_module, "_vocab_importing", True)
    app_module.handle_generate({"topic": "t", "template_key": "zh_wujue"})
    app_module.handle_feedback({"feedback": "more"})
    app_module.handle_generate_sequence({"topic": "t"})
    app_module.handle_resume_generation()
    assert [event for event, _payload in calls] == ["error", "error", "error", "error"]
    assert all("Vocabulary is being updated" in str(payload) for _, payload in calls)


def test_lexicon_update_post_rejects_software_update_states(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lexicon updates cannot start while a software update is staged/running."""
    for status in ("downloading", "installing", "restarting", "needs_confirmation"):
        monkeypatch.setattr(
            app_module,
            "_update_install_state",
            {
                "status": status,
                "progress": 0,
                "message": "",
                "version": "",
            },
        )
        response = client.post("/api/lexicon/update", headers=_csrf())
        assert response.status_code == 409
        assert "software update is in progress" in response.get_json()["message"]
    for status in ("idle", "error"):
        monkeypatch.setattr(
            app_module,
            "_update_install_state",
            {
                "status": status,
                "progress": 0,
                "message": "",
                "version": "",
            },
        )
        assert app_module._self_update_busy() is False


def test_software_update_routes_reject_while_vocabulary_busy(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """App self-update and unsigned-confirm are blocked during lexicon work."""
    monkeypatch.setattr(app_module, "_update_supported", lambda: True)
    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: {"updating": True},
    )
    for endpoint in ("/api/update/install", "/api/update/install/confirm"):
        response = client.post(endpoint, headers=_csrf())
        assert response.status_code == 409
        assert "Vocabulary is being updated" in response.get_json()["message"]


def _threaded_post(endpoint: str) -> tuple[threading.Thread, dict[str, Any]]:
    """Start a POST against a fresh Flask test client and capture the response."""
    result: dict[str, Any] = {}

    def _run() -> None:
        with app_module.app.test_client() as client:
            response = client.post(endpoint, headers=_csrf())
            result["status"] = response.status_code
            result["body"] = response.get_json()

    thread = threading.Thread(target=_run)
    thread.start()
    return thread, result


def test_lexicon_update_reservation_blocks_concurrent_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An idle lexicon check and its update start form one generation barrier."""
    checked = threading.Event()
    release = threading.Event()
    started = [False]
    starts: list[bool] = []

    def _status() -> dict[str, Any]:
        if not checked.is_set():
            checked.set()
            assert release.wait(3)
        return _state(updating=started[0])

    def _start() -> dict[str, Any]:
        started[0] = True
        starts.append(True)
        return _state(updating=True)

    monkeypatch.setattr(lexicon_updates, "lexicon_update_status", _status)
    monkeypatch.setattr(lexicon_updates, "start_lexicon_update", _start)
    import src.pipeline.pipeline as pipeline_module

    generation_started = threading.Event()

    class _Pipeline:
        def run(self, **_kwargs: Any) -> Any:
            generation_started.set()
            raise RuntimeError("generation should have been rejected")

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Pipeline)
    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        app_module, "emit", lambda event, payload: calls.append((event, payload))
    )
    update_thread, update_result = _threaded_post("/api/lexicon/update")
    assert checked.wait(3)
    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid="race-generation"))
    try:
        generation_thread = threading.Thread(
            target=app_module.handle_generate,
            args=({"topic": "t", "template_key": "zh_wujue"},),
        )
        generation_thread.start()
        try:
            time.sleep(0.2)
            release.set()
            update_thread.join(5)
            generation_thread.join(5)
            assert not update_thread.is_alive()
            assert not generation_thread.is_alive()
        finally:
            release.set()
    finally:
        app_module._active_jobs.pop("race-generation", None)
    assert update_result["status"] == 202
    assert update_result["body"]["updating"] is True
    assert starts == [True]
    assert not generation_started.is_set()
    assert calls and "Vocabulary is being updated" in str(calls[0][1])


def test_lexicon_update_reservation_blocks_software_update_install(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Software update install checks vocabulary activity under the same lock."""
    checked = threading.Event()
    release = threading.Event()
    started = [False]

    def _status() -> dict[str, Any]:
        if not checked.is_set():
            checked.set()
            assert release.wait(3)
        return _state(updating=started[0])

    def _start() -> dict[str, Any]:
        started[0] = True
        return _state(updating=True)

    monkeypatch.setattr(lexicon_updates, "lexicon_update_status", _status)
    monkeypatch.setattr(lexicon_updates, "start_lexicon_update", _start)
    monkeypatch.setattr(app_module, "_update_supported", lambda: True)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: {"available": False}
    )
    update_thread, update_result = _threaded_post("/api/lexicon/update")
    assert checked.wait(3)
    install_thread, install_result = _threaded_post("/api/update/install")
    try:
        time.sleep(0.2)
        release.set()
        update_thread.join(5)
        install_thread.join(5)
        assert not update_thread.is_alive()
        assert not install_thread.is_alive()
    finally:
        release.set()
    assert update_result["status"] == 202
    assert install_result["status"] == 409
    assert "Vocabulary is being updated" in install_result["body"]["message"]
    assert app_module._update_install_state["status"] == "idle"


def test_software_update_reservation_blocks_concurrent_lexicon_update(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A software install reservation blocks a lexicon update from starting."""
    checked = threading.Event()
    release = threading.Event()
    starts: list[bool] = []
    real_busy = app_module._vocabulary_busy
    paused = [False]

    def _busy() -> bool:
        value = real_busy()
        if not paused[0]:
            paused[0] = True
            checked.set()
            assert release.wait(3)
        return value

    def _start() -> dict[str, Any]:
        starts.append(True)
        return _state(updating=True)

    monkeypatch.setattr(app_module, "_vocabulary_busy", _busy)
    monkeypatch.setattr(lexicon_updates, "lexicon_update_status", lambda: _state())
    monkeypatch.setattr(lexicon_updates, "start_lexicon_update", _start)
    monkeypatch.setattr(app_module, "_update_supported", lambda: True)
    monkeypatch.setattr(
        app_module, "check_for_update", lambda *_a, **_k: {"available": False}
    )
    install_thread, install_result = _threaded_post("/api/update/install")
    assert checked.wait(3)
    update_thread, update_result = _threaded_post("/api/lexicon/update")
    try:
        time.sleep(0.2)
        release.set()
        install_thread.join(5)
        update_thread.join(5)
        assert not install_thread.is_alive()
        assert not update_thread.is_alive()
    finally:
        release.set()
    assert install_result["status"] == 400
    assert update_result["status"] == 409
    assert "software update is in progress" in update_result["body"]["message"]
    assert starts == []


def test_template_ai_is_rejected_while_vocabulary_is_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Template-AI jobs also respect the shared vocabulary activity guard."""
    from src import config as config_module

    emitted: list[tuple[str, Any, Any]] = []
    monkeypatch.setattr(
        app_module,
        "socketio",
        SimpleNamespace(
            emit=lambda event, payload, to=None: emitted.append((event, payload, to))
        ),
    )
    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid="template-busy"))
    monkeypatch.setattr(
        config_module,
        "get_config",
        lambda: SimpleNamespace(editor={"api_key": "k", "model": "m", "base_url": "u"}),
    )
    monkeypatch.setattr(app_module, "_vocab_importing", True)
    app_module.handle_edit_template({"prompt": "写一个模板"})
    assert len(emitted) == 1
    assert emitted[0][0] == "template_ai_done"
    assert emitted[0][2] == "template-busy"
    assert "Vocabulary is being updated" in emitted[0][1]["message"]
    assert "template:template-busy" not in app_module._active_jobs
