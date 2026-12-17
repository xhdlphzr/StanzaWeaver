# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for pause/resume, history, checker outages and tool handling."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from src.agents import base as base_module
from src.agents import checker_ai, editor_ai
from src.agents.architect_ai import SequenceArchitect
from src.agents.checker_ai import CheckerAI
from src.agents.writer_ai import COMPRESS_THRESHOLD, WriterAI
from src.pipeline.pipeline import (
    GenerationPaused,
    PipelineState,
    PoetryPipeline,
)
from src.prosody.meter_validator import ValidationResult
from src.templates import get as get_template
from src.tools import template_tools

CATALOG: list[dict[str, Any]] = [
    {
        "key": "zh_wujue",
        "name": "五言绝句",
        "display_name": "五言绝句（汉语）",
        "lines": 4,
        "syllables_per_line": [5, 5, 5, 5],
    }
]


def _make_writer() -> tuple[WriterAI, MagicMock]:
    """Create a WriterAI with a mocked LLMClient."""
    with patch("src.agents.base.OpenAI", MagicMock()):
        writer = WriterAI(
            {"base_url": "http://127.0.0.1:1/v1", "api_key": "k", "model": "m"}
        )
    chat = MagicMock()
    chat.count_tokens.return_value = 0
    object.__setattr__(writer, "client", chat)
    return writer, chat


def _make_checker() -> tuple[CheckerAI, MagicMock]:
    """Create a CheckerAI with a mocked LLMClient."""
    with patch("src.agents.base.OpenAI", MagicMock()):
        checker = CheckerAI(
            {"base_url": "http://127.0.0.1:1/v1", "api_key": "k", "model": "m"}
        )
    chat = MagicMock()
    object.__setattr__(checker, "client", chat)
    return checker, chat


def _call(
    name: str, arguments: Any = None, cid: str = "c1", **extra: Any
) -> dict[str, Any]:
    """Build one tool-call dictionary."""
    return {
        "id": cid,
        "name": name,
        "arguments": {} if arguments is None else arguments,
        **extra,
    }


def _response(*calls: dict[str, Any], content: str = "") -> dict[str, Any]:
    """Build one assistant response carrying tool calls."""
    return {"role": "assistant", "content": content, "tool_calls": list(calls)}


class _PassChecker(CheckerAI):
    """Checker stubbing a passing review and recording calls."""

    def __init__(self) -> None:
        self.calls = 0

    def check(
        self,
        poem: list[str],
        template: dict[str, Any],
        user_prompt: str = "",
        user_feedback: str = "",
    ) -> dict[str, Any]:
        self.calls += 1
        return {"pass": True, "suggestions": ""}


class _StateWriter(WriterAI):
    """Writer stub that mutates the message list and can pause at chosen phases."""

    def __init__(
        self,
        pause_event: threading.Event | None = None,
        pause_phase: str | None = None,
    ) -> None:
        self.pause_event = pause_event
        self.pause_phase = pause_phase
        self.description_calls = 0
        self.draft_calls = 0
        self.refine_calls: list[dict[str, Any]] = []
        self._paused = False
        self._draft_pause_seen = False

    def generate_description(
        self, topic: str, messages: list[dict[str, Any]], on_stream: Any = None
    ) -> str:
        self.description_calls += 1
        messages.append({"role": "marker", "content": "HISTORY_STEP1"})
        if self.pause_phase == "description" and self.pause_event is not None:
            self.pause_event.set()
        return "DESC"

    def generate_draft(
        self,
        description: str,
        template: dict[str, Any],
        messages: list[dict[str, Any]],
        template_obj: Any = None,
        on_stream: Any = None,
        pause: Any = None,
    ) -> tuple[list[str], str, list[str], str]:
        self.draft_calls += 1
        messages.append({"role": "marker", "content": "HISTORY_STEP2"})
        if self.pause_phase == "after_draft" and self.pause_event is not None:
            self.pause_event.set()
        if self.pause_phase == "during_draft" and not self._draft_pause_seen:
            self._draft_pause_seen = True
            assert self.pause_event is not None
            self.pause_event.set()
            if pause is not None:
                pause()
        return ["line1", "line2"], "Title", [], "draft detail"

    def refine(
        self,
        description: str,
        poem: list[str],
        template: dict[str, Any],
        messages: list[dict[str, Any]],
        template_obj: Any = None,
        feedback: str = "",
        on_step: Any = None,
        on_stream: Any = None,
        start_round: int = 0,
        title: str = "",
        punctuation: list[str] | None = None,
        pause: Any = None,
    ) -> tuple[list[str], list[dict[str, Any]], str, int, str, list[str]]:
        self.refine_calls.append(
            {
                "poem": list(poem),
                "title": title,
                "start_round": start_round,
                "history": [m.get("content") for m in messages],
            }
        )
        messages.append({"role": "marker", "content": "HISTORY_REFINE"})
        round_number = start_round + 1
        if on_step is not None:
            on_step(
                {
                    "poem": ["line1", "line2"],
                    "title": "Title",
                    "punctuation": [],
                    "last_tool": "submit",
                    "last_result": {},
                    "detail": "refine detail",
                    "stream_text": "",
                    "round": round_number,
                    "round_status": "success",
                    "round_detail": "refine detail",
                }
            )
        if (
            self.pause_phase == "refine"
            and self.pause_event is not None
            and not self._paused
        ):
            self._paused = True
            self.pause_event.set()
            if pause is not None:
                pause()
        return (
            ["line1", "line2"],
            [],
            "refine detail",
            1,
            "Title",
            list(punctuation or []),
        )


