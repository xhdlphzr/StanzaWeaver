# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Branch coverage tests for pipeline and sequence helpers."""

from __future__ import annotations

from typing import Any

from src.pipeline.pipeline import PipelineState, PoetryPipeline
from src.pipeline.sequence import PoemSequencePipeline, SequenceState


class _StreamWriter:
    """Minimal writer that calls the stream callback twice."""

    def generate_description(
        self, _topic: str, _messages: list[Any], on_stream: Any = None
    ) -> str:
        """Emit an empty and a non-empty fragment quickly."""
        if on_stream is not None:
            on_stream("")
            on_stream("fragment")
        return "description"


def test_update_round_detail_without_poem_or_title() -> None:
    """Existing round entries handle missing poem/title fields."""
    state = PipelineState()
    state.round_details = [
        {"round": 1, "status": "running", "content": "", "poem": [], "title": ""}
    ]
    PoetryPipeline._update_round_detail(
        state, {"round": 1, "round_status": "success", "content": "x"}
    )
    assert state.round_details[0]["status"] == "success"
    assert state.round_details[0]["poem"] == []


def test_step1_stream_throttle_false_branch(monkeypatch: Any) -> None:
    """A quick non-empty stream fragment skips the report branch."""
    pipeline = PoetryPipeline()
    pipeline._on_progress = None
    pipeline._on_state = None
    writer = _StreamWriter()
    monkeypatch.setattr(pipeline, "_get_writer", lambda: writer)
    state = PipelineState(topic="t", template_key="zh_wujue")
    pipeline._run_step1(state, [])
    assert state.description == "description"


def test_sequence_progress_with_missing_fields() -> None:
    """Sequence progress handles absent optional fields without changes."""
    from src.pipeline.sequence import SequencePoemState

    state = SequenceState(
        poems=[SequencePoemState(title="t", template_key="zh_wujue", prompt="p")]
    )
    pipeline = PoemSequencePipeline()
    pipeline._on_progress = None
    pipeline._on_poem_progress(state, 0, {})
    assert state.poems[0].draft == []
