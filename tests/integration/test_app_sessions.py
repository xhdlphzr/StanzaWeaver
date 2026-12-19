# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Socket.IO session/concurrency regression tests for app.py."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest

import app as app_module
import src.pipeline.pipeline as pipeline_module
from src.pipeline.pipeline import GenerationPaused, PipelineState


@pytest.fixture(autouse=True)
def _isolated_session_globals(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Give every test fresh session dictionaries."""
    for name in (
        "_active_states",
        "_active_sequences",
        "_pause_events",
        "_active_jobs",
    ):
        monkeypatch.setattr(app_module, name, {})
    yield


def _sio() -> Any:
    """Return an authenticated Socket.IO test client."""
    return app_module.socketio.test_client(
        app_module.app, auth={"csrf_token": app_module._CSRF_TOKEN}
    )


def _wait_event(sio: Any, name: str, timeout: float = 4.0) -> dict[str, Any]:
    """Wait for and return one named event."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for event in sio.get_received():
            if event.get("name") == name:
                return event  # type: ignore[no-any-return]
        time.sleep(0.01)
    raise AssertionError(f"no socket event: {name}")


def _wait_until(predicate: Callable[[], bool], timeout: float = 4.0) -> None:
    """Poll until a predicate becomes true."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def _no_event(sio: Any, name: str) -> None:
    """Assert no queued event with the given name exists."""
    assert not [e for e in sio.get_received() if e.get("name") == name]


def _disconnect(sio: Any) -> None:
    """Disconnect a test client when it is still connected."""
    if sio.is_connected():
        sio.disconnect()


# --------------------------------------------------------------------------- #
# Origin/CSRF enforcement
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        (None, True),
        ("", True),
        ("http://127.0.0.1:5000", True),
        ("http://localhost:5000", True),
        ("https://[::1]:5000", True),
        ("http://evil.example", False),
        ("http://localhost.evil.example", False),
        ("http://127.0.0.1.evil.example", False),
        ("null", False),
        ("file://localhost", False),
        ("http://user@localhost", False),
        ("http://[::1", False),
    ],
)
def test_socket_origin_allowlist(origin: str | None, allowed: bool) -> None:
    """Only scheme+local-host origins (or absent Origin) are accepted."""
    assert app_module._socket_origin_allowed(origin) is allowed


def test_socketio_rejects_missing_or_bad_auth() -> None:
    """Socket.IO connections need the page's CSRF token."""
    unauth = app_module.socketio.test_client(app_module.app)
    assert not unauth.is_connected()
    wrong = app_module.socketio.test_client(
        app_module.app, auth={"csrf_token": "wrong"}
    )
    assert not wrong.is_connected()
    non_dict = app_module.socketio.test_client(
        app_module.app,
        auth=["bad"],  # type: ignore[arg-type]
    )
    assert not non_dict.is_connected()


def test_socketio_accepts_valid_auth_and_local_origin() -> None:
    """A valid token and local Origin connect; foreign Origin is refused."""
    good = app_module.socketio.test_client(
        app_module.app,
        headers={"Origin": "http://localhost:5000"},
        auth={"csrf_token": app_module._CSRF_TOKEN},
    )
    assert good.is_connected()
    good.disconnect()
    classic = app_module.socketio.test_client(
        app_module.app, auth={"csrf_token": app_module._CSRF_TOKEN}
    )
    assert classic.is_connected()
    classic.disconnect()


def test_socketio_rejects_foreign_origin() -> None:
    """Cross-site handshakes are rejected before a session is created."""
    evil = app_module.socketio.test_client(
        app_module.app,
        headers={"Origin": "http://evil.example"},
        auth={"csrf_token": app_module._CSRF_TOKEN},
    )
    assert not evil.is_connected()


def test_connect_handler_direct_auth_checks() -> None:
    """The connect handler validates auth payloads directly."""
    assert app_module.handle_connect(None) is False
    assert app_module.handle_connect({"csrf_token": "bad"}) is False
    assert app_module.handle_connect({"csrf_token": 1}) is False
    assert app_module.handle_connect({"csrf_token": app_module._CSRF_TOKEN}) is None


# --------------------------------------------------------------------------- #
# Malformed payloads
# --------------------------------------------------------------------------- #
def test_malformed_payloads_get_error_events() -> None:
    """No-payload and non-object events produce error events, never handler crashes."""
    sio = _sio()
    sio.emit("generate")
    assert "Invalid request payload" in str(_wait_event(sio, "error")["args"])
    sio.emit("generate", [])
    assert "Invalid request payload" in str(_wait_event(sio, "error")["args"])
    sio.emit("generate_sequence", "bad")
    assert "Invalid request payload" in str(_wait_event(sio, "error")["args"])
    sio.emit("feedback", ["bad"])
    assert "Invalid request payload" in str(_wait_event(sio, "error")["args"])
    sio.emit("manual_edit", "bad")
    assert "Invalid request payload" in str(_wait_event(sio, "error")["args"])
    sio.emit("edit_template", "bad")
    done = _wait_event(sio, "template_ai_done")
    assert done["args"][0]["status"] == "error"
    assert "Invalid request payload" in done["args"][0]["message"]
    assert app_module._active_jobs == {}
    _disconnect(sio)


# --------------------------------------------------------------------------- #
# Duplicate jobs / busy rejection
# --------------------------------------------------------------------------- #
def test_duplicate_jobs_are_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """While a generation runs, generate/sequence/feedback requests are rejected."""
    release = threading.Event()
    started = threading.Event()

    class _Fake:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            state = PipelineState(topic=topic, template_key=template_key)
            if on_state:
                on_state(state)
            started.set()
            release.wait(4)
            return state

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    sio = _sio()
    try:
        sio.emit("generate", {"topic": "t", "template_key": "zh_wujue"})
        assert started.wait(2)
        sio.emit("generate", {"topic": "t2", "template_key": "zh_wujue"})
        assert "already in progress" in str(_wait_event(sio, "error")["args"])
        sio.emit("generate_sequence", {"topic": "t"})
        assert "already in progress" in str(_wait_event(sio, "error")["args"])
        sio.emit("feedback", {"feedback": "more"})
        assert "already in progress" in str(_wait_event(sio, "error")["args"])
        release.set()
        done = _wait_event(sio, "done")
        assert done["args"][0]["final_poem"] == []
        _wait_until(lambda: not app_module._active_jobs)
    finally:
        release.set()
        _disconnect(sio)


def test_edit_template_busy_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second template-AI request while one is running gets an error event."""
    from src.agents import editor_ai
    from src.tools.template_tools import TemplateDraft

    release = threading.Event()
    started = threading.Event()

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
            started.set()
            release.wait(4)
            draft = TemplateDraft(name="AI模板", language="zh", lines=1)
            draft.syllables_per_line = [2]
            draft.alternatives = [[["平", ""]]]
            return editor_ai.EditorResult(draft, False, "done")

    monkeypatch.setattr(
        "src.config.get_config",
        lambda: SimpleNamespace(editor={"base_url": "u", "api_key": "k", "model": "m"}),
    )
    monkeypatch.setattr(editor_ai, "TemplateEditorAI", _FakeEditor)
    sio = _sio()
    try:
        sio.emit("edit_template", {"prompt": "建一个模板", "draft": {}})
        assert started.wait(2)
        sio.emit("edit_template", {"prompt": "再来一个", "draft": {}})
        busy = _wait_event(sio, "template_ai_done")
        assert busy["args"][0]["status"] == "error"
        assert "already in progress" in busy["args"][0]["message"]
        release.set()
        done = _wait_event(sio, "template_ai_done")
        assert done["args"][0]["status"] == "ok"
        _wait_until(lambda: not app_module._active_jobs)
    finally:
        release.set()
        _disconnect(sio)


# --------------------------------------------------------------------------- #
# Pause / resume
# --------------------------------------------------------------------------- #
def test_pause_then_resume_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pausing emits paused (with centered/language); resume continues and finishes."""
    resume_release = threading.Event()
    resume_started = threading.Event()
    state = PipelineState(
        topic="t",
        template_key="zh_wujue",
        template={"language": "zh", "centered": False},
        draft=["句"],
        title="题",
    )

    class _Fake:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            if on_state:
                on_state(state)
            _wait_until(lambda: bool(pause_event and pause_event.is_set()), 4)
            raise GenerationPaused("paused")

        def continue_with_feedback(
            self,
            state: PipelineState,
            user_feedback: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            assert pause_event is not None
            if on_state:
                on_state(state)
            resume_started.set()
            resume_release.wait(4)
            return state

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    sio = _sio()
    try:
        sio.emit("generate", {"topic": "t", "template_key": "zh_wujue"})
        _wait_until(
            lambda: bool(
                app_module._active_states.get(
                    next(iter(app_module._active_jobs), ""), {}
                ).get("pipeline_state")
            )
        )
        sio.emit("pause_generation")
        requested = _wait_event(sio, "pause_requested")
        assert requested["name"] == "pause_requested"
        paused = _wait_event(sio, "paused")
        payload = paused["args"][0]
        assert payload["centered"] is False
        assert payload["language"] == "zh"
        assert "paused" not in app_module._active_jobs.values()
        _wait_until(lambda: not app_module._pause_events)

        sio.emit("resume_generation")
        assert resume_started.wait(2)
        # A second resume while the first is running is rejected.
        sio.emit("resume_generation")
        assert "already in progress" in str(_wait_event(sio, "error")["args"])
        resume_release.set()
        done = _wait_event(sio, "done")
        assert done["args"][0]["title"] == "题"
        _wait_until(lambda: not app_module._active_jobs)
        assert not app_module._pause_events
    finally:
        resume_release.set()
        _disconnect(sio)


def test_pause_during_feedback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Feedback continuation receives a pause event and can be paused."""
    feedback_calls: list[Any] = []
    state = PipelineState(
        topic="t",
        template_key="zh_wujue",
        template={"language": "zh", "centered": False},
        draft=["句"],
        title="题",
    )

    class _Fake:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            if on_state:
                on_state(state)
            return state

        def continue_with_feedback(
            self,
            state: Any,
            user_feedback: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            feedback_calls.append(pause_event)
            if on_state:
                on_state(state)
            _wait_until(lambda: bool(pause_event and pause_event.is_set()), 4)
            raise GenerationPaused("paused")

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    sio = _sio()
    try:
        sio.emit("generate", {"topic": "t", "template_key": "zh_wujue"})
        _wait_event(sio, "done")
        sio.emit("feedback", {"feedback": "再婉约一些"})
        _wait_until(lambda: bool(feedback_calls))
        assert feedback_calls[0] is not None
        sio.emit("pause_generation")
        assert _wait_event(sio, "pause_requested")["name"] == "pause_requested"
        paused = _wait_event(sio, "paused")
        assert paused["args"][0]["draft"] == ["句"]
        _wait_until(lambda: not app_module._active_jobs)
        assert not app_module._pause_events
    finally:
        _disconnect(sio)


def test_stale_pause_and_resume_after_done(monkeypatch: pytest.MonkeyPatch) -> None:
    """After completion, pause/resume are rejected and no pause event remains."""

    class _Fake:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            state = PipelineState(topic=topic, template_key=template_key)
            if on_state:
                on_state(state)
            return state

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    sio = _sio()
    try:
        sio.emit("generate", {"topic": "t", "template_key": "zh_wujue"})
        _wait_event(sio, "done")
        _wait_until(lambda: not app_module._active_jobs)
        assert not app_module._pause_events
        sio.emit("pause_generation")
        assert "No active generation to pause" in str(_wait_event(sio, "error")["args"])
        sio.emit("resume_generation")
        assert "No paused generation to resume" in str(
            _wait_event(sio, "error")["args"]
        )

        # Even if a stale event exists without a running job, pause is rejected.
        sid = next(iter(app_module._active_states))
        app_module._pause_events[sid] = threading.Event()
        sio.emit("pause_generation")
        assert "No active generation to pause" in str(_wait_event(sio, "error")["args"])
        assert sid not in app_module._active_states or not app_module._active_states[
            sid
        ].get("paused")
    finally:
        _disconnect(sio)


# --------------------------------------------------------------------------- #
# Disconnect cleanup
# --------------------------------------------------------------------------- #
def test_disconnect_mid_generation_is_clean_and_has_no_keyerror(
    monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    """Disconnecting while a pause-aware pipeline runs cancels it cleanly."""
    state = PipelineState(topic="t", template_key="zh_wujue")
    finished = threading.Event()

    class _Fake:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            try:
                if on_state:
                    on_state(state)
                _wait_until(lambda: bool(pause_event and pause_event.is_set()), 4)
                # A late report after disconnect must not raise KeyError.
                if on_state:
                    on_state(state)
                raise GenerationPaused("paused")
            finally:
                finished.set()

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    sio = _sio()
    try:
        with caplog.at_level("ERROR"):
            sio.emit("generate", {"topic": "t", "template_key": "zh_wujue"})
            _wait_until(lambda: bool(app_module._active_states))
            sid = next(iter(app_module._active_states))
            _disconnect(sio)
            assert finished.wait(3)
            time.sleep(0.05)
            assert sid not in app_module._active_states
            assert sid not in app_module._pause_events
            assert sid not in app_module._active_jobs
            assert "KeyError" not in caplog.text
            assert "generate failed" not in caplog.text
    finally:
        _disconnect(sio)


def test_disconnect_with_pipeline_ignoring_pause_does_not_readd_state(
    monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    """A pipeline that finishes after disconnect doesn't resurrect session state."""
    state = PipelineState(topic="t", template_key="zh_wujue")
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()

    class _Fake:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            try:
                if on_state:
                    on_state(state)
                started.set()
                release.wait(4)
                if on_state:
                    on_state(state)
                return state
            finally:
                finished.set()

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    sio = _sio()
    try:
        with caplog.at_level("ERROR"):
            sio.emit("generate", {"topic": "t", "template_key": "zh_wujue"})
            assert started.wait(2)
            sid = next(iter(app_module._active_states))
            _disconnect(sio)
            release.set()
            assert finished.wait(3)
            time.sleep(0.05)
            assert sid not in app_module._active_states
            assert sid not in app_module._active_jobs
            assert sid not in app_module._pause_events
            assert "KeyError" not in caplog.text
            assert "generate failed" not in caplog.text
    finally:
        release.set()
        _disconnect(sio)


def test_disconnect_during_resume_pause_aware(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disconnect while resuming cancels the continuation without emitting."""
    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()
    state = PipelineState(topic="t", template_key="zh_wujue")

    class _Fake:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            if on_state:
                on_state(state)
            return state

        def continue_with_feedback(
            self,
            state: Any,
            user_feedback: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            try:
                if on_state:
                    on_state(state)
                started.set()
                _wait_until(lambda: bool(pause_event and pause_event.is_set()), 4)
                if on_state:
                    on_state(state)
                raise GenerationPaused("paused")
            finally:
                finished.set()

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    sio = _sio()
    try:
        sio.emit("generate", {"topic": "t", "template_key": "zh_wujue"})
        _wait_event(sio, "done")
        _wait_until(lambda: not app_module._active_jobs)
        sid = next(iter(app_module._active_states))
        app_module._active_states[sid]["paused"] = True
        sio.emit("resume_generation")
        assert started.wait(2)
        _disconnect(sio)
        assert finished.wait(3)
        time.sleep(0.05)
        assert sid not in app_module._active_states
        assert sid not in app_module._active_jobs
        assert sid not in app_module._pause_events
    finally:
        release.set()
        _disconnect(sio)


def test_disconnect_during_sequence_cleans_globals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A sequence completing after disconnect is not stored or emitted."""
    from src.pipeline.sequence import SequencePoemState, SequenceState

    release = threading.Event()
    started = threading.Event()
    finished = threading.Event()

    class _FakeSequence:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            on_progress: Any = None,
            template_keys: list[str] | None = None,
            cancel_event: Any = None,
        ) -> SequenceState:
            try:
                if on_progress:
                    on_progress({"title": "t", "poems": []})
                started.set()
                assert cancel_event is not None
                cancel_events.append(cancel_event)
                release.wait(4)
                if on_progress:
                    on_progress({"title": "late", "poems": []})
                return SequenceState(
                    topic=topic,
                    title="t",
                    plan_text="",
                    plan_completed=True,
                    completed=True,
                    ok=True,
                    poems=[
                        SequencePoemState(
                            title="其一",
                            template_key="zh_wujue",
                            prompt="写春",
                            draft=["句"],
                            done=True,
                        )
                    ],
                )
            finally:
                finished.set()

    monkeypatch.setattr("src.pipeline.sequence.PoemSequencePipeline", _FakeSequence)
    cancel_events: list[Any] = []
    sio = _sio()
    try:
        sio.emit("generate_sequence", {"topic": "四季"})
        assert started.wait(2)
        sid = next(iter(app_module._active_jobs))
        _disconnect(sio)
        assert cancel_events and cancel_events[0].is_set()
        release.set()
        assert finished.wait(3)
        time.sleep(0.05)
        assert sid not in app_module._active_sequences
        assert sid not in app_module._active_jobs
        assert sid not in app_module._sequence_cancel_events
    finally:
        release.set()
        _disconnect(sio)


def test_manual_edit_during_generation_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Editing is refused while a generation job is still running."""
    release = threading.Event()
    started = threading.Event()
    state = PipelineState(topic="t", template_key="zh_wujue")

    class _Fake:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def run(
            self,
            topic: str,
            template_key: str,
            on_progress: Any = None,
            on_state: Any = None,
            pause_event: Any = None,
        ) -> PipelineState:
            if on_state:
                on_state(state)
            started.set()
            release.wait(4)
            return state

    monkeypatch.setattr(pipeline_module, "PoetryPipeline", _Fake)
    sio = _sio()
    try:
        sio.emit("generate", {"topic": "t", "template_key": "zh_wujue"})
        assert started.wait(2)
        sio.emit("manual_edit", {"lines": ["句"], "title": "题"})
        assert "still running" in str(_wait_event(sio, "error")["args"])
        release.set()
        _wait_event(sio, "done")
    finally:
        release.set()
        _disconnect(sio)