def _pipeline(writer: Any, checker: Any) -> PoetryPipeline:
    """Create a pipeline with injected agents."""
    pipeline = PoetryPipeline(
        writer_config={"base_url": "x", "api_key": "x", "model": "x"},
        checker_config={"base_url": "x", "api_key": "x", "model": "x"},
    )
    pipeline.writer = writer
    pipeline.checker = checker
    return pipeline


# --------------------------------------------------------------------------- #
# Pause / resume / message history
# --------------------------------------------------------------------------- #
def test_resume_after_step1_pause_generates_draft_before_refine() -> None:
    """A pause between Steps 1 and 2 must resume at Step 2, not Step 3."""
    event = threading.Event()
    writer = _StateWriter(event, "description")
    pipeline = _pipeline(writer, _PassChecker())
    captured: dict[str, PipelineState] = {}
    with pytest.raises(GenerationPaused):
        pipeline.run(
            "topic",
            "zh_wujue",
            pause_event=event,
            on_state=lambda state: captured.__setitem__("state", state),
        )
    state = captured["state"]
    assert state.current_step == 1
    assert state.draft == []
    assert state.description == "DESC"

    resumed_writer = _StateWriter()
    resumed = _pipeline(resumed_writer, _PassChecker()).continue_with_feedback(
        state, ""
    )
    assert resumed_writer.draft_calls == 1
    assert resumed_writer.refine_calls[0]["poem"] == ["line1", "line2"]
    assert resumed.draft == ["line1", "line2"]
    assert resumed.checker_pass is True


def test_pause_after_step2_preserves_step_messages_on_resume() -> None:
    """Pausing after Step 2 keeps Step 1 and Step 2 conversation history."""
    event = threading.Event()
    writer = _StateWriter(event, "after_draft")
    pipeline = _pipeline(writer, _PassChecker())
    captured: dict[str, PipelineState] = {}
    with pytest.raises(GenerationPaused):
        pipeline.run(
            "topic",
            "zh_wujue",
            pause_event=event,
            on_state=lambda state: captured.__setitem__("state", state),
        )
    state = captured["state"]
    assert "HISTORY_STEP1" in [m.get("content") for m in state.messages]
    assert "HISTORY_STEP2" in [m.get("content") for m in state.messages]

    resumed_writer = _StateWriter()
    resumed = _pipeline(resumed_writer, _PassChecker()).continue_with_feedback(
        state, ""
    )
    assert "HISTORY_STEP1" in resumed_writer.refine_calls[0]["history"]
    assert resumed_writer.draft_calls == 0
    assert resumed.checker_pass is True


