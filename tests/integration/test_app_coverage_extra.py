# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Additional branch coverage tests for app.py hardening paths."""

from __future__ import annotations

import sqlite3
import sys
import threading
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest
from flask.testing import FlaskClient

import app as app_module
import src.pipeline.pipeline as pipeline_module


@pytest.fixture()
def client() -> Iterator[FlaskClient]:
    """Provide a Flask test client."""
    app_module.app.testing = True
    with app_module.app.test_client() as flask_client:
        yield flask_client


@pytest.fixture(autouse=True)
def _clean_session_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Reset session dictionaries for each test."""
    for name in (
        "_active_states",
        "_active_sequences",
        "_pause_events",
        "_active_jobs",
    ):
        monkeypatch.setattr(app_module, name, {})
    yield


class _InlineThread:
    """Run the target synchronously for deterministic coverage tests."""

    def __init__(self, *args: Any, target: Any = None, **kwargs: Any) -> None:
        self.target = target

    def start(self) -> None:
        if self.target is not None:
            self.target()


def _inline_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch threading.Thread to execute synchronously."""
    monkeypatch.setattr(threading, "Thread", _InlineThread)


def _csrf() -> dict[str, str]:
    """Return CSRF JSON headers."""
    return {
        "X-CSRF-Token": app_module._CSRF_TOKEN,
        "Content-Type": "application/json",
    }


def _collect_emit(monkeypatch: pytest.MonkeyPatch, calls: list[Any]) -> None:
    """Capture direct ``emit`` and ``socketio.emit`` calls."""

    def _emit_direct(*args: Any, **kwargs: Any) -> None:
        calls.append(("direct", args, kwargs))

    def _emit_socket(*args: Any, **kwargs: Any) -> None:
        calls.append(("socket", args, kwargs))

    monkeypatch.setattr(app_module, "emit", _emit_direct)
    monkeypatch.setattr(app_module.socketio, "emit", _emit_socket)


def test_import_status_reader_variants(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Status endpoint handles non-dict, missing and failing readers."""
    from src.knowledge import importer

    monkeypatch.setattr(importer, "get_import_status", list)
    resp = client.get("/api/import-status")
    assert resp.status_code == 200
    assert resp.get_json()["importing"] is False

    monkeypatch.setattr(importer, "get_import_status", None)
    resp = client.get("/api/import-status")
    assert resp.status_code == 200

    def _boom() -> Any:
        raise RuntimeError("status boom")

    monkeypatch.setattr(importer, "get_import_status", _boom)
    resp = client.get("/api/import-status")
    assert resp.status_code == 200
    assert resp.get_json()["importing"] is False


def test_pause_without_event_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """An active job marker without a pause event reports an error."""
    calls: list[Any] = []
    _collect_emit(monkeypatch, calls)
    sid = "no-event"
    app_module._active_jobs[sid] = object()
    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid=sid))
    app_module.handle_pause_generation()
    assert any(
        c[1] == ("error", {"message": "No active generation to pause"}) for c in calls
    )


def test_generate_progress_after_job_replaced_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Callbacks from a superseded generate job are ignored."""
    _inline_threads(monkeypatch)
    calls: list[Any] = []
    _collect_emit(monkeypatch, calls)
    sid = "gen-replaced"
    state = pipeline_module.PipelineState(topic="t", template_key="zh_wujue")

    class _Fake:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> Any:
            assert on_progress is not None
            on_progress({"step": 1})
            assert on_state is not None
            on_state(state)
            app_module._active_jobs[sid] = object()
            on_progress({"step": 2})
            raise RuntimeError("boom")

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid=sid))
    app_module.handle_generate({"topic": "t", "template_key": "zh_wujue"})
    assert not any("Generation failed" in str(c) for c in calls)


