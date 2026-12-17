# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for the prosody/templates audit fixes."""

from typing import Any, ClassVar

import pytest

from src.models.syllable import Syllable
from src.prosody.chinese import ChineseAnalyzer
from src.prosody.english import EnglishAnalyzer
from src.prosody.french import FrenchAnalyzer
from src.prosody.italian import ItalianAnalyzer
from src.prosody.latin import LatinAnalyzer
from src.prosody.meter_validator import MeterValidator
from src.templates import (
    PoetryTemplate,
    _make_syl,
    _registry,
    register,
)
from src.templates import fr as fr_module
from src.templates import it as it_module
from src.templates.convert import convert_template
from src.templates.en import _en_last_word, _en_rhyme_key
from src.templates.fr import _fr_last_word
from src.templates.it import CanzoneTemplate
from src.templates.la import HendecasyllabusTemplate
from src.templates.rhyme import check_rhyme_scheme, rhyme_keys
from src.templates.structural import check_ci_rules
from src.templates.zh import (
    XiangjianhuanTemplate,
    XijiangyueTemplate,
    _rhyme_key,
)


def _constrained_zh_template(
    line_count: int = 1, syllables: int = 2, tone: str = "平"
) -> dict[str, Any]:
    """Build a one-constraint Chinese template dictionary."""
    return {
        "language": "zh",
        "lines": line_count,
        "syllables_per_line": [syllables] * line_count,
        "syllable_constraints": [
            [_make_syl(attributes={"tone": tone})] + [_make_syl()] * (syllables - 1)
        ]
        * line_count,
    }


def test_validate_line_empty_line_with_constraints_returns_error() -> None:
    """An empty replacement line must fail validation, not raise IndexError."""
    from src.templates.zh import RumenglingTemplate

    result = MeterValidator().validate_line("", 0, RumenglingTemplate().to_dict())
    assert result.passed is False
    assert any("Syllable count mismatch" in e for e in result.errors)


def test_canzone_short_poem_returns_errors() -> None:
    """A short Canzone poem reports line-count errors without crashing."""
    tpl = CanzoneTemplate()
    for count in (0, 1, 12):
        result = MeterValidator().validate(["a"] * count, tpl.to_dict(), tpl)
        assert result.passed is False
        assert any("Line count mismatch" in e for e in result.errors)


def test_zh_line_analysis_uses_contextual_reading() -> None:
    """长大 must not pass a level-tone requirement via the wrong 长 reading."""
    analyzer = ChineseAnalyzer()
    variants = analyzer.analyze_line_variants("长大")
    assert variants
    assert all(v[0].attributes["tone"] == "仄" for v in variants)
    result = MeterValidator().validate(["长大"], _constrained_zh_template())
    assert result.passed is False
    assert any("Line 1 syllable 1 mismatch" in e for e in result.errors)


def test_zh_xing_heteronyms_keep_oblique_readings() -> None:
    """行 must keep all pypinyin heteronyms, including tone-4 readings."""
    variants = ChineseAnalyzer().analyze_word_variants("行")
    readings = {
        (s.onset, s.nucleus, s.coda, s.attributes["tone"]) for v in variants for s in v
    }
    assert ("x", "i", "ng", "仄") in readings
    assert ("h", "a", "ng", "仄") in readings


def test_zh_yu_rhymes_with_qi_not_gu() -> None:
    """鱼/居/去 (ü after j/q/x/y) belong to 齐, not to 姑 like 书."""
    analyzer = ChineseAnalyzer()
    for char in "鱼居去虚雨玉":
        assert _rhyme_key(analyzer.analyze_word(char)[0]) == "齐"
    assert _rhyme_key(analyzer.analyze_word("书")[0]) == "姑"
    errors = check_rhyme_scheme("zh", ["游鱼", "读书"], "AA")
    assert errors