def test_pause_inside_refine_preserves_history_and_next_round_number() -> None:
    """Paused refine history survives and resume starts at the next round."""
    event = threading.Event()
    writer = _StateWriter(event, "refine")
    pipeline = _pipeline(writer, _PassChecker())
    captured: dict[str, PipelineState] = {}
    with pytest.raises(GenerationPaused):
        pipeline.run(
            "topic",
            "zh_wujue",
            pause_event=event,
            on_state=lambda state: captured.__setitem__("state", state),
        )
    state = captured["state"]
    assert state.refine_rounds == 1
    assert [r["round"] for r in state.round_details] == [1]
    assert "HISTORY_REFINE" in [m.get("content") for m in state.messages]

    resumed_writer = _StateWriter()
    resumed = _pipeline(resumed_writer, _PassChecker()).continue_with_feedback(
        state, ""
    )
    assert resumed_writer.refine_calls[0]["start_round"] == 1
    assert [r["round"] for r in resumed.round_details] == [1, 2]
    assert resumed_writer.refine_calls[0]["history"].count("HISTORY_REFINE") == 1
    assert resumed.checker_pass is True


def test_pause_during_draft_resume_does_not_duplicate_step2_messages() -> None:
    """An interrupted Step 2 restarts cleanly without duplicating its prompt history."""
    event = threading.Event()
    writer = _StateWriter(event, "during_draft")
    pipeline = _pipeline(writer, _PassChecker())
    captured: dict[str, PipelineState] = {}
    with pytest.raises(GenerationPaused):
        pipeline.run(
            "topic",
            "zh_wujue",
            pause_event=event,
            on_state=lambda state: captured.__setitem__("state", state),
        )
    state = captured["state"]
    assert state.draft == []

    resumed_writer = _StateWriter()
    resumed = _pipeline(resumed_writer, _PassChecker()).continue_with_feedback(
        state, ""
    )
    assert resumed_writer.description_calls == 0
    assert resumed_writer.draft_calls == 1
    assert resumed_writer.refine_calls[0]["poem"] == ["line1", "line2"]
    assert [m.get("content") for m in resumed.messages].count("HISTORY_STEP2") == 1
    assert resumed.checker_pass is True


def test_pause_before_any_step_still_reports_state_and_resume_runs_all_steps() -> None:
    """A pre-set pause reports the initial state; resume starts at Step 1."""
    event = threading.Event()
    event.set()
    pipeline = _pipeline(_StateWriter(), _PassChecker())
    states: list[PipelineState] = []
    with pytest.raises(GenerationPaused):
        pipeline.run("topic", "zh_wujue", pause_event=event, on_state=states.append)
    assert states
    assert states[0].current_step == 1
    assert states[0].draft == []

    writer = _StateWriter()
    resumed = _pipeline(writer, _PassChecker()).continue_with_feedback(states[0], "")
    assert writer.description_calls == 1
    assert writer.draft_calls == 1
    assert writer.refine_calls[0]["poem"] == ["line1", "line2"]
    assert resumed.topic == "topic"


def test_resume_clears_old_verdict_and_formatted_poem() -> None:
    """Starting feedback refinement resets the previous pass verdict and output."""
    event = threading.Event()
    state = PipelineState(
        topic="topic",
        template_key="zh_wujue",
        template=get_template("zh_wujue").to_dict(),
        description="DESC",
        draft=["line1", "line2"],
        title="Title",
        checker_pass=True,
        checker_suggestions="old pass",
        formatted_poem="OLD FORMATTED",
        final_poem=["Title", "line1", "line2"],
        refine_rounds=1,
    )
    writer = _StateWriter(event, "refine")
    pipeline = _pipeline(writer, _PassChecker())
    captured: dict[str, PipelineState] = {}
    with pytest.raises(GenerationPaused):
        pipeline.continue_with_feedback(
            state,
            "make it softer",
            pause_event=event,
            on_state=lambda live: captured.__setitem__("state", live),
        )
    live = captured["state"]
    assert live.checker_pass is False
    assert live.checker_suggestions == ""
    assert live.formatted_poem == ""
    assert live.final_poem == []


# --------------------------------------------------------------------------- #
# Writer: refine history, rollback, compression, tool handling
# --------------------------------------------------------------------------- #
def test_refine_prompt_contains_current_draft_context() -> None:
    """The writer sees the current draft even when older history says otherwise."""
    writer, chat = _make_writer()
    chat.chat.return_value = _response(_call("submit", {"title": "标题"}))
    writer.validator = MagicMock()
    writer.validator.validate.return_value = ValidationResult(passed=True)
    messages = [
        {"role": "assistant", "content": "OLD_LINE"},
    ]
    writer.refine(
        "desc",
        ["NEW_LINE"],
        {"language": "zh", "lines": 1},
        messages,
        title="标题",
        punctuation=["。"],
    )
    sent = chat.chat.call_args.args[0]
    rendered = json.dumps(sent, ensure_ascii=False)
    assert "NEW_LINE" in rendered
    assert "[Current poem draft]" in rendered
    current_message = [
        m for m in sent if "[Current poem draft]" in str(m.get("content"))
    ]
    assert current_message
    assert "NEW_LINE" in current_message[-1]["content"]


