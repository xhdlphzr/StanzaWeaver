# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for Italian syllable counting and stress."""

from src.prosody.italian import ItalianAnalyzer


def test_apostrophe_elision_keeps_prefix_syllables() -> None:
    """Elision removes only the apostrophe, not pronounced prefix consonants."""
    analyzer = ItalianAnalyzer()
    assert analyzer.count_syllables_in_word("un'altra") == 3
    assert analyzer.count_syllables_in_word("dell'acqua") == 3
    assert analyzer.count_syllables_in_word("sant'Antonio") == 4
    assert analyzer.count_syllables_in_word("l'amor") == 2


def test_triphthongs_are_single_syllables() -> None:
    """miei/tuoi/suoi/buoi are single-syllable triphthongs."""
    analyzer = ItalianAnalyzer()
    for word in ("miei", "tuoi", "suoi", "buoi"):
        assert analyzer.count_syllables_in_word(word) == 1, word


def test_unstressed_monosyllables_allow_sinalefe() -> None:
    """il/in/con/per/non/del are unstressed particles for sinalefe."""
    analyzer = ItalianAnalyzer()
    assert analyzer.count_syllables("move il") == 2
    assert analyzer.count_syllables("l'amor che move il sole e l'altre stelle") == 11
    assert analyzer.analyze_word("il")[0].attributes["stress"] == ""
    for word in ("sport", "rock", "film", "golf", "nord"):
        assert analyzer.analyze_word(word)[0].attributes["stress"] == "heavy"


def test_italian_standalone_punctuation_is_ignored() -> None:
    """Standalone dash tokens do not create placeholder syllables in lines."""
    analyzer = ItalianAnalyzer()
    assert analyzer.count_syllables("casa - bella") == 4


def test_italian_rhyme_tail_drops_leading_glide_in_triphthongs() -> None:
    """miei/sei and tuoi/noi rhyme because triphthong glides are not in the tail."""
    from src.templates.rhyme import rhyme_keys

    assert rhyme_keys("it", "miei") == rhyme_keys("it", "sei")
    assert rhyme_keys("it", "tuoi") == rhyme_keys("it", "noi")
