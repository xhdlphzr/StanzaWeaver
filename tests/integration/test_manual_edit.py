# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for the manual poem validation endpoint."""

from __future__ import annotations

import threading
import time
from typing import Any, Self

import pytest
from flask.testing import FlaskClient

import app as app_module


@pytest.fixture()
def client() -> Any:
    """Provide a Flask test client."""
    app_module.app.testing = True
    with app_module.app.test_client() as flask_client:
        yield flask_client


def _headers() -> dict[str, str]:
    """Return CSRF JSON headers."""
    return {
        "X-CSRF-Token": app_module._CSRF_TOKEN,
        "Content-Type": "application/json",
    }


def test_validate_poem_requires_csrf(client: FlaskClient) -> None:
    """Poem validation requires the CSRF token."""
    response = client.post("/api/validate-poem", json={})
    assert response.status_code == 403


def test_validate_poem_rejects_bad_payloads(client: FlaskClient) -> None:
    """Malformed payloads and unknown templates return 400."""
    assert (
        client.post("/api/validate-poem", data="x", headers=_headers()).status_code
        == 400
    )
    assert (
        client.post("/api/validate-poem", json={}, headers=_headers()).status_code
        == 400
    )
    assert (
        client.post(
            "/api/validate-poem",
            json={"template_key": "nope", "lines": ["a"]},
            headers=_headers(),
        ).status_code
        == 400
    )


