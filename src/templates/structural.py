# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Data-driven structural rule validation (carried across language conversion).

The rules of regulated verse (quatrains and regulated poems) used to live only
inside template classes: level/oblique alternation, opposition and adhesion,
tail tones of opening and couplet lines, three level-tone tail, isolated level,
and level-tone rhyme. These rules only depend on "some attribute value"
(level/oblique tones in Chinese, heavy/light in English, ...), so they can be
expressed as a ``structural_rules`` description and validated uniformly by
this module:

    {
        "kind": "jinti",
        "attribute": "tone",          # syllable attribute key
        "level_value": "平",
        "oblique_value": "仄",
        "positions": [1, 3],           # fixed positions to alternate (0-based)
        "rhyme_lines": [1, 3],         # lines that must rhyme (0-based)
        "optional_first_rhyme": True,  # first line rhymes if level_value
        "forbid_sanpingwei": True,     # forbid three level-tone tail
        "forbid_guping": True,          # forbid isolated level
    }

Ci-form rules use a second kind:

    {
        "kind": "ci",
        "attribute": "tone",
        "level_value": "平",
        "oblique_value": "仄",
        "rhyme_groups": [
            {"lines": [0, 1, 2], "tone": "level"},
            {"lines": [3, 4], "tone": "oblique"},
        ],
        "same_rhyme_groups": [[0, 2]],       # group indices that share a rhyme
        "different_rhyme_groups": [[0, 1]],  # group indices that must differ
        "refrains": [[4, 5]],                # line index pairs that repeat
        "forbid_three_level_tail_lines": [2, 6],
    }