def test_resume_callbacks_after_job_replaced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A superseded resume ignores callbacks, errors and normal results."""
    _inline_threads(monkeypatch)
    calls: list[Any] = []
    _collect_emit(monkeypatch, calls)
    sid = "resume-replaced"
    state = pipeline_module.PipelineState(topic="t", template_key="zh_wujue")

    class _ErrorFake:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def continue_with_feedback(
            self,
            state: Any,
            user_feedback: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> Any:
            assert on_progress is not None
            on_progress({"step": 1})
            assert on_state is not None
            on_state(state)
            app_module._active_jobs[sid] = object()
            on_progress({"step": 2})
            raise RuntimeError("boom")

    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid=sid))
    app_module._active_states[sid] = {"pipeline_state": state, "paused": True}
    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _ErrorFake)
    app_module.handle_resume_generation()
    assert not any("Generation failed" in str(c) for c in calls)

    # Normal completion after replacement is ignored too.
    app_module._active_jobs.clear()
    app_module._active_states[sid] = {"pipeline_state": state, "paused": True}

    class _NormalFake:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def continue_with_feedback(
            self,
            state: Any,
            user_feedback: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> Any:
            app_module._active_jobs[sid] = object()
            return state

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _NormalFake)
    app_module.handle_resume_generation()
    assert not any(c[1] and c[1][0] == "done" for c in calls)


@pytest.mark.parametrize("mode", ["error", "pause", "normal"])
def test_feedback_callbacks_after_job_replaced(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Superseded feedback jobs ignore callbacks and outcomes."""
    from src.pipeline.pipeline import GenerationPaused

    _inline_threads(monkeypatch)
    calls: list[Any] = []
    _collect_emit(monkeypatch, calls)
    sid = f"feedback-{mode}"
    state = pipeline_module.PipelineState(topic="t", template_key="zh_wujue")

    class _Fake:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def continue_with_feedback(
            self,
            state: Any,
            user_feedback: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> Any:
            assert on_progress is not None
            assert on_state is not None
            on_progress({"step": 1})
            on_state(state)
            app_module._active_jobs[sid] = object()
            on_progress({"step": 2})
            on_state(state)
            if mode == "error":
                raise RuntimeError("boom")
            if mode == "pause":
                raise GenerationPaused("p")
            return state

    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid=sid))
    app_module._active_states[sid] = {"pipeline_state": state, "paused": False}
    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    app_module.handle_feedback({"feedback": "more"})
    assert not any("failed" in str(c) for c in calls)


def test_sequence_error_after_job_replaced_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A superseded sequence job does not emit an error."""
    _inline_threads(monkeypatch)
    calls: list[Any] = []
    _collect_emit(monkeypatch, calls)
    sid = "seq-replaced"

    class _FakeSeq:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            on_progress: Any = None,
            template_keys: Any = None,
            cancel_event: Any = None,
        ) -> Any:
            app_module._active_jobs[sid] = object()
            raise RuntimeError("boom")

    monkeypatch.setattr("src.pipeline.sequence.PoemSequencePipeline", _FakeSeq)
    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid=sid))
    app_module.handle_generate_sequence({"topic": "t"})
    assert not any("Sequence generation failed" in str(c) for c in calls)


def test_edit_template_cleanup_after_job_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Template-AI cleanup tolerates its job marker being removed externally."""
    from src.agents import editor_ai
    from src.tools.template_tools import TemplateDraft

    _inline_threads(monkeypatch)
    calls: list[Any] = []
    _collect_emit(monkeypatch, calls)
    sid = "edit-removed"
    draft = TemplateDraft(name="T", language="zh", lines=1)

    class _FakeEditor:
        def __init__(self, _config: Any) -> None:
            pass

        def edit(
            self,
            prompt: str,
            payload: dict[str, Any] | None = None,
            emit: Any = None,
            max_rounds: int = 12,
        ) -> Any:
            app_module._active_jobs.pop(f"template:{sid}", None)
            return editor_ai.EditorResult(draft, False, "done")

    monkeypatch.setattr(editor_ai, "TemplateEditorAI", _FakeEditor)
    monkeypatch.setattr(
        "src.config.get_config",
        lambda: SimpleNamespace(editor={"base_url": "u", "api_key": "k", "model": "m"}),
    )
    monkeypatch.setattr(app_module, "request", SimpleNamespace(sid=sid))
    app_module.handle_edit_template({"prompt": "make", "draft": {}})
    assert not any(c[1] and c[1][0] == "template_ai_done" for c in calls)


def test_custom_template_file_only_collision_returns_conflict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """A pre-existing custom file without a registry entry blocks creation."""
    monkeypatch.setenv("STANZAWEAVER_TEMPLATES_DIR", str(tmp_path))
    (tmp_path / "custom_fileonly.py").write_text("# existing\n", encoding="utf-8")
    status, payload = app_module._create_custom_template(
        name="fileonly",
        language="zh",
        lines=1,
        syllables_per_line=[1],
        alternatives=[[]],
        custom_code="",
    )
    assert status == 409
    assert "already exists" in payload["message"]