def test_validate_poem_returns_counts_and_errors(client: FlaskClient) -> None:
    """Valid lines return syllable counts; bad lines return error messages."""
    response = client.post(
        "/api/validate-poem",
        json={
            "template_key": "zh_wujue",
            "lines": ["春眠不觉晓", "处处闻啼鸟", "夜来风雨声", "花落知多少"],
        },
        headers=_headers(),
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["status"] == "ok"
    assert len(payload["syllable_counts"]) == 4

    bad = client.post(
        "/api/validate-poem",
        json={"template_key": "zh_wujue", "lines": ["x"]},
        headers=_headers(),
    )
    assert bad.status_code == 200
    assert bad.get_json()["errors"]


def test_pause_and_manual_edit_handlers() -> None:
    """Pause and manual-edit handlers update the remembered state."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.pipeline.pipeline import PipelineState
    from src.templates import get as get_template

    template = get_template("zh_wujue")
    state = PipelineState(
        topic="主题",
        template_key="zh_wujue",
        template=template.to_dict(),
        draft=["远岫依烟岭", "溪流伴月明", "桃红迷柳岸", "古道远山风"],
        title="测试",
    )
    app_module._active_states["sid"] = {"pipeline_state": state}
    app_module._active_jobs["sid"] = object()
    event = threading.Event()
    app_module._pause_events["sid"] = event
    try:
        with patch.object(app_module, "request", SimpleNamespace(sid="sid")):  # noqa: SIM117
            with patch.object(app_module, "emit") as emitted:
                app_module.handle_pause_generation()
                assert event.is_set()
                # Simulate the pipeline thread finishing its pause handling.
                app_module._active_jobs.pop("sid", None)
                app_module.handle_manual_edit(
                    {
                        "title": "测试",
                        "lines": [
                            "远岫依烟岭",
                            "溪流伴月明",
                            "桃红迷柳岸",
                            "古道远山风",
                        ],
                    }
                )
                assert any(
                    item.get("status") == "manual" for item in state.round_details
                )
                app_module.handle_manual_edit({"lines": []})
                assert emitted.called
    finally:
        app_module._active_states.pop("sid", None)
        app_module._pause_events.pop("sid", None)
        app_module._active_jobs.pop("sid", None)


def test_manual_edit_preserves_template_format_and_round_punctuation() -> None:
    """Manual edits keep template punctuation and record it for round rollback."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.pipeline.pipeline import PipelineState
    from src.templates import get as get_template

    template = get_template("zh_wujue")
    state = PipelineState(
        topic="主题",
        template_key="zh_wujue",
        template=template.to_dict(),
        draft=["旧句一", "旧句二", "旧句三", "旧句四"],
        title="测试",
        punctuation=["，", "。", "，", "。"],
    )
    app_module._active_states["manual"] = {"pipeline_state": state}
    try:
        with patch.object(app_module, "request", SimpleNamespace(sid="manual")):
            with patch.object(app_module, "emit"):
                app_module.handle_manual_edit(
                    {
                        "title": "测试",
                        "lines": [
                            "远岫依烟岭",
                            "溪流伴月明",
                            "桃红迷柳岸",
                            "古道远山风",
                        ],
                    }
                )
        assert "远岫依烟岭，" in state.formatted_poem
        assert "古道远山风。" in state.formatted_poem
        manual = [item for item in state.round_details if item["status"] == "manual"]
        assert manual[-1]["punctuation"] == ["，", "。", "，", "。"]
        with patch.object(app_module, "request", SimpleNamespace(sid="manual")):
            with patch.object(app_module, "emit"):
                app_module.handle_manual_edit(
                    {
                        "title": "",
                        "lines": [
                            "远岫依烟岭",
                            "溪流伴月明",
                            "桃红迷柳岸",
                            "古道远山风",
                        ],
                    }
                )
        assert state.formatted_poem.startswith("远岫依烟岭，")
    finally:
        app_module._active_states.pop("manual", None)


def test_validate_manual_edit_unknown_template() -> None:
    """Unknown templates return a validation error."""
    from src.pipeline.pipeline import PipelineState

    state = PipelineState(template_key="missing-template")
    assert app_module._validate_manual_edit(state, ["a"], "t") == (
        False,
        ["Unknown template"],
    )


def test_pause_handler_without_active_generation() -> None:
    """Pause without an active generation emits an error."""
    from types import SimpleNamespace
    from unittest.mock import patch

    with patch.object(app_module, "request", SimpleNamespace(sid="missing")):  # noqa: SIM117
        with patch.object(app_module, "emit") as emitted:
            app_module.handle_pause_generation()
            app_module.handle_resume_generation()
            assert emitted.call_count >= 2


def test_generate_paused_event(monkeypatch: pytest.MonkeyPatch) -> None:
    """A paused pipeline emits a paused state payload."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.pipeline.pipeline import (
        GenerationPaused,
        PipelineState,
        PoetryPipeline,
    )

    state = PipelineState(topic="t", template_key="zh_wujue")

    def fake_run(self: Any, *args: Any, **kwargs: Any) -> Any:
        callback = kwargs.get("on_state")
        if callback is not None:
            callback(state)
        raise GenerationPaused("paused")

    monkeypatch.setattr(PoetryPipeline, "run", fake_run)
    with patch.object(app_module, "request", SimpleNamespace(sid="paused-sid")):  # noqa: SIM117
        with patch.object(app_module.socketio, "emit") as emitted:
            app_module.handle_generate({"topic": "t", "template_key": "zh_wujue"})
            for _ in range(50):
                if emitted.called:
                    break
                time.sleep(0.01)
            assert emitted.called


def test_resume_generation_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resuming from a paused state invokes continue_with_feedback."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.pipeline.pipeline import PipelineState, PoetryPipeline

    state = PipelineState(topic="t", template_key="zh_wujue")
    app_module._active_states["resume-sid"] = {"pipeline_state": state, "paused": True}
    calls: list[str] = []

    def fake_continue(self: Any, *args: Any, **kwargs: Any) -> Any:
        calls.append("called")
        return state

    monkeypatch.setattr(PoetryPipeline, "continue_with_feedback", fake_continue)
    with patch.object(app_module, "request", SimpleNamespace(sid="resume-sid")):  # noqa: SIM117
        with patch.object(app_module.socketio, "emit"):
            with patch.object(app_module, "_emit_done"):
                app_module.handle_resume_generation()
                for _ in range(50):
                    if calls:
                        break
                    time.sleep(0.01)
                assert calls
    app_module._active_states.pop("resume-sid", None)
    app_module._pause_events.pop("resume-sid", None)
    app_module._active_jobs.pop("resume-sid", None)


def test_manual_edit_no_state_and_invalid_meter() -> None:
    """Manual edit handles missing state and invalid lines."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.pipeline.pipeline import PipelineState
    from src.templates import get as get_template

    with patch.object(app_module, "request", SimpleNamespace(sid="no-state")):  # noqa: SIM117
        with patch.object(app_module, "emit") as emitted:
            app_module.handle_manual_edit({"lines": ["a"]})
            assert emitted.called

    state = PipelineState(
        topic="t", template_key="zh_wujue", template=get_template("zh_wujue").to_dict()
    )
    app_module._active_states["bad-edit"] = {"pipeline_state": state}
    try:
        with patch.object(app_module, "request", SimpleNamespace(sid="bad-edit")):  # noqa: SIM117
            with patch.object(app_module, "emit") as emitted:
                app_module.handle_manual_edit({"lines": ["x"]})
                assert emitted.called
    finally:
        app_module._active_states.pop("bad-edit", None)


def test_resume_callbacks_and_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resume handlers cover progress/state callbacks and failure paths."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.pipeline.pipeline import PipelineState, PoetryPipeline

    state = PipelineState(topic="t", template_key="zh_wujue")
    app_module._active_states["resume-live"] = {"pipeline_state": state, "paused": True}
    calls: dict[str, int] = {"progress": 0, "state": 0}

    def cbs(self: Any, *args: Any, **kwargs: Any) -> Any:
        kwargs["on_progress"]({"step": 3})
        kwargs["on_state"](state)
        calls["progress"] += 1
        calls["state"] += 1
        return state

    monkeypatch.setattr(PoetryPipeline, "continue_with_feedback", cbs)
    with patch.object(app_module, "request", SimpleNamespace(sid="resume-live")):  # noqa: SIM117
        with patch.object(app_module.socketio, "emit"):
            with patch.object(app_module, "_emit_done"):
                app_module.handle_resume_generation()
                for _ in range(50):
                    if calls["progress"]:
                        break
                    time.sleep(0.01)
    app_module._active_states.pop("resume-live", None)
    app_module._active_jobs.pop("resume-live", None)

    from src.pipeline.pipeline import GenerationPaused

    def paused(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise GenerationPaused("paused")

    monkeypatch.setattr(PoetryPipeline, "continue_with_feedback", paused)
    app_module._active_states["resume-paused"] = {
        "pipeline_state": state,
        "paused": True,
    }
    with patch.object(app_module, "request", SimpleNamespace(sid="resume-paused")):  # noqa: SIM117
        with patch.object(app_module.socketio, "emit") as emitted:
            app_module.handle_resume_generation()
            for _ in range(50):
                if emitted.called:
                    break
                time.sleep(0.01)
            assert emitted.called
    app_module._active_states.pop("resume-paused", None)
    app_module._active_jobs.pop("resume-paused", None)

    def failed(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(PoetryPipeline, "continue_with_feedback", failed)
    app_module._active_states["resume-fail"] = {"pipeline_state": state, "paused": True}
    with patch.object(app_module, "request", SimpleNamespace(sid="resume-fail")):  # noqa: SIM117
        with patch.object(app_module.socketio, "emit") as emitted:
            app_module.handle_resume_generation()
            for _ in range(50):
                if emitted.called:
                    break
                time.sleep(0.01)
            assert emitted.called
    app_module._active_states.pop("resume-fail", None)
    app_module._active_jobs.pop("resume-fail", None)


def test_manual_edit_holds_session_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Manual edits check/update shared job state under the session lock."""
    from types import SimpleNamespace
    from unittest.mock import patch

    entered: list[bool] = []

    class _TrackingLock:
        def __enter__(self) -> Self:
            entered.append(True)
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(app_module, "_session_lock", _TrackingLock())
    with (
        patch.object(app_module, "request", SimpleNamespace(sid="missing")),
        patch.object(app_module, "emit"),
    ):
        app_module.handle_manual_edit({"lines": ["x"]})
    assert entered == [True]