During conversion, only ``attribute``/``level_value``/``oblique_value`` are
remapped to the target language's attribute and values; all other fields are
copied verbatim, and the rule then takes effect in the new language.
"""

from typing import Any

from ..models.syllable import Syllable
from .rhyme import rhyme_keys

#: Kinds allowed for structural rules: regulated verse and ci forms.
STRUCTURAL_KINDS: tuple[str, ...] = ("jinti", "ci")

#: Legal keys of a structural-rule dict.
STRUCTURAL_KEYS: tuple[str, ...] = (
    "kind",
    "attribute",
    "level_value",
    "oblique_value",
    "positions",
    "rhyme_lines",
    "optional_first_rhyme",
    "forbid_sanpingwei",
    "forbid_guping",
    "rhyme_groups",
    "same_rhyme_groups",
    "different_rhyme_groups",
    "refrains",
    "forbid_three_level_tail_lines",
)


def _as_int_list(value: Any) -> list[int] | None:
    """Convert an arbitrary value to a list of non-negative integers.

    Args:
        value: Raw value.

    Returns:
        Integer list; None when invalid.

    """
    if not isinstance(value, (list, tuple)):
        return None
    result: list[int] = []
    for item in value:
        try:
            number = int(item)
        except TypeError, ValueError:
            return None
        if number < 0:
            return None
        result.append(number)
    return result


def _normalize_group_pairs(
    value: Any, group_count: int | None
) -> tuple[list[list[int]], str | None]:
    """Normalize a list of index pairs (group relations or refrains).

    Args:
        value: Raw value (None means an empty list).
        group_count: Number of rhyme groups; None when indices are line numbers.

    Returns:
        (Pairs, error message); error is None when valid.

    """
    if value is None:
        return [], None
    if not isinstance(value, (list, tuple)):
        return [], "Expected a list of index pairs"
    pairs: list[list[int]] = []
    for item in value:
        pair = _as_int_list(item)
        if pair is None or len(pair) != 2:
            return [], "Each entry must be a pair of non-negative integers"
        if group_count is not None and any(index >= group_count for index in pair):
            return [], "Rhyme-group index out of range"
        pairs.append(pair)
    return pairs, None


def normalize_structural_rules(
    raw: Any,
    *,
    language: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Validate and normalize structural-rule data (for the template API and AI drafts).

    Args:
        raw: Raw structural rules (may be None).
        language: Optional template language used to enforce its attribute scheme.

    Returns:
        (Normalized rules or None, error message); error is None when valid.

    """
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, "structural_rules must be an object"
    kind = str(raw.get("kind", "")).strip()
    if kind not in STRUCTURAL_KINDS:
        return None, f"Unknown structural rule kind {kind!r}"
    attribute = str(raw.get("attribute", "")).strip()
    level_value = str(raw.get("level_value", "")).strip()
    oblique_value = str(raw.get("oblique_value", "")).strip()
    if not attribute or not level_value or not oblique_value:
        return None, "Structural rules are missing attribute/level_value/oblique_value"
    if language is not None:
        from . import custom_template_schemes

        scheme = custom_template_schemes().get(language)
        if scheme is None:
            return None, f"Unsupported language {language!r} for structural rules"
        expected_attribute, allowed_values = scheme
        if not expected_attribute:
            return None, (
                f"Structural rules are not supported for language {language!r}"
            )
        if attribute != expected_attribute:
            return None, (
                f"Structural rules attribute must be {expected_attribute!r} "
                f"for language {language!r}"
            )
        if level_value not in allowed_values or oblique_value not in allowed_values:
            return None, (
                f"Structural rule values must be in {list(allowed_values)!r} "
                f"for language {language!r}"
            )
        if level_value == oblique_value:
            return None, ("Structural rules level_value and oblique_value must differ")
    if kind == "ci":
        raw_groups = raw.get("rhyme_groups")
        if not isinstance(raw_groups, list) or not raw_groups:
            return None, "Ci structural rules are missing rhyme_groups"
        groups: list[dict[str, Any]] = []
        for raw_group in raw_groups:
            if not isinstance(raw_group, dict):
                return None, "Each ci rhyme group must be an object"
            lines = _as_int_list(raw_group.get("lines"))
            if not lines:
                return None, "Each ci rhyme group needs a non-empty lines list"
            tone = str(raw_group.get("tone", "") or "").strip()
            if tone not in ("", "level", "oblique"):
                return None, "Ci rhyme group tone must be level/oblique or empty"
            groups.append({"lines": lines, "tone": tone})
        same, same_error = _normalize_group_pairs(
            raw.get("same_rhyme_groups"), len(groups)
        )
        if same_error:
            return None, same_error
        different, different_error = _normalize_group_pairs(
            raw.get("different_rhyme_groups"), len(groups)
        )
        if different_error:
            return None, different_error
        refrains, refrain_error = _normalize_group_pairs(raw.get("refrains"), None)
        if refrain_error:
            return None, refrain_error
        tail_lines = _as_int_list(raw.get("forbid_three_level_tail_lines"))
        if tail_lines is None:
            return None, "forbid_three_level_tail_lines must be an integer list"
        return (
            {
                "kind": kind,
                "attribute": attribute,
                "level_value": level_value,
                "oblique_value": oblique_value,
                "rhyme_groups": groups,
                "same_rhyme_groups": same,
                "different_rhyme_groups": different,
                "refrains": refrains,
                "forbid_three_level_tail_lines": tail_lines,
            },
            None,
        )
    positions = _as_int_list(raw.get("positions"))
    rhyme_lines = _as_int_list(raw.get("rhyme_lines"))
    if not positions or not rhyme_lines:
        return None, "Structural rules are missing positions/rhyme_lines"
    return (
        {
            "kind": kind,
            "attribute": attribute,
            "level_value": level_value,
            "oblique_value": oblique_value,
            "positions": positions,
            "rhyme_lines": rhyme_lines,
            "optional_first_rhyme": bool(raw.get("optional_first_rhyme", False)),
            "forbid_sanpingwei": bool(raw.get("forbid_sanpingwei", False)),
            "forbid_guping": bool(raw.get("forbid_guping", False)),
        },
        None,
    )


