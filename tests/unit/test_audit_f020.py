# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for joint variant validation, logging, and F-020 boundaries."""

import logging
from pathlib import Path

import pytest

from src.models.syllable import Syllable
from src.prosody import meter_validator
from src.prosody.meter_validator import MeterValidator


def _cell(tone: str) -> dict[str, object]:
    return {
        "onset": "",
        "nucleus": "",
        "coda": "",
        "attributes": {"tone": tone, "stress": "", "length": ""},
    }


def _syl(tone: str) -> Syllable:
    return Syllable(nucleus="a", attributes={"tone": tone, "stress": "", "length": ""})


class _Template:
    def validate_full(self, poem: list[str], syllables: list[object]) -> list[str]:
        return []


def test_variant_consistency_alternatives_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Alternative tables only accept a combination satisfying one whole table."""
    validator = MeterValidator()
    p, z = _cell("平"), _cell("仄")
    tables = [[[p], [z]], [[z], [p]]]
    variants = [[[_syl("仄")], [_syl("平")]], [[_syl("仄")], [_syl("平")]]]
    assert (
        validator._validate_full_variants(
            _Template(), ["a", "b"], variants, "zh", alternatives=tables
        )
        == []
    )
    monkeypatch.setattr(meter_validator, "MAX_FULL_COMBOS", 1)
    assert (
        validator._validate_full_variants(
            _Template(), ["a", "b"], variants, "zh", alternatives=tables
        )
        != []
    )


def test_variant_filters_fall_back_and_cover_second_inconsistent_combo() -> None:
    """Unmatchable variants fall back to originals and multiple inconsistent combos are handled."""
    validator = MeterValidator()
    p, z = _cell("平"), _cell("仄")
    # Constraints filter has no match: the original variant list is kept.
    variants = [[[_syl("仄")]]]
    assert (
        validator._validate_full_variants(
            _Template(), ["a"], variants, "zh", constraints=[[p]]
        )
        == []
    )
    # Alternatives filter has no match for a line beyond the table length.
    two_lines = [[[_syl("仄")]], [[_syl("仄")]]]
    assert (
        validator._validate_full_variants(
            _Template(), ["a", "b"], two_lines, "zh", alternatives=[[[p]]]
        )
        != []
    )
    # Three lines: first two combos are inconsistent, third matches table 2.
    three = [[[_syl("仄")], [_syl("平")]]] * 3
    tables = [[[p], [z], [p]], [[z], [p], [z]]]
    assert (
        validator._validate_full_variants(
            _Template(), ["a", "b", "c"], three, "zh", alternatives=tables
        )
        == []
    )


def test_setup_logging_success_debug_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover the successful logging initialization branch with mock permissions."""
    from src import logging_setup

    root = logging.getLogger()
    old_handlers = list(root.handlers)
    monkeypatch.setattr(logging_setup, "_configured", False)
    monkeypatch.setattr(logging_setup, "_set_mode", lambda *_a: True)
    try:
        logger = logging_setup.setup_logging(Path(tmp_path), level=logging.DEBUG)
        assert logger.name == "stanzaweaver"
    finally:
        root.handlers[:] = old_handlers
        logging_setup._configured = False