def test_french_silent_ent_verb_endings() -> None:
    """Third-person plural -ent endings are silent."""
    analyzer = FrenchAnalyzer()
    for word in ("parlent", "aiment", "prennent", "chantent", "dansent"):
        assert analyzer.count_syllables_in_word(word) == 1, word
        assert len(analyzer.syllabify_line(word)) == 1, word
    # Non-verbs keep the nasal vowel.
    for word in ("comment", "souvent", "content", "argent", "moment", "vraiment"):
        assert analyzer.count_syllables_in_word(word) == 2, word


def test_latin_mcl_length_and_medial_codas() -> None:
    """Muta cum liquida leaves a short vowel; other clusters split coda/onset."""
    analyzer = LatinAnalyzer()
    patris = analyzer.analyze_word("patris")
    assert patris[0].attributes["length"] == "short"
    assert patris[1].onset == "tr"
    artus = analyzer.analyze_word("artus")
    assert artus[0].coda == "r"
    assert artus[1].onset == "t"
    arma = analyzer.analyze_word("arma")
    assert arma[0].coda == "r"
    assert arma[1].onset == "m"


def test_latin_macron_elision_and_uppercase_marked_vowels() -> None:
    """Long-marked vowels still elide; uppercase marked vowels are vowels."""
    analyzer = LatinAnalyzer()
    assert len(analyzer.analyze_line("puellā amat")) == 4
    assert len(analyzer.analyze_line("puella amat")) == 4
    ama = analyzer.analyze_word("Āma")
    assert len(ama) == 2
    assert ama[0].nucleus == "a"
    assert ama[0].attributes["length"] == "long"


def test_latin_suus_and_suum_are_two_syllables() -> None:
    """suus/suum are su-us/su-um, not one syllable."""
    analyzer = LatinAnalyzer()
    assert len(analyzer.analyze_word("suus")) == 2
    assert len(analyzer.analyze_word("suum")) == 2
    assert len(analyzer.analyze_word("suāvis")) == 2


def test_latin_cui_and_huic_are_monosyllables() -> None:
    """Latin ui is a diphthong after c/h but not in fuimus."""
    analyzer = LatinAnalyzer()
    assert len(analyzer.analyze_word("cui")) == 1
    assert len(analyzer.analyze_word("huic")) == 1
    assert len(analyzer.analyze_word("fuimus")) == 3


def test_hendecasyllable_canonical_dactyl_in_second_foot() -> None:
    """A canonical foot-2 dactyl (positions 3-5 = long-short-short) is valid."""
    template = HendecasyllabusTemplate()
    constraints = template.get_syllable_constraints()
    assert constraints is not None
    assert constraints[0][4]["attributes"]["length"] == "short"
    lengths = [
        "long",
        "short",
        "long",
        "short",
        "short",
        "long",
        "short",
        "long",
        "short",
        "long",
        "short",
    ]
    syls = [Syllable(nucleus="a", attributes={"length": value}) for value in lengths]
    errors = template.validate_full(["a a a a a a a a a a a"], [syls])
    assert not any("Syllable 5" in e for e in errors)
    assert errors == []


def test_italian_rhyme_uses_stressed_vowel_tail() -> None:
    """amore/bere and luna/stella do not rhyme; amore/fiore do."""
    assert rhyme_keys("it", "amore") != rhyme_keys("it", "bere")
    assert rhyme_keys("it", "luna") != rhyme_keys("it", "stella")
    assert rhyme_keys("it", "amore") == rhyme_keys("it", "fiore")
    assert check_rhyme_scheme("it", ["amore", "bere"], "AA")
    assert check_rhyme_scheme("it", ["amore", "fiore"], "AA") == []
    analyzer = ItalianAnalyzer()
    syls = [
        analyzer.analyze_word("amore"),
        analyzer.analyze_word("bere"),
    ]
    errors: list[str] = []
    it_module._check_rhyme_group(syls, [0, 1], "A", errors)
    assert errors


def test_italian_monosyllables_with_two_final_consonants_are_stressed() -> None:
    """sport/rock/film are stressed monosyllables, not unstressed particles."""
    analyzer = ItalianAnalyzer()
    for word in ("sport", "rock", "film", "golf", "nord"):
        assert analyzer.analyze_word(word)[0].attributes["stress"] == "heavy", word