def _value_at(syllables: list[Syllable], position: int, attribute: str) -> str:
    """Get the attribute value at a fixed position of a line.

    Args:
        syllables: Syllables of one line.
        position: Position (0-based).
        attribute: Attribute key.

    Returns:
        Attribute value; empty string when out of range or unknown.

    """
    if position < 0 or position >= len(syllables):
        return ""
    return str(syllables[position].attributes.get(attribute, "") or "")


def _last_value(syllables: list[Syllable], attribute: str) -> str:
    """Get the attribute value of a line's last syllable.

    Args:
        syllables: Syllables of one line.
        attribute: Attribute key.

    Returns:
        Attribute value; empty string for an empty line.

    """
    if not syllables:
        return ""
    return str(syllables[-1].attributes.get(attribute, "") or "")


def check_jinti_rules(
    language: str,
    poem: list[str],
    syllables: list[list[Syllable]],
    rules: dict[str, Any],
) -> list[str]:
    """Validate a whole poem against data-driven regulated-verse rules.

    Args:
        language: Language code (determines how rhyme keys are computed).
        poem: Poem line texts.
        syllables: Syllables per line.
        rules: Normalized structural rules (see module docstring).

    Returns:
        List of error messages; empty when everything passes.

    """
    errors: list[str] = []
    if not syllables or len(syllables) < 2:
        return errors
    attribute = str(rules.get("attribute", ""))
    level = str(rules.get("level_value", ""))
    oblique = str(rules.get("oblique_value", ""))
    positions = [int(p) for p in rules.get("positions", [])]
    rhyme_lines = [int(p) for p in rules.get("rhyme_lines", [])]
    forbid_sanpingwei = bool(rules.get("forbid_sanpingwei", False))
    forbid_guping = bool(rules.get("forbid_guping", False))
    optional_first_rhyme = bool(rules.get("optional_first_rhyme", False))

    fixed_positions = [
        position
        for position in positions
        if not syllables[0] or position < len(syllables[0])
    ]

    for i, line_syllables in enumerate(syllables):
        if not line_syllables:
            continue
        last_value = _last_value(line_syllables, attribute)
        if forbid_sanpingwei and len(line_syllables) >= 3:
            tail = [
                _value_at(line_syllables, len(line_syllables) - k, attribute)
                for k in (3, 2, 1)
            ]
            if level and tail == [level, level, level]:
                errors.append(
                    f"Line {i + 1} has three level-tone tail: "
                    f"last three syllables are all '{level}'"
                )
        if forbid_guping and level and last_value == level:
            level_count = sum(
                1
                for syl in line_syllables
                if str(syl.attributes.get(attribute, "") or "") == level
            )
            if level_count == 1:
                errors.append(
                    f"Line {i + 1} has isolated level: the level-ending line "
                    f"contains only one '{level}' syllable"
                )

    prev_inner: list[str] | None = None
    for i in range(0, len(syllables) - 1, 2):
        outer = [
            _value_at(syllables[i], position, attribute) for position in fixed_positions
        ]
        inner = [
            _value_at(syllables[i + 1], position, attribute)
            for position in fixed_positions
        ]
        if i >= 2 and syllables[i] and _last_value(syllables[i], attribute) == level:
            errors.append(
                f"Line {i + 1} is a leading line; its last syllable should be "
                f"'{oblique}' but is '{level}'"
            )
        if syllables[i + 1] and _last_value(syllables[i + 1], attribute) == oblique:
            errors.append(
                f"Line {i + 2} is a responding line; its last syllable should be "
                f"'{level}' but is '{oblique}'"
            )

        for j in range(len(fixed_positions) - 1):
            for index, values in ((i, outer), (i + 1, inner)):
                first = values[j] if j < len(values) else ""
                second = values[j + 1] if j + 1 < len(values) else ""
                if first and second and first == second:
                    errors.append(
                        f"Line {index + 1} syllables {fixed_positions[j] + 1} and "
                        f"{fixed_positions[j + 1] + 1} should alternate in "
                        f"level/oblique but are both '{first}'"
                    )
        for j, (first, second) in enumerate(zip(outer, inner)):
            if first and second and first == second:
                errors.append(
                    f"Lines {i + 1} and {i + 2} should oppose: syllable "
                    f"{fixed_positions[j] + 1} should have the opposite "
                    f"level/oblique but both are '{first}'"
                )
        if prev_inner is not None:
            for j, (first, second) in enumerate(zip(prev_inner, outer)):
                if first and second and first != second:
                    errors.append(
                        f"Line {i + 1} should adhere to line {i}: syllable "
                        f"{fixed_positions[j] + 1} should have the same "
                        f"level/oblique but is '{first}' and '{second}'"
                    )
        prev_inner = inner

    rhyme_keys_list: list[tuple[int, set[str]]] = []
    for index in rhyme_lines:
        if index >= len(syllables) or not syllables[index]:
            continue
        last_value = _last_value(syllables[index], attribute)
        if level and last_value != level:
            errors.append(
                f"Line {index + 1} rhyme should be '{level}' but is "
                f"'{last_value or 'unknown'}'"
            )
        text = poem[index] if index < len(poem) else ""
        keys = rhyme_keys(language, text, syllables[index])
        if keys is None:
            errors.append(
                f"Line {index + 1} rhyme cannot be determined from its last syllable"
            )
        else:
            rhyme_keys_list.append((index, keys))
    if (
        optional_first_rhyme
        and syllables
        and syllables[0]
        and level
        and _last_value(syllables[0], attribute) == level
    ):
        text = poem[0] if poem else ""
        keys = rhyme_keys(language, text, syllables[0])
        if keys is None:
            errors.append("Line 1 rhyme cannot be determined from its last syllable")
        else:
            rhyme_keys_list.insert(0, (0, keys))
    if len(rhyme_keys_list) >= 2:
        common = set(rhyme_keys_list[0][1])
        for _, keys in rhyme_keys_list[1:]:
            common &= keys
        if not common:
            details = "; ".join(
                f"line {index + 1} rhymes with "
                f"'{'/'.join(sorted(key.split(':', 1)[-1] for key in keys))}'"
                for index, keys in rhyme_keys_list
            )
            errors.append(
                f"Rhyme mismatch: {details}; they do not rhyme with each other"
            )
    return errors