def test_rejected_submit_does_not_mutate_current_poem_or_title() -> None:
    """A failed submit leaves state unchanged and validates the original draft next."""
    writer, chat = _make_writer()
    initial = ["good1", "good2"]
    chat.chat.side_effect = [
        _response(_call("submit", {"title": "BAD TITLE", "poem": ["bad1"]})),
        _response(_call("submit", {"title": "OK TITLE"})),
    ]
    writer.validator = MagicMock()
    writer.validator.validate.side_effect = [
        ValidationResult(passed=False, errors=["bad poem"]),
        ValidationResult(passed=True),
    ]
    steps: list[dict[str, Any]] = []
    poem, _history, _detail, rounds, title, _punct = writer.refine(
        "desc",
        initial,
        {"language": "zh", "lines": 2},
        [],
        title="ORIGINAL TITLE",
        on_step=steps.append,
    )
    submit_steps = [step for step in steps if step.get("last_tool") == "submit"]
    assert submit_steps
    rejected_steps = [step for step in submit_steps if step["round"] == 1]
    assert rejected_steps
    assert all(step["poem"] == initial for step in rejected_steps)
    assert all(step["title"] == "ORIGINAL TITLE" for step in rejected_steps)
    assert writer.validator.validate.call_args_list[1].args[0] == initial
    assert poem == initial
    assert title == "OK TITLE"
    assert rounds == 2


def test_accepted_modify_is_recorded_in_history() -> None:
    """The final accepted modify round is appended to writer messages."""
    writer, chat = _make_writer()
    chat.chat.return_value = _response(
        _call("modify", {"modify_type": "line", "line": 0, "content": "new"})
    )
    writer.validator = MagicMock()
    writer.validator.validate.return_value = ValidationResult(passed=True)
    messages: list[dict[str, Any]] = []
    with patch("src.agents.writer_ai.execute_modify", return_value={"poem": ["new"]}):
        poem, _history, _detail, _rounds, _title, _punct = writer.refine(
            "desc", ["old"], {"language": "zh", "lines": 1}, messages
        )
    assert poem == ["new"]
    assistant = [
        m for m in messages if m.get("role") == "assistant" and m.get("tool_calls")
    ]
    tool_messages = [m for m in messages if m.get("role") == "tool"]
    assert len(assistant) == 1
    assert [m["tool_call_id"] for m in tool_messages] == ["c1"]
    assert "poem" in json.loads(tool_messages[0]["content"])


def test_accepted_submit_is_recorded_in_history() -> None:
    """A passing submit assistant/tool exchange is kept for future rounds."""
    writer, chat = _make_writer()
    chat.chat.return_value = _response(_call("submit", {"title": "T", "poem": ["new"]}))
    writer.validator = MagicMock()
    writer.validator.validate.return_value = ValidationResult(passed=True)
    messages: list[dict[str, Any]] = []
    poem, _history, _detail, _rounds, _title, _punct = writer.refine(
        "desc", ["old"], {"language": "zh", "lines": 1}, messages
    )
    assert poem == ["new"]
    assistant = [
        m for m in messages if m.get("role") == "assistant" and m.get("tool_calls")
    ]
    tool_messages = [m for m in messages if m.get("role") == "tool"]
    assert len(assistant) == 1
    assert [m["tool_call_id"] for m in tool_messages] == ["c1"]
    assert json.loads(tool_messages[0]["content"])["status"] == "submitted"


