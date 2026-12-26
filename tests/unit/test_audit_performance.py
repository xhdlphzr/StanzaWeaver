# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for performance audit findings."""

from __future__ import annotations

import time

import pytest

from src.models.syllable import Syllable
from src.prosody.meter_validator import MeterValidator
from src.templates import en as en_module
from src.templates.en import ShakespeareSonnetTemplate


def test_english_variant_search_reuses_rhyme_lookups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The 2^14 sonnet search computes each line's rhyme key only once."""
    calls: list[str] = []

    def _tails(word: str) -> list[str]:
        calls.append(word)
        return ["SAME1"]

    monkeypatch.setattr(en_module._EN_ANALYZER, "rhyme_tails", _tails)
    poem = [f"line{i} word{i}" for i in range(14)]
    heavy = Syllable(attributes={"stress": "heavy"})
    light = Syllable(attributes={"stress": "light"})
    first = [heavy] * 3 + [light] * 7
    second = [heavy] * 2 + [light] * 8
    all_syllables: list[list[list[Syllable]]] = [[first, second] for _ in range(14)]
    template = ShakespeareSonnetTemplate()
    started = time.perf_counter()
    errors: list[str] = MeterValidator()._validate_full_variants(
        template, poem, all_syllables, "en"
    )
    elapsed = time.perf_counter() - started
    assert len(calls) == len(poem)
    assert errors
    assert errors == template.validate_full(poem, [first] * 14)
    assert elapsed < 10.0