def _line_rhyme_keys(
    language: str,
    poem: list[str],
    syllables: list[list[Syllable]],
    index: int,
) -> set[str] | None:
    """Return the acceptable rhyme keys of one line (None when unrhymable).

    Args:
        language: Language code.
        poem: Poem line texts.
        syllables: Syllables per line.
        index: 0-based line index.

    Returns:
        Set of rhyme keys or None.

    """
    if index >= len(syllables) or not syllables[index]:
        return None
    text = poem[index] if index < len(poem) else ""
    return rhyme_keys(language, text, syllables[index])


def _ci_group_union(
    language: str,
    poem: list[str],
    syllables: list[list[Syllable]],
    group: dict[str, Any],
) -> set[str]:
    """Return the union of rhyme keys of all rhymable lines in a ci group.

    Args:
        language: Language code.
        poem: Poem line texts.
        syllables: Syllables per line.
        group: Normalized ci rhyme group.

    Returns:
        Union of rhyme-key sets.

    """
    keys: set[str] = set()
    for index in group.get("lines", []):
        line_keys = _line_rhyme_keys(language, poem, syllables, int(index))
        if line_keys:
            keys |= line_keys
    return keys


def check_ci_rules(
    language: str,
    poem: list[str],
    syllables: list[list[Syllable]],
    rules: dict[str, Any],
) -> list[str]:
    """Validate a poem against data-driven ci-form rules.

    Checks each rhyme group's internal rhyme, rhyme-foot tone values,
    same/different rhyme-group relations, refrain repetitions and forbidden
    three-level-tone tails.

    Args:
        language: Language code (determines how rhyme keys are computed).
        poem: Poem line texts.
        syllables: Syllables per line.
        rules: Normalized ci structural rules.

    Returns:
        List of error messages; empty when everything passes.

    """
    errors: list[str] = []
    attribute = str(rules.get("attribute", ""))
    level = str(rules.get("level_value", ""))
    oblique = str(rules.get("oblique_value", ""))
    groups = list(rules.get("rhyme_groups") or [])
    group_unions: list[set[str]] = []
    for group_index, group in enumerate(groups):
        line_sets: list[set[str]] = []
        for index in group.get("lines", []):
            line_index = int(index)
            if line_index >= len(syllables) or not syllables[line_index]:
                continue
            keys = _line_rhyme_keys(language, poem, syllables, line_index)
            if keys is None:
                errors.append(
                    f"Line {line_index + 1} rhyme cannot be determined for "
                    f"rhyme group {group_index + 1}"
                )
                continue
            line_sets.append(keys)
        if len(line_sets) >= 2:
            common = set(line_sets[0])
            for keys in line_sets[1:]:
                common &= keys
            if not common:
                line_numbers = ", ".join(str(int(i) + 1) for i in group["lines"])
                errors.append(
                    f"Rhyme group {group_index + 1} (lines {line_numbers}) "
                    f"does not rhyme"
                )
        group_unions.append(_ci_group_union(language, poem, syllables, group))
        tone = str(group.get("tone", "") or "")
        expected = level if tone == "level" else oblique if tone == "oblique" else ""
        if expected:
            for index in group.get("lines", []):
                line_index = int(index)
                if line_index >= len(syllables) or not syllables[line_index]:
                    continue
                value = _last_value(syllables[line_index], attribute)
                if value and value != expected:
                    errors.append(
                        f"Line {line_index + 1} rhyme should be '{expected}' "
                        f"but is '{value}'"
                    )
    for pair in rules.get("same_rhyme_groups") or []:
        first, second = int(pair[0]), int(pair[1])
        if first < len(group_unions) and second < len(group_unions):
            first_keys = group_unions[first]
            second_keys = group_unions[second]
            if first_keys and second_keys and not (first_keys & second_keys):
                errors.append(
                    f"Rhyme groups {first + 1} and {second + 1} must be in the "
                    f"same rhyme group"
                )
    for pair in rules.get("different_rhyme_groups") or []:
        first, second = int(pair[0]), int(pair[1])
        if (
            first < len(group_unions)
            and second < len(group_unions)
            and group_unions[first] & group_unions[second]
        ):
            errors.append(
                f"Rhyme groups {first + 1} and {second + 1} must be in "
                f"different rhyme groups"
            )
    for pair in rules.get("refrains") or []:
        first, second = int(pair[0]), int(pair[1])
        if first >= len(poem) or second >= len(poem):
            continue
        first_text = poem[first].strip()
        second_text = poem[second].strip()
        if first_text and first_text != second_text:
            errors.append(
                f"Lines {first + 1} and {second + 1} must be identical "
                f"refrains; got '{first_text}' and '{second_text}'"
            )
    for index in rules.get("forbid_three_level_tail_lines") or []:
        line_index = int(index)
        if line_index >= len(syllables):
            continue
        line_syllables = syllables[line_index]
        if not level or len(line_syllables) < 3:
            continue
        tail = [
            _value_at(line_syllables, len(line_syllables) - offset, attribute)
            for offset in (3, 2, 1)
        ]
        if tail == [level, level, level]:
            errors.append(
                f"Line {line_index + 1} ends with three level-tone tail: "
                f"last three syllables are all '{level}'"
            )
    return errors


def check_structural_rules(
    language: str,
    poem: list[str],
    syllables: list[list[Syllable]],
    rules: dict[str, Any],
) -> list[str]:
    """Dispatch data-driven structural rules by their kind.

    Args:
        language: Language code.
        poem: Poem line texts.
        syllables: Syllables per line.
        rules: Normalized structural rules (kind jinti or ci).

    Returns:
        List of error messages; empty when everything passes.

    """
    kind = str(rules.get("kind", ""))
    if kind == "ci":
        return check_ci_rules(language, poem, syllables, rules)
    if kind == "jinti":
        return check_jinti_rules(language, poem, syllables, rules)
    return []
