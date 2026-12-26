# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Real-thread timing and mutual-exclusion tests for lexicon activity."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import app as app_module
from src.knowledge import importer, lexicon_updates, vocabulary


def _wait_until(predicate: Any, timeout: float = 5.0) -> bool:
    """Poll until predicate is true or the timeout expires."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return bool(predicate())


@pytest.fixture(autouse=True)
def _isolated_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Provide real locks/functions over isolated state and a temp bundle."""
    state: dict[str, Any] = {
        "updating": False,
        "checking": False,
        "checked_at": 0.0,
        "available": {},
        "last_error": "",
    }
    monkeypatch.setattr(app_module, "_vocab_importing", False)
    monkeypatch.setattr(
        app_module,
        "_update_install_state",
        {"status": "idle", "progress": 0, "message": "", "version": ""},
    )
    monkeypatch.setattr(app_module, "_pending_update_prepared", None)
    monkeypatch.setattr(lexicon_updates, "_LEXICON_STATE", state)
    monkeypatch.setattr(vocabulary, "_DB_PATH", tmp_path / "vocab.db")
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "manifest.json").write_text(
        json.dumps({"schema": 1, "datasets": {}}), encoding="utf-8"
    )
    monkeypatch.setattr(importer, "BUNDLED_DATA_DIR", root)
    yield state


def _write_entries(entries: dict[str, dict[str, Any]]) -> None:
    """Write test dataset entries into the isolated bundle manifest."""
    (importer.BUNDLED_DATA_DIR / "manifest.json").write_text(
        json.dumps({"schema": 1, "datasets": entries}), encoding="utf-8"
    )


def _entry(name: str, remote_key: str, url: str) -> dict[str, Any]:
    """Build one minimal manifest entry for check tests."""
    return {
        "name": name,
        "file": f"{name.lower()}/data.gz",
        "version": "v1",
        "remote_key": remote_key,
        "update_url": url,
    }


def test_check_keeps_status_and_generation_entry_responsive(
    _isolated_state: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blocked HEAD work neither freezes readers nor rejects generation."""
    _write_entries(
        {
            "zh": _entry("CC-CEDICT", "old-zh", "https://example.test/zh"),
            "fr": _entry("Lexique382", "old-fr", "https://example.test/fr"),
        }
    )
    zh_seen = threading.Event()
    fr_started = threading.Event()
    release_fr = threading.Event()

    def _remote(url: str) -> str:
        if url.endswith("/zh"):
            zh_seen.set()
            return "new-zh"
        if url.endswith("/fr"):
            fr_started.set()
            assert release_fr.wait(5)
            return "old-fr"
        raise AssertionError(url)

    monkeypatch.setattr(lexicon_updates, "_remote_key", _remote)
    with lexicon_updates._STATE_LOCK:
        _isolated_state["checking"] = True
    check_thread = threading.Thread(
        target=lexicon_updates.check_lexicon_updates, kwargs={"force": True}
    )
    check_thread.start()
    try:
        assert zh_seen.wait(2)
        assert fr_started.wait(2)

        readers: dict[str, Any] = {}
        read_done = threading.Event()

        def _read_states() -> None:
            readers["busy"] = app_module._vocabulary_busy()
            readers["status"] = lexicon_updates.lexicon_update_status()
            read_done.set()

        reader = threading.Thread(target=_read_states)
        reader.start()
        assert read_done.wait(1.0), "state readers were blocked by a HEAD request"
        reader.join(1)
        assert readers["busy"] is False
        assert readers["status"]["update_available"] is True
        assert [item["code"] for item in readers["status"]["languages"]] == ["zh"]

        http_result: dict[str, Any] = {}
        http_done = threading.Event()

        def _get_status() -> None:
            with app_module.app.test_client() as client:
                response = client.get("/api/lexicon/update/status")
                http_result["status"] = response.status_code
                http_result["body"] = response.get_json()
            http_done.set()

        http_thread = threading.Thread(target=_get_status)
        http_thread.start()
        assert http_done.wait(1.0), "status endpoint was blocked by a HEAD request"
        http_thread.join(1)
        assert http_result["status"] == 200
        assert http_result["body"]["checking"] is True
        assert [item["code"] for item in http_result["body"]["languages"]] == ["zh"]

        import src.pipeline.pipeline as pipeline_module

        generation_started = threading.Event()

        class _Pipeline:
            def run(self, **_kwargs: Any) -> Any:
                generation_started.set()
                raise RuntimeError("probe stop")

        monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Pipeline)
        calls: list[tuple[str, Any]] = []
        monkeypatch.setattr(
            app_module, "emit", lambda event, payload: calls.append((event, payload))
        )
        monkeypatch.setattr(
            app_module, "request", SimpleNamespace(sid="responsive-generation")
        )
        generation_done = threading.Event()

        def _generate() -> None:
            app_module.handle_generate({"topic": "t", "template_key": "zh_wujue"})
            generation_done.set()

        generation_thread = threading.Thread(target=_generate)
        generation_thread.start()
        assert generation_done.wait(1.0), "generation entry was blocked by a check"
        generation_thread.join(1)
        assert not any(
            "Vocabulary is being updated" in str(payload) for _event, payload in calls
        )
        assert generation_started.wait(2)
        assert _wait_until(
            lambda: "responsive-generation" not in app_module._active_jobs
        )
    finally:
        release_fr.set()
        check_thread.join(5)
        app_module._active_states.pop("responsive-generation", None)
        app_module._active_jobs.pop("responsive-generation", None)
    assert not check_thread.is_alive()
    final = lexicon_updates.lexicon_update_status()
    assert final["update_available"] is True
    assert [item["code"] for item in final["languages"]] == ["zh"]


def test_real_update_thread_rejects_resume_generation(
    _isolated_state: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A running real update thread makes paused resume fail closed."""
    _write_entries({"zh": _entry("CC-CEDICT", "new", "https://example.test/zh")})
    _isolated_state["available"] = {
        "zh": {
            "code": "zh",
            "name": "CC-CEDICT",
            "version": "v1",
            "remote_key": "new",
        }
    }
    apply_started = threading.Event()
    release_apply = threading.Event()

    def _apply_one(_lang: str, _info: Any, _entry: Any) -> bool:
        apply_started.set()
        assert release_apply.wait(5)
        return True

    monkeypatch.setattr(lexicon_updates, "_apply_one", _apply_one)
    status = lexicon_updates.start_lexicon_update()
    assert status["updating"] is True
    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        app_module, "emit", lambda event, payload: calls.append((event, payload))
    )
    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid="resume-real"))
    app_module._active_states["resume-real"] = {
        "paused": True,
        "pipeline_state": object(),
    }
    try:
        assert apply_started.wait(2)
        assert app_module._vocabulary_busy() is True
        app_module.handle_resume_generation()
        assert calls == [
            (
                "error",
                {"message": "Vocabulary is being updated; please wait and try again"},
            )
        ]
        assert "resume-real" not in app_module._active_jobs
    finally:
        release_apply.set()
        assert _wait_until(lambda: not _isolated_state["updating"])
        app_module._active_states.pop("resume-real", None)
    assert _isolated_state["updating"] is False