def test_route_empty_alternatives_uses_constraints(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty alternatives list falls back to the constraints table."""
    captured: dict[str, Any] = {}

    def _fake_create(**kwargs: Any) -> tuple[int, dict[str, Any]]:
        captured.update(kwargs)
        return 200, {"status": "ok", "message": "ok"}

    monkeypatch.setattr(app_module, "_create_custom_template", _fake_create)
    resp = client.post(
        "/api/templates/custom",
        json={
            "name": "empty-alts",
            "language": "zh",
            "lines": 1,
            "syllables_per_line": [1],
            "constraints": [],
            "alternatives": [],
        },
        headers=_csrf(),
    )
    assert resp.status_code == 200
    assert captured["alternatives"] == [[]]


@pytest.mark.parametrize(
    ("alternatives", "lines", "syllables"),
    [
        ("not-a-list", 1, [1]),
        (["not-a-table"], 1, [1]),
        ([[[], []]], 1, [1]),
        ([[[{}, {}]]], 1, [1]),  # type: ignore[list-item]
        ([[[{"onset": 1}]]], 1, [1]),
    ],
)
def test_validate_constraint_tables_rejects_malformed_shapes(
    alternatives: Any, lines: int, syllables: list[int]
) -> None:
    """The shared constraint validator rejects each malformed table shape."""
    error = app_module._validate_constraint_tables(
        alternatives, lines=lines, syllables_per_line=syllables
    )
    assert error is not None
    assert "constraints" in error.lower()


def test_history_init_tolerates_duplicate_column_and_reraises_other(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """Migration ignores only duplicate-column races and re-raises others."""
    monkeypatch.setattr(app_module, "_HISTORY_DB_PATH", tmp_path / "h.db")

    class _Conn:
        def __init__(self, alter_error: str) -> None:
            self.alter_error = alter_error
            self.closed = False

        def execute(self, sql: str, *_a: Any) -> Any:
            upper = sql.upper()
            if upper.lstrip().startswith("PRAGMA"):
                return []
            if upper.lstrip().startswith("ALTER"):
                raise sqlite3.OperationalError(self.alter_error)
            return []

        def commit(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda *_a, **_k: _Conn("duplicate column name: pinned"),
    )
    app_module._init_history_db()

    monkeypatch.setattr(
        sqlite3,
        "connect",
        lambda *_a, **_k: _Conn("database is locked"),
    )
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        app_module._init_history_db()


def test_history_centered_migration_reports_non_duplicate_errors(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-duplicate error while adding centered is re-raised."""
    monkeypatch.setattr(app_module, "_HISTORY_DB_PATH", tmp_path / "h.db")

    class _Conn:
        def execute(self, sql: str, *_a: Any) -> Any:
            if sql.upper().lstrip().startswith("PRAGMA"):
                return [(0, "pinned")]
            if sql.upper().lstrip().startswith("ALTER"):
                raise sqlite3.OperationalError("database is locked")
            return []

        def commit(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: _Conn())
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        app_module._init_history_db()


def test_main_uses_local_window_url_for_wildcard_and_ipv6(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Desktop URL uses env port and maps wildcard hosts to loopback."""
    urls: list[str] = []

    class _Webview:
        def create_window(self, title: str, url: str, **_kwargs: Any) -> Any:
            urls.append(url)
            return SimpleNamespace(events=None)

        def start(self) -> None:
            pass

    monkeypatch.setitem(sys.modules, "webview", _Webview())
    monkeypatch.setattr(app_module, "start_server", lambda: None)
    monkeypatch.setattr(app_module, "_exit_desktop", lambda: None)
    monkeypatch.setattr(threading, "Thread", lambda *a, **k: _InlineThread())
    monkeypatch.setenv("STANZAWEAVER_HOST", "0.0.0.0")
    monkeypatch.setenv("STANZAWEAVER_PORT", "bad")
    app_module.main()
    assert urls[-1] == "http://127.0.0.1:5000"

    monkeypatch.setenv("STANZAWEAVER_HOST", "::1")
    monkeypatch.setenv("STANZAWEAVER_PORT", "6000")
    app_module.main()
    assert urls[-1] == "http://[::1]:6000"


def test_history_sequence_migration_reraises_non_duplicate_errors(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-duplicate error while adding sequence_json is re-raised."""
    monkeypatch.setattr(app_module, "_HISTORY_DB_PATH", tmp_path / "h.db")

    class _Conn:
        def execute(self, sql: str, *_a: Any) -> Any:
            if sql.upper().lstrip().startswith("PRAGMA"):
                return [(0, "pinned"), (0, "centered")]
            if sql.upper().lstrip().startswith("ALTER"):
                raise sqlite3.OperationalError("database is locked")
            return []

        def commit(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: _Conn())
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        app_module._init_history_db()


def test_history_sort_order_migration_reraises_non_duplicate_errors(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A non-duplicate error while adding sort_order is re-raised."""
    monkeypatch.setattr(app_module, "_HISTORY_DB_PATH", tmp_path / "h.db")

    class _Conn:
        def execute(self, sql: str, *_a: Any) -> Any:
            if sql.upper().lstrip().startswith("PRAGMA"):
                return [(0, "pinned"), (0, "centered"), (0, "sequence_json")]
            if sql.upper().lstrip().startswith("ALTER"):
                raise sqlite3.OperationalError("database is locked")
            return []

        def commit(self) -> None:
            pass

        def close(self) -> None:
            pass

    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: _Conn())
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        app_module._init_history_db()