def test_compression_prompt_contains_history_and_description() -> None:
    """Compression sends the old conversation and topic description to the summarizer."""
    writer, chat = _make_writer()
    chat.count_tokens.return_value = COMPRESS_THRESHOLD
    chat.chat.return_value = {"content": "SUMMARY", "tool_calls": []}
    messages = [
        {"role": "user", "content": "UNIQUE_ORIGINAL_REQUIREMENT"},
        {"role": "assistant", "content": "OLD_ASSISTANT_REPLY"},
    ]
    writer._check_and_compress(
        messages,
        "UNIQUE_DESCRIPTION",
        ["CURRENT_POEM_LINE"],
        {"language": "zh", "lines": 1},
    )
    prompt = json.dumps(chat.chat.call_args.args[0], ensure_ascii=False)
    assert "UNIQUE_ORIGINAL_REQUIREMENT" in prompt
    assert "OLD_ASSISTANT_REPLY" in prompt
    assert "UNIQUE_DESCRIPTION" in prompt
    assert "CURRENT_POEM_LINE" in prompt
    assert len(messages) == 2
    assert "SUMMARY" in messages[0]["content"]


def test_generate_description_swallows_stream_callback_errors() -> None:
    """A failing UI stream callback must not abort description generation."""
    writer, chat = _make_writer()

    def fake_stream(
        messages: list[dict[str, Any]], on_chunk: Any = None
    ) -> dict[str, Any]:
        assert on_chunk is not None
        on_chunk("chunk")
        return {"role": "assistant", "content": "chunk", "tool_calls": []}

    chat.chat_stream.side_effect = fake_stream
    messages: list[dict[str, Any]] = []

    def bad_callback(_text: str) -> None:
        raise RuntimeError("UI callback failed")

    description = writer.generate_description("topic", messages, on_stream=bad_callback)
    assert description == "chunk"
    assert messages[-1]["role"] == "assistant"