def test_real_update_and_generation_reservations_are_atomic(
    _isolated_state: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A paused generation check still reserves before a real update route."""
    _write_entries({"zh": _entry("CC-CEDICT", "new", "https://example.test/zh")})
    _isolated_state["available"] = {
        "zh": {
            "code": "zh",
            "name": "CC-CEDICT",
            "version": "v1",
            "remote_key": "new",
        }
    }
    checked = threading.Event()
    release_check = threading.Event()
    generation_started = threading.Event()
    release_generation = threading.Event()
    update_started = threading.Event()
    release_update = threading.Event()
    real_busy = app_module._vocabulary_busy
    paused = [False]

    def _busy_probe() -> bool:
        value = real_busy()
        if not paused[0]:
            paused[0] = True
            checked.set()
            assert release_check.wait(5)
        return value

    def _blocked_apply(_lang: str, _info: Any, _entry: Any) -> bool:
        update_started.set()
        assert release_update.wait(5)
        return True

    monkeypatch.setattr(app_module, "_vocabulary_busy", _busy_probe)
    monkeypatch.setattr(lexicon_updates, "_apply_one", _blocked_apply)
    import src.pipeline.pipeline as pipeline_module

    class _Pipeline:
        def run(self, **_kwargs: Any) -> Any:
            generation_started.set()
            assert release_generation.wait(5)
            return SimpleNamespace(
                draft=[],
                final_poem=[],
                title="",
                formatted_poem="",
                template={},
                checker_pass=True,
                checker_suggestions="",
                step_details=[],
                round_details=[],
                refine_rounds=0,
            )

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Pipeline)
    monkeypatch.setattr(app_module.socketio, "emit", lambda *_a, **_k: None)
    monkeypatch.setattr(
        app_module,
        "request",
        SimpleNamespace(
            sid="reservation-race",
            headers={"X-CSRF-Token": app_module._CSRF_TOKEN},
        ),
    )
    generation_thread = threading.Thread(
        target=app_module.handle_generate,
        args=({"topic": "t", "template_key": "zh_wujue"},),
    )
    generation_thread.start()
    assert checked.wait(2)
    update_result: dict[str, Any] = {}

    def _update() -> None:
        with app_module.app.app_context():
            update_result["response"] = app_module.api_lexicon_update()

    update_thread = threading.Thread(target=_update)
    update_thread.start()
    time.sleep(0.2)
    release_check.set()
    try:
        generation_thread.join(5)
        update_thread.join(5)
        assert not generation_thread.is_alive()
        assert not update_thread.is_alive()
        response = update_result["response"]
        if isinstance(response, tuple):
            payload, status = response
        else:
            payload, status = response, response.status_code
        assert status == 409
        assert "generation is in progress" in payload.get_json()["message"]
        assert not update_started.is_set()
        assert not _isolated_state["updating"]
        assert generation_started.wait(2)
        assert "reservation-race" in app_module._active_jobs
    finally:
        release_check.set()
        release_generation.set()
        release_update.set()
        assert _wait_until(
            lambda: (
                "reservation-race" not in app_module._active_jobs
                and not _isolated_state["updating"]
            )
        )
        generation_thread.join(5)
        update_thread.join(5)
        app_module._active_states.pop("reservation-race", None)
        app_module._active_jobs.pop("reservation-race", None)
