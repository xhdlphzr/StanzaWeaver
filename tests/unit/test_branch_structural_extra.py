# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Branch coverage tests for structural rules and meter validation."""

from __future__ import annotations

from typing import Any

from src.prosody.meter_validator import MeterValidator
from src.templates import get
from src.templates.structural import check_ci_rules, check_jinti_rules


def _syl(tone: str = "平") -> Any:
    """Build a minimal syllable-like object."""
    from src.models.syllable import Syllable

    return Syllable(onset="", nucleus="a", coda="", attributes={"tone": tone})


def test_jinti_rhyme_lines_skip_empty_and_missing() -> None:
    """Out-of-range and empty rhyme lines are skipped."""
    rules = {
        "kind": "jinti",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "positions": [1],
        "rhyme_lines": [0, 1, 9, 3],
        "optional_first_rhyme": True,
        "forbid_sanpingwei": False,
        "forbid_guping": False,
    }
    syllables = [[_syl()], [], [_syl()], [_syl()]]
    errors = check_jinti_rules("zh", ["a", "", "c", "d"], syllables, rules)
    assert isinstance(errors, list)


def test_ci_optional_groups_skip_out_of_range() -> None:
    """CI optional group/refrain/tail rules skip missing indices."""
    rules = {
        "kind": "ci",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "rhyme_groups": [
            {"lines": [0, 9], "tone": "level"},
        ],
        "same_rhyme_groups": [[0, 9]],
        "different_rhyme_groups": [[0, 9]],
        "refrains": [[0, 9]],
        "forbid_three_level_tail_lines": [1, 9],
    }
    poem = ["a", "b"]
    syllables = [[_syl()], []]
    errors = check_ci_rules("zh", poem, syllables, rules)
    assert isinstance(errors, list)


def test_validate_line_index_beyond_constraints() -> None:
    """validate_line handles indexes beyond expected and constraint tables."""
    template = {
        "language": "zh",
        "lines": 1,
        "syllables_per_line": [5],
        "syllable_constraints": [],
    }
    validator = MeterValidator()
    assert validator.validate_line("春眠不觉晓", 5, template).passed
    assert validator.validate_line("春眠不觉晓", 0, template).passed

    constrained = {
        "language": "zh",
        "lines": 2,
        "syllables_per_line": [5, 5],
        "syllable_constraints": [[], []],
    }
    result = validator.validate_line("春眠不觉晓", 0, constrained)
    assert result.passed


def test_validate_line_short_constraints() -> None:
    """A constraint table shorter than the line is handled gracefully."""
    template = {
        "language": "zh",
        "lines": 1,
        "syllables_per_line": [5],
        "syllable_constraints": [[{"attributes": {"tone": "平"}}]],
    }
    result = MeterValidator().validate_line("春眠不觉晓", 0, template)
    assert isinstance(result.errors, list)


def test_validate_full_short_variants() -> None:
    """Template validation handles empty and short poems."""
    template = get("zh_wujue")
    template.validate_full([], [])
    template.validate_full(["a"], [[]])


def test_format_short_poems() -> None:
    """Template formatting handles empty/short content and odd line counts."""
    for key in (
        "zh_wujue",
        "zh_qilv",
        "zh_xiangjianhuan",
        "zh_langtaosha",
        "zh_qingpingyue",
    ):
        template = get(key)
        assert isinstance(template.format_poem(["题"]), str)


def test_jinti_structure_empty_lines() -> None:
    """Empty lines are skipped by the jinti structure checker."""
    from src.templates.zh import _check_jinti_structure

    syllables = [[_syl("平")], [], [_syl("仄")], []]
    errors = _check_jinti_structure(syllables)
    assert isinstance(errors, list)


def test_lv_alternation_short_tables() -> None:
    """The 2-4-6 helper handles short constraints and short lines."""
    from src.templates.zh import _check_lv_alternation

    assert _check_lv_alternation([], 0, []) == []
    assert _check_lv_alternation([_syl(), _syl()], 0, [[{}, {}]]) == []
    assert (
        _check_lv_alternation(
            [_syl(), _syl(), _syl()], 0, [[{}, {"attributes": {}}, {}]]
        )
        == []
    )


def test_english_villanelle_short_poem() -> None:
    """Villanelle validation handles a short poem without refrain indices."""
    template = get("en_villanelle")
    template.validate_full(["one", "two", "three"], [[_syl("heavy")]] * 3)


def test_french_refrain_short_poem() -> None:
    """Rondeau/Triolet validation handles missing and mismatched refrains."""
    rondeau = get("fr_rondeau")
    rondeau.validate_full(["", "line", "line", "line", "line"], [[_syl()]] * 5)
    triolet = get("fr_triolet")
    triolet.validate_full(
        ["a", "b", "a", "a", "b", "b", "a", "b"],
        [[_syl()]] * 8,
    )