def test_ballade_empty_line_is_reported() -> None:
    """An empty Ballade line fails syllable-count validation."""
    poem = [" ".join(["le"] * 8) for _ in range(28)]
    poem[8] = ""
    tpl = fr_module.BalladeTemplate()
    result = MeterValidator().validate(poem, tpl.to_dict(), tpl)
    assert result.passed is False
    assert any("Line 9" in e and "syllable count" in e for e in result.errors)


def test_rondeau_requires_uniform_8_or_10_syllables() -> None:
    """Rondeau rejects 9-syllable and mixed 8/10 lines; uniform 8/10 pass."""
    tpl = fr_module.RondeauTemplate()
    uniform_8 = [" ".join(["le"] * 8) for _ in range(15)]
    assert MeterValidator().validate(uniform_8, tpl.to_dict(), tpl).passed
    uniform_10 = [" ".join(["le"] * 10) for _ in range(15)]
    assert MeterValidator().validate(uniform_10, tpl.to_dict(), tpl).passed
    mixed = list(uniform_8)
    mixed[1] = " ".join(["le"] * 10)
    result = MeterValidator().validate(mixed, tpl.to_dict(), tpl)
    assert result.passed is False
    assert any("syllable count differs" in e for e in result.errors)
    nine = list(uniform_8)
    nine[0] = " ".join(["le"] * 9)
    result = MeterValidator().validate(nine, tpl.to_dict(), tpl)
    assert result.passed is False
    assert any("8 or 10 syllables" in e for e in result.errors)


def test_ci_structural_rules_report_unable_rhyme_line() -> None:
    """An English light-tone rhyme group cannot pass if one foot has no key."""
    poem = ["happy", "blorf"]
    analyzer = EnglishAnalyzer()
    syls = [analyzer.analyze_line_variants(line)[0] for line in poem]
    rules = {
        "kind": "ci",
        "attribute": "stress",
        "level_value": "heavy",
        "oblique_value": "light",
        "rhyme_groups": [{"lines": [0, 1], "tone": "oblique"}],
        "same_rhyme_groups": [],
        "different_rhyme_groups": [],
        "refrains": [],
        "forbid_three_level_tail_lines": [],
    }
    errors = check_ci_rules("en", poem, syls, rules)
    assert any("Line 2" in e and "rhyme" in e for e in errors)


def test_rhyme_scheme_distinct_checks_singleton_group() -> None:
    """Group A with one line still must be distinct from group B."""
    errors = check_rhyme_scheme("en", ["light", "night", "light"], "ABB", distinct=True)
    assert any("should be distinct" in e for e in errors)


def test_constraint_table_longer_than_line_is_not_satisfied() -> None:
    """A short line cannot satisfy trailing positions by ignoring them."""
    template = {
        "language": "zh",
        "lines": 1,
        "syllables_per_line": [1],
        "syllable_constraints": [
            [_make_syl(attributes={"tone": "平"}), _make_syl(attributes={"tone": "仄"})]
        ],
    }
    result = MeterValidator().validate(["床"], template)
    assert result.passed is False
    assert any("missing" in e for e in result.errors)


