# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Branch coverage tests for pipeline, sequence and downloader helpers."""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any

from src import downloader_core as core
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


def _local_header(
    name: str,
    data: bytes,
    *,
    method: int = 8,
    flags: int = 0,
    compressed: int = 0,
    uncompressed: int = 0,
    crc: int = 0,
) -> bytes:
    """Build a local ZIP header plus data."""
    header = struct.pack(
        "<4sHHHHHIIIHH",
        b"PK\x03\x04",
        20,
        flags,
        method,
        0,
        0,
        crc,
        compressed,
        uncompressed,
        len(name.encode("utf-8")),
        0,
    )
    return header + name.encode("utf-8") + data


def test_split_directory_stored_skip_write(tmp_path: Path) -> None:
    """A stored directory entry consumes data without opening a file."""
    archive = tmp_path / "dir-stored.zip"
    archive.write_bytes(_local_header("dir/", b"x", method=0, compressed=1))
    core._extract_split_zip(archive, tmp_path / "out")
    assert (tmp_path / "out" / "dir").is_dir()


def test_split_directory_streamed_skip_write(tmp_path: Path) -> None:
    """A streamed directory entry consumes deflate data without a file handle."""
    compressor = zlib.compressobj(wbits=-15)
    data = compressor.compress(b"") + compressor.flush()
    archive = tmp_path / "dir-stream.zip"
    archive.write_bytes(_local_header("dir/", data, flags=8, compressed=0))
    core._extract_split_zip(archive, tmp_path / "out")
    assert (tmp_path / "out" / "dir").is_dir()


def test_zip64_size_alternatives() -> None:
    """Zip64 size fields handle only-compressed and only-uncompressed cases."""
    one = struct.pack("<QQ", 5, 0)
    only_compressed = struct.pack("<HH", 1, 8) + one[:8]
    assert core._zip64_sizes(only_compressed, 0xFFFFFFFF, 10)[:2] == (10, 5)
    only_uncompressed = struct.pack("<HH", 1, 16) + struct.pack("<QQ", 10, 0)
    assert core._zip64_sizes(only_uncompressed, 5, 0xFFFFFFFF)[:2] == (10, 5)