def test_italian_and_latin_short_poems() -> None:
    """Italian/Latin validation handles empty and short syllable lists."""
    get("it_terza_rima").validate_full(["x"], [[]])
    get("it_ottava_rima").validate_full(["x"], [[]])
    get("it_canzone").validate_full(["x"] * 13, [[] for _ in range(13)])
    for key in ("la_hexameter", "la_distichon", "la_hendecasyllabus"):
        get(key).validate_full(["x"], [[]])


def test_more_template_loops() -> None:
    """Multiple valid/invalid indices exercise loop-back arcs."""
    from src.templates.zh import _check_jinti_structure, _check_lv_alternation

    assert _check_lv_alternation([_syl()] * 5, 0, [[{}]]) == []
    _check_jinti_structure([[_syl("平")]] * 4)

    from src.templates.zh import XiangjianhuanTemplate

    xiang = XiangjianhuanTemplate()
    xiang.format_poem(["题", "句", "句", "句", "句"])


def test_ci_loops_and_optional_rules() -> None:
    """CI checks iterate multiple groups and optional indices."""
    rules = {
        "kind": "ci",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "rhyme_groups": [
            {"lines": [0, 1], "tone": "level"},
            {"lines": [2, 3], "tone": "oblique"},
        ],
        "same_rhyme_groups": [[0, 1], [0, 9]],
        "different_rhyme_groups": [[0, 1], [0, 9]],
        "refrains": [[0, 1], [0, 9]],
        "forbid_three_level_tail_lines": [0, 1, 9],
    }
    poem = ["a", "a", "b", "b"]
    syllables = [[_syl("平")], [_syl("平")], [_syl("仄")], [_syl("仄")]]
    errors = check_ci_rules("zh", poem, syllables, rules)
    assert isinstance(errors, list)


def test_meter_describe_and_short_line() -> None:
    """Empty syllable descriptions and short constraint loops are handled."""
    from src.models.syllable import Syllable
    from src.prosody.meter_validator import MeterValidator

    validator = MeterValidator()
    assert validator._describe_syllable(Syllable()) == "empty"
    template = {
        "language": "zh",
        "lines": 1,
        "syllables_per_line": [5],
        "syllable_constraints": [[{}]],
    }
    validator.validate_line("春眠不觉晓", 0, template)


def test_english_rhyme_tail_branches(monkeypatch: Any) -> None:
    """Rhyme tail extraction iterates pronunciations/stresses."""
    from src.prosody.english import EnglishAnalyzer

    analyzer = EnglishAnalyzer()
    monkeypatch.setattr(
        analyzer,
        "_get_pronunciations",
        lambda _word: [["B", "AE1", "T"], ["B", "AE1", "T"], ["K", "AE0"]],
    )
    assert analyzer.rhyme_tails("bat")


def test_latin_analyzer_branches() -> None:
    """Latin analyzer handles consonantal u and missing syllables."""
    from src.prosody.latin import LatinAnalyzer

    analyzer = LatinAnalyzer()
    analyzer.analyze_word("qu")
    analyzer.analyze_word("")
    analyzer.analyze_line_variants("")


def test_french_rondeau_empty_first_line() -> None:
    """Rondeau refrain comparison skips empty first words."""
    from src.templates.fr import RondeauTemplate

    template = RondeauTemplate()
    template.validate_full(["", "line", "line"], [[], [], []])


def test_latin_template_branches() -> None:
    """Latin pentameter/hendecasyllable validation handles short input."""
    for key in ("la_distichon", "la_hendecasyllabus"):
        template = get(key)
        template.validate_full(["x", "y"], [[], []])
        template.validate_full(["x"], [[]])


def test_empty_format_couplets() -> None:
    """Empty content covers the no-coupled branch in regulated formatting."""
    for key in ("zh_wujue", "zh_wulv", "zh_qilv"):
        assert get(key).format_poem([]) == ""


def test_xiangjianhuan_empty_tail_check() -> None:
    """Xiangjianhuan tail check skips short/missing lines."""
    get("zh_xiangjianhuan").validate_full(["a"], [[]])


def test_latin_hendecasyllable_no_poem() -> None:
    """Hendecasyllable validation handles a missing poem."""
    get("la_hendecasyllabus").validate_full([], [])


def test_meter_multiple_constraint_mismatches() -> None:
    """The constraint loop continues after the first mismatch."""
    template = {
        "language": "zh",
        "lines": 1,
        "syllables_per_line": [5],
        "syllable_constraints": [
            [{"attributes": {"tone": "仄"}}, {"attributes": {"tone": "仄"}}]
        ],
    }
    MeterValidator().validate_line("春眠不觉晓", 0, template)