def test_generate_draft_pause_callback_stops_retry_loop() -> None:
    """generate_draft checks its pause callback between model attempts."""
    writer, chat = _make_writer()
    event = threading.Event()

    def fake_chat(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        event.set()
        return _response(_call("submit", {"title": "T", "poem": ["x"]}))

    chat.chat.side_effect = fake_chat

    def pause() -> None:
        if event.is_set():
            raise GenerationPaused("paused")

    with pytest.raises(GenerationPaused):
        writer.generate_draft(
            "desc",
            {"language": "zh", "lines": 1},
            [],
            pause=pause,
        )
    assert chat.chat.call_count == 1


def test_pipeline_passes_pause_callback_to_generate_draft() -> None:
    """Step 2 receives the pipeline pause callback and can interrupt it."""

    class _DraftPauseWriter(_StateWriter):
        def generate_draft(
            self,
            description: str,
            template: dict[str, Any],
            messages: list[dict[str, Any]],
            template_obj: Any = None,
            on_stream: Any = None,
            pause: Any = None,
        ) -> tuple[list[str], str, list[str], str]:
            if pause is None:
                raise AssertionError("generate_draft did not receive a pause callback")
            raise GenerationPaused("paused during draft")

    writer = _DraftPauseWriter()
    pipeline = _pipeline(writer, _PassChecker())
    with pytest.raises(GenerationPaused):
        pipeline.run("topic", "zh_wujue")


# --------------------------------------------------------------------------- #
# Checker outage / verdict validation
# --------------------------------------------------------------------------- #
def test_checker_persistent_call_error_raises_unavailable() -> None:
    """A broken checker endpoint raises after bounded retries, not pass=False."""
    checker, chat = _make_checker()
    chat.chat.side_effect = RuntimeError("checker down")
    with pytest.raises(RuntimeError) as exc_info:
        checker.check(["line"], {"language": "zh", "lines": 1})
    assert getattr(checker_ai, "CheckerUnavailable", RuntimeError) is type(
        exc_info.value
    )
    assert chat.chat.call_count == 3


def test_checker_transient_error_then_valid_verdict() -> None:
    """A transient checker failure is retried internally."""
    checker, chat = _make_checker()
    chat.chat.side_effect = [
        RuntimeError("temporary"),
        _response(_call("submit", {"pass": True, "suggestions": ""})),
    ]
    result = checker.check(["line"], {"language": "zh", "lines": 1})
    assert result["pass"] is True
    assert chat.chat.call_count == 2


def test_checker_string_pass_is_rejected_and_retried() -> None:
    """A string 'false' is not a valid boolean verdict and must be retried."""
    checker, chat = _make_checker()
    chat.chat.side_effect = [
        _response(_call("submit", {"pass": "false", "suggestions": "no"})),
        _response(_call("submit", {"pass": False, "suggestions": "no"})),
    ]
    result = checker.check(["line"], {"language": "zh", "lines": 1})
    assert result == {"pass": False, "suggestions": "no"}
    assert chat.chat.call_count == 2
    second_messages = chat.chat.call_args_list[1].args[0]
    assert any(m.get("role") == "tool" for m in second_messages)


def test_checker_no_verdict_raises_after_retries() -> None:
    """Repeated replies without a verdict raise instead of returning pass=False."""
    checker, chat = _make_checker()
    chat.chat.return_value = {"role": "assistant", "content": "chat", "tool_calls": []}
    with pytest.raises(RuntimeError):
        checker.check(["line"], {"language": "zh", "lines": 1})
    assert chat.chat.call_count == 3


def test_checker_malformed_submit_arguments_are_retried() -> None:
    """Malformed submit arguments become a tool error, not a final fail verdict."""
    checker, chat = _make_checker()
    chat.chat.side_effect = [
        _response(_call("submit", {}, parse_error="Invalid JSON tool arguments")),
        _response(_call("submit", {"pass": True})),
    ]
    result = checker.check(["line"], {"language": "zh", "lines": 1})
    assert result["pass"] is True
    assert chat.chat.call_count == 2


def test_pipeline_propagates_checker_outage_without_rerunning_writer() -> None:
    """A checker failure aborts instead of feeding it back as poem criticism."""

    class _ExplodingChecker(CheckerAI):
        def __init__(self) -> None:
            pass

        def check(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            raise checker_ai.CheckerUnavailable("checker unavailable")

    class _GuardWriter(_StateWriter):
        def refine(self, *args: Any, **kwargs: Any) -> Any:
            if self.refine_calls:
                raise AssertionError("writer was re-run after checker failure")
            return super().refine(*args, **kwargs)

    writer = _GuardWriter()
    pipeline = _pipeline(writer, _ExplodingChecker())
    states: list[PipelineState] = []
    with pytest.raises(RuntimeError) as exc_info:
        pipeline.run("topic", "zh_wujue", on_state=states.append)
    assert getattr(checker_ai, "CheckerUnavailable", RuntimeError) is type(
        exc_info.value
    )
    assert len(writer.refine_calls) == 1
    assert states
    assert states[-1].checker_pass is False
    assert "checker unavailable" in states[-1].checker_suggestions


# --------------------------------------------------------------------------- #
# Tool payload validation
# --------------------------------------------------------------------------- #
def test_llm_chat_marks_bad_tool_arguments() -> None:
    """Invalid JSON and non-object JSON are reported via parse_error."""
    with patch("src.agents.base.OpenAI", MagicMock()):
        client = base_module.LLMClient("http://127.0.0.1:1/v1", "k", "m")
    fake = MagicMock()
    client.client = fake

    def parse(raw: Any) -> dict[str, Any]:
        tool = SimpleNamespace(
            id="c1", function=SimpleNamespace(name="submit", arguments=raw)
        )
        message = SimpleNamespace(content="", reasoning_content=None, tool_calls=[tool])
        fake.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=message)]
        )
        result = client.chat([{"role": "user", "content": "x"}])
        tool_call: dict[str, Any] = result["tool_calls"][0]
        return tool_call

    invalid = parse("not-json")
    assert invalid["arguments"] == {}
    assert "parse_error" in invalid
    non_object = parse('["a"]')
    assert non_object["arguments"] == {}
    assert "parse_error" in non_object
    missing = parse(None)
    assert missing["arguments"] == {}
    assert "parse_error" in missing
    valid = parse('{"pass": true}')
    assert valid["arguments"] == {"pass": True}
    assert "parse_error" not in valid


def test_extract_tool_arguments_rejects_non_dict_payload() -> None:
    """Agent-side validation rejects direct non-dict arguments as well."""
    args, error = base_module.extract_tool_arguments(
        {"id": "c1", "name": "submit", "arguments": ["bad"]}
    )
    assert args == {}
    assert error is not None
    args, error = base_module.extract_tool_arguments(
        {"id": "c1", "name": "submit", "arguments": {"pass": True}}
    )
    assert args == {"pass": True}
    assert error is None