def test_english_curly_apostrophe_and_hyphen_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Curly apostrophes and hyphenated compounds are tokenized correctly."""
    prons: dict[str, list[list[str]]] = {
        "i": [["AY1"]],
        "don't": [["D", "OW1", "N", "T"]],
        "know": [["N", "OW1"]],
        "self": [["S", "EH1", "L", "F"]],
        "same": [["S", "EY1", "M"]],
    }
    monkeypatch.setattr(
        EnglishAnalyzer,
        "_get_pronunciations",
        lambda self, word: prons.get(word, []),
    )
    analyzer = EnglishAnalyzer()
    assert len(analyzer.analyze_line_variants("I don’t know")[0]) == 3
    assert len(analyzer.analyze_line_variants("I don't know")[0]) == 3
    assert len(analyzer.analyze_line_variants("self-same")[0]) == 2
    assert rhyme_keys("en", "I don’t") is not None


def test_builtin_last_word_helpers_skip_edge_punctuation() -> None:
    """Trailing separate punctuation and quoting must not hide the last word."""
    assert _en_last_word("light —") == "light"
    assert _en_last_word("He said 'light'") == "light"
    assert _en_rhyme_key("He said 'light'") is not None
    assert _fr_last_word("amour —") == "amour"
    assert _fr_last_word("'amour'") == "amour"


def test_xijiangyue_default_punctuation_uses_commas_on_line_three() -> None:
    """Xijiangyue uses ，。，。 per stanza, not three full stops."""
    lines = ["西江月"] + [f"句{i}" for i in range(1, 9)]
    text = XijiangyueTemplate().format_poem(lines)
    assert "句1，句2。句3，句4。" in text
    assert "句5，句6。句7，句8。" in text
    assert text.split("\n")[1].count("\t") == 2


def test_structural_to_dict_ci_lists_are_independent_copies() -> None:
    """Mutating to_dict() ci structural lists must not alter template constants."""
    first = XiangjianhuanTemplate()
    data = first.to_dict()
    rules = data["structural_rules"]
    assert rules is not None
    rules["rhyme_groups"].append({"lines": [99], "tone": "level"})
    rules["same_rhyme_groups"].append([1, 2])
    rules["different_rhyme_groups"].append([0, 2])
    rules["refrains"].append([0, 1])
    rules["forbid_three_level_tail_lines"].append(99)
    fresh = XiangjianhuanTemplate().to_dict()["structural_rules"]
    assert fresh is not None
    assert len(fresh["rhyme_groups"]) == 3
    assert fresh["same_rhyme_groups"] == [[0, 2]]
    assert fresh["different_rhyme_groups"] == [[0, 1]]
    assert fresh["refrains"] == []
    assert fresh["forbid_three_level_tail_lines"] == [2, 6]


def test_convert_drops_custom_code_with_missing_target_helpers() -> None:
    """Converted code using unavailable `rules.*` helpers is not carried."""

    class _CodeZh(PoetryTemplate):
        """Custom Chinese template whose code uses a zh-only helper."""

        name = "代码模板"
        language = "zh"
        lines = 1
        syllables_per_line: ClassVar[list[int]] = [2]
        custom_code = "errors.extend(rules._check_jinti_full(syllables, [1], 'Rhyme'))"

    register("test_audit_code_zh", _CodeZh())
    try:
        spec, error = convert_template("test_audit_code_zh", "en", {})
    finally:
        _registry.pop("test_audit_code_zh", None)
    assert error is None
    assert spec["code"] == ""
    assert "custom_code" not in spec["carried_rules"]
    assert any("Custom code not carried" in item for item in spec["dropped_rules"])


def test_convert_keeps_custom_code_with_available_target_helpers() -> None:
    """Code using a helper present in the target module remains carried."""

    class _CodeEn(PoetryTemplate):
        """Custom English template using an all-target helper call."""

        name = "Code EN"
        language = "en"
        lines = 1
        syllables_per_line: ClassVar[list[int]] = [2]
        custom_code = "rules._check_stress_count([], [], 1, errors)"

    register("test_audit_code_en", _CodeEn())
    try:
        spec, error = convert_template("test_audit_code_en", "fr", {})
    finally:
        _registry.pop("test_audit_code_en", None)
    # fr has no _check_stress_count, so code is dropped.
    assert error is None
    assert spec["code"] == ""
    assert any("Custom code not carried" in item for item in spec["dropped_rules"])

    register("test_audit_code_en", _CodeEn())
    try:
        same, error = convert_template("test_audit_code_en", "en", {})
    finally:
        _registry.pop("test_audit_code_en", None)
    assert error is None
    assert same["code"] == "rules._check_stress_count([], [], 1, errors)"
    assert "custom_code" in same["carried_rules"]
