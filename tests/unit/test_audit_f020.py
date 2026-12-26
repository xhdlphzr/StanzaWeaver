# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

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


def test_variant_consistency_alternatives_search(monkeypatch: object) -> None:
    validator = MeterValidator()
    p, z = _cell("平"), _cell("仄")
    tables = [[[p], [z]], [[z], [p]]]
    all_syllables = [[[_syl("仄"), _syl("平")], [_syl("仄"), _syl("平")]]]
    all_syllables = [[_syl("仄"), _syl("平")]] * 2
    # all_syllables shape: one variant list per line
    variants = [[_syl("仄"), _syl("平")], [_syl("仄"), _syl("平")]]
    assert validator._validate_full_variants(_Template(), ["a", "b"], variants, "zh", alternatives=tables) == []
    monkeypatch.setattr(meter_validator, "MAX_FULL_COMBOS", 1)
    assert validator._validate_full_variants(_Template(), ["a", "b"], variants, "zh", alternatives=tables) != []