def test_writer_refine_rejects_malformed_tool_arguments() -> None:
    """A malformed submit arguments payload is not accepted as an empty submit."""
    writer, chat = _make_writer()
    chat.chat.side_effect = [
        _response(_call("submit", {}, parse_error="Invalid JSON tool arguments")),
        _response(_call("submit", {"title": "T"})),
    ]
    writer.validator = MagicMock()
    writer.validator.validate.return_value = ValidationResult(passed=True)
    poem, history, _detail, rounds, _title, _punct = writer.refine(
        "desc", ["line"], {"language": "zh", "lines": 1}, []
    )
    assert poem == ["line"]
    assert rounds == 2
    assert "error" in history[0]["result"]
    assert writer.validator.validate.call_count == 1


def test_writer_refine_skips_tools_after_accepted_submit() -> None:
    """A tool call following an accepted submit gets a skipped result."""
    writer, chat = _make_writer()
    chat.chat.return_value = _response(
        _call("submit", {"title": "T"}),
        _call(
            "modify", {"modify_type": "line", "line": 0, "content": "changed"}, cid="c2"
        ),
    )
    writer.validator = MagicMock()
    writer.validator.validate.return_value = ValidationResult(passed=True)
    messages: list[dict[str, Any]] = []
    with patch("src.agents.writer_ai.execute_modify") as modify:
        poem, _history, _detail, _rounds, _title, _punct = writer.refine(
            "desc", ["line"], {"language": "zh", "lines": 1}, messages
        )
    assert poem == ["line"]
    modify.assert_not_called()
    tools = [m for m in messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tools] == ["c1", "c2"]
    assert json.loads(tools[1]["content"])["status"] == "skipped"


def test_generate_draft_parses_all_tool_calls_and_ignores_description_history() -> None:
    """Unknown tools get responses; Step 1 prose is never used as a draft."""
    writer, chat = _make_writer()
    responses = [
        _response(_call("unknown_tool", {}, cid="bad")),
        _response(_call("submit", {"title": "T"}, cid="s1")),
        _response(_call("submit", {"title": "T", "poem": ["good"]}, cid="s2")),
    ]
    calls: list[list[dict[str, Any]]] = []

    def fake_chat(messages: list[dict[str, Any]], tools: Any = None) -> dict[str, Any]:
        calls.append([dict(m) for m in messages])
        return responses.pop(0)

    chat.chat.side_effect = fake_chat
    writer.validator = MagicMock()
    writer.validator.validate_count_only.return_value = ValidationResult(passed=True)
    messages = [{"role": "assistant", "content": "DESCRIPTION_LINE"}]
    poem, _title, _punct, _detail = writer.generate_draft(
        "desc", {"language": "zh", "lines": 1}, messages
    )
    assert poem == ["good"]
    assert len(calls) == 3
    second_call = calls[1]
    assert [m.get("role") for m in second_call[-2:]] == ["assistant", "tool"]
    assistant_calls = second_call[-2]["tool_calls"]
    assert [tc["id"] for tc in assistant_calls] == ["bad"]
    assert json.loads(second_call[-1]["content"])["error"]
    third_call = calls[2]
    assert [m.get("role") for m in third_call[-2:]] == ["assistant", "tool"]
    first_submit_result = json.loads(third_call[-1]["content"])
    assert "error" in first_submit_result
    assert "DESCRIPTION_LINE" not in str(first_submit_result)


def test_generate_draft_multiple_submits_get_all_tool_replies() -> None:
    """Parallel submit calls keep one assistant message and one reply per id."""
    writer, chat = _make_writer()
    chat.chat.return_value = _response(
        _call("submit", {"title": "T", "poem": ["first"]}, cid="s1"),
        _call("submit", {"title": "T", "poem": ["second"]}, cid="s2"),
    )
    writer.validator = MagicMock()
    writer.validator.validate_count_only.return_value = ValidationResult(passed=True)
    messages: list[dict[str, Any]] = []
    poem, _title, _punct, _detail = writer.generate_draft(
        "desc", {"language": "zh", "lines": 1}, messages
    )
    assert poem == ["first"]
    assistants = [m for m in messages if m.get("role") == "assistant"]
    tools = [m for m in messages if m.get("role") == "tool"]
    assert len(assistants) == 1
    assert [m["tool_call_id"] for m in tools] == ["s1", "s2"]


