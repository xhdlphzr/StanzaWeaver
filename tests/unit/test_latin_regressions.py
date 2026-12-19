# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for Latin consonantal i and line punctuation."""

from src.prosody.latin import LatinAnalyzer


def test_consonantal_i_is_not_a_vowel_nucleus() -> None:
    """Word-initial and intervocalic consonantal i does not add syllables."""
    analyzer = LatinAnalyzer()
    assert len(analyzer.analyze_word("iam")) == 1
    assert len(analyzer.analyze_word("Iunonis")) == 3
    assert len(analyzer.analyze_word("Troiae")) == 2
    assert len(analyzer.analyze_word("Iulius")) == 3
    assert len(analyzer.analyze_word("alius")) == 3
    assert len(analyzer.analyze_word("ibi")) == 2


def test_standalone_latin_punctuation_is_ignored() -> None:
    """Standalone punctuation does not create phantom placeholder syllables."""
    analyzer = LatinAnalyzer()
    assert len(analyzer.analyze_line("arma - virumque")) == len(
        analyzer.analyze_line("arma virumque")
    )
