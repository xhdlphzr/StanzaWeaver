# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for French syllabification and rhyme issues."""

from src.prosody.french import FrenchAnalyzer


def test_bonjour_does_not_duplicate_intervocalic_consonant() -> None:
    """Each consonant belongs to one syllable; text reassembles the word."""
    syls = FrenchAnalyzer().analyze_word("bonjour")
    assert [(s.onset, s.nucleus, s.coda) for s in syls] == [
        ("b", "on", ""),
        ("j", "ou", "r"),
    ]
    assert "".join(s.text for s in syls) == "bonjour"


def test_consonant_cluster_splits_between_coda_and_onset() -> None:
    """A two-consonant cluster splits into previous coda and next onset."""
    syls = FrenchAnalyzer().analyze_word("partir")
    assert [(s.onset, s.nucleus, s.coda) for s in syls] == [
        ("p", "a", "r"),
        ("t", "i", "r"),
    ]


def test_final_mute_e_merges_onset_into_previous_coda() -> None:
    """Dropping a final mute e keeps the intervening consonants in the coda."""
    syls = FrenchAnalyzer().analyze_word("parle")
    assert len(syls) == 1
    assert (syls[0].onset, syls[0].nucleus, syls[0].coda) == ("p", "a", "rl")


def test_pronounced_ent_words_keep_final_syllable() -> None:
    """Common pronounced -ent words are not mistaken for verb endings."""
    analyzer = FrenchAnalyzer()
    assert analyzer.count_syllables_in_word("adolescent") == 4
    assert analyzer.count_syllables_in_word("président") == 3
    assert analyzer.count_syllables_in_word("incident") == 3


def test_client_splits_ien_and_keeps_two_syllables() -> None:
    """Client is cli-ent (two syllables), unlike bien/viens."""
    analyzer = FrenchAnalyzer()
    assert analyzer.count_syllables_in_word("client") == 2
    assert analyzer.count_syllables_in_word("clients") == 2
    assert analyzer.count_syllables_in_word("bien") == 1
    assert analyzer.count_syllables_in_word("viens") == 1


def test_standalone_punctuation_in_line_is_ignored() -> None:
    """A standalone dash does not create a phantom syllable."""
    analyzer = FrenchAnalyzer()
    assert analyzer.count_syllables("chat - ami") == 3
    assert analyzer.count_syllables("chat, ami") == 3


def test_rhyme_key_keeps_pronounced_codas_but_drops_mute_finals() -> None:
    """chat/sac and mer/mets do not rhyme; lit/li and ami/amis still do."""
    analyzer = FrenchAnalyzer()
    assert analyzer.rhyme_key("chat") != analyzer.rhyme_key("sac")
    assert analyzer.rhyme_key("mer") != analyzer.rhyme_key("mets")
    assert analyzer.rhyme_key("lit") == analyzer.rhyme_key("li")
    assert analyzer.rhyme_key("ami") == analyzer.rhyme_key("amis")


def test_rhyme_key_pronounced_final_s_and_final_k_spellings() -> None:
    """Pronounced final s stays distinct; final qu/c both normalize to /k/."""
    analyzer = FrenchAnalyzer()
    assert analyzer.rhyme_key("bus") != analyzer.rhyme_key("bu")
    assert analyzer.rhyme_key("musique") == analyzer.rhyme_key("trafic")
    assert analyzer.rhyme_key("époque") == analyzer.rhyme_key("bloc")