def test_structural_optional_first_unrhymable() -> None:
    """Optional first rhyme skips a line whose rhyme cannot be determined."""
    rules = {
        "kind": "jinti",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "positions": [1],
        "rhyme_lines": [1],
        "optional_first_rhyme": True,
        "forbid_sanpingwei": False,
        "forbid_guping": False,
    }
    poem = ["!!!", "???"]
    syllables = [[_syl("平")], [_syl("平")]]
    assert check_jinti_rules("zh", poem, syllables, rules) is not None


def test_ci_tail_loop_multiple_lines() -> None:
    """Three-level-tail loop iterates over multiple lines."""
    rules = {
        "kind": "ci",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "rhyme_groups": [],
        "same_rhyme_groups": [],
        "different_rhyme_groups": [],
        "refrains": [],
        "forbid_three_level_tail_lines": [0, 1],
    }
    syllables = [[_syl("平")] * 3, [_syl("平")] * 3]
    errors = check_ci_rules("zh", ["a", "b"], syllables, rules)
    assert errors


def test_french_rondeau_full_length() -> None:
    """A full-length rondeau evaluates the empty-refrain false branch."""
    from src.templates.fr import RondeauTemplate

    poem = [""] + ["line"] * 14
    RondeauTemplate().validate_full(poem, [[] for _ in range(15)])


def test_latin_hendecasyllable_empty_poem() -> None:
    """The hendecasyllable boundary checker handles an empty poem."""
    get("la_hendecasyllabus").validate_full([], [])


def test_structural_rhyme_key_loop(monkeypatch: Any) -> None:
    """Rhyme-key loops handle multiple keys and an unrhymable first line."""
    from src.templates import structural

    calls = {"n": 0}

    def fake_keys(_lang: str, _poem: str, _syls: Any) -> Any:
        calls["n"] += 1
        return {f"zh:{calls['n']}"} if calls["n"] % 2 else None

    monkeypatch.setattr(structural, "rhyme_keys", fake_keys)
    rules = {
        "kind": "jinti",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "positions": [1],
        "rhyme_lines": [0, 1],
        "optional_first_rhyme": True,
        "forbid_sanpingwei": False,
        "forbid_guping": False,
    }
    check_jinti_rules("zh", ["a", "b"], [[_syl("平")], [_syl("平")]], rules)


def test_structural_tail_loop_second_line() -> None:
    """Three-level-tail loop continues to a later matching line."""
    rules = {
        "kind": "ci",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "rhyme_groups": [],
        "same_rhyme_groups": [],
        "different_rhyme_groups": [],
        "refrains": [],
        "forbid_three_level_tail_lines": [0, 1],
    }
    syllables = [[_syl("平")] * 3, [_syl("平")] * 3]
    assert check_ci_rules("zh", ["a", "b"], syllables, rules)


def test_meter_constraint_loop_multiple(monkeypatch: Any) -> None:
    """Constraint mismatch loops over several constrained positions."""
    validator = MeterValidator()
    monkeypatch.setattr(validator, "_line_matches_variant", lambda *_a: False)
    template = {
        "language": "zh",
        "lines": 1,
        "syllables_per_line": [5],
        "syllable_constraints": [
            [{"attributes": {"tone": "平"}}, {"attributes": {"tone": "平"}}]
        ],
    }
    validator.validate_line("春眠不觉晓", 0, template)


def test_latin_elision_and_cluster_branches() -> None:
    """Latin analyzer handles consonant-final words and dotted clusters."""
    from src.prosody.latin import LatinAnalyzer

    analyzer = LatinAnalyzer()
    analyzer.analyze_line("rex bonus")
    analyzer.analyze_word("a.b")


def test_latin_hendecasyllable_empty_poem_with_syllables() -> None:
    """Empty poem with syllable data reaches the boundary-check false branch."""
    get("la_hendecasyllabus").validate_full([], [[_syl("long")] * 11])


def test_structural_optional_none_key(monkeypatch: Any) -> None:
    """Optional-first rhyme handles an unavailable key."""
    from src.templates import structural

    monkeypatch.setattr(structural, "rhyme_keys", lambda *_a: None)
    rules = {
        "kind": "jinti",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "positions": [1],
        "rhyme_lines": [1],
        "optional_first_rhyme": True,
        "forbid_sanpingwei": False,
        "forbid_guping": False,
    }
    check_jinti_rules("zh", ["a", "b"], [[_syl("平")], [_syl("平")]], rules)


def test_structural_tail_false_then_true() -> None:
    """Tail loop covers a non-matching line before a matching one."""
    rules = {
        "kind": "ci",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "rhyme_groups": [],
        "same_rhyme_groups": [],
        "different_rhyme_groups": [],
        "refrains": [],
        "forbid_three_level_tail_lines": [0, 1],
    }
    syllables = [[_syl("平"), _syl("仄"), _syl("平")], [_syl("平")] * 3]
    check_ci_rules("zh", ["a", "b"], syllables, rules)