def test_generate_draft_uses_only_current_step_history_as_fallback() -> None:
    """The no-poem submit fallback may use a draft from this Step 2, not Step 1."""
    writer, chat = _make_writer()
    chat.chat.side_effect = [
        {"role": "assistant", "content": "CURRENT_STEP_POEM", "tool_calls": []},
        _response(_call("submit", {"title": "T"})),
    ]
    writer.validator = MagicMock()
    writer.validator.validate_count_only.return_value = ValidationResult(passed=True)
    messages: list[dict[str, Any]] = []
    poem, _title, _punct, _detail = writer.generate_draft(
        "desc", {"language": "zh", "lines": 1}, messages
    )
    assert poem == ["CURRENT_STEP_POEM"]


# --------------------------------------------------------------------------- #
# Architect and template tools
# --------------------------------------------------------------------------- #
def test_architect_plan_completes_on_final_allowed_round() -> None:
    """A complete plan made entirely in the last round is not discarded."""
    with patch("src.agents.architect_ai.LLMClient"):
        architect = SequenceArchitect({"base_url": "x", "api_key": "k", "model": "m"})
    chat = MagicMock()
    chat.chat.return_value = _response(
        _call("set_sequence_title", {"title": "四季"}, cid="1"),
        _call("add_poem", {"title": "春", "template_key": "zh_wujue"}, cid="2"),
        _call("set_poem_prompt", {"index": 0, "prompt": "写春"}, cid="3"),
    )
    architect.client = chat
    plan = architect.plan("topic", catalog=CATALOG, max_rounds=1)
    assert plan.completed is True
    assert plan.title == "四季"
    assert plan.poems[0].prompt == "写春"


def test_architect_marks_parse_error_tool_call_as_error() -> None:
    """Malformed planning-tool arguments become an error result, not an empty call."""
    with patch("src.agents.architect_ai.LLMClient"):
        architect = SequenceArchitect({"base_url": "x", "api_key": "k", "model": "m"})
    chat = MagicMock()
    chat.chat.side_effect = [
        _response(
            _call(
                "set_sequence_title",
                {"title": "四季"},
                cid="1",
                parse_error="Invalid JSON tool arguments",
            )
        ),
        {"role": "assistant", "content": "", "tool_calls": []},
    ]
    architect.client = chat
    plan = architect.plan("topic", catalog=CATALOG, max_rounds=2)
    assert plan.completed is False
    assert "Invalid JSON tool arguments" in plan.log


def test_set_template_info_error_leaves_draft_unchanged() -> None:
    """A bad language must not leave a partially applied template name."""
    draft = template_tools.TemplateDraft(name="Old", language="en")
    result = template_tools.execute_set_template_info(
        draft, {"name": "New", "language": "xx"}
    )
    assert "error" in result
    assert draft.name == "Old"
    assert draft.language == "en"


def test_editor_rejects_malformed_submit_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed arguments cannot submit an already-named editor draft."""
    stub = MagicMock()
    stub.chat.side_effect = [
        _response(
            _call("submit_template", {}, parse_error="Invalid JSON tool arguments")
        ),
        {"role": "assistant", "content": "done", "tool_calls": []},
    ]

    class _Client:
        assistant_to_message = staticmethod(base_module.LLMClient.assistant_to_message)

        def __init__(self, **kwargs: Any) -> None:
            self.chat = stub.chat

    monkeypatch.setattr(editor_ai, "LLMClient", _Client)
    agent = editor_ai.TemplateEditorAI({"base_url": "x", "api_key": "k", "model": "m"})
    events: list[dict[str, Any]] = []
    result = agent.edit("配置", {"name": "x"}, emit=events.append, max_rounds=2)
    assert result.submitted is False
    assert not any(
        event.get("type") == "tool"
        and event.get("result", {}).get("status") == "submitted"
        for event in events
    )


def test_generate_draft_rejects_parse_error_submit() -> None:
    """A malformed submit in Step 2 is rejected before draft validation."""
    writer, chat = _make_writer()
    chat.chat.side_effect = [
        _response(
            _call("submit", {"title": "T"}, parse_error="arguments must be an object")
        ),
        _response(_call("submit", {"title": "T", "poem": ["ok"]})),
    ]
    writer.validator = MagicMock()
    writer.validator.validate_count_only.return_value = ValidationResult(passed=True)
    poem, _title, _punct, _detail = writer.generate_draft(
        "desc", {"language": "zh", "lines": 1}, []
    )
    assert poem == ["ok"]
