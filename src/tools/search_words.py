# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""search_words tool execution: query the vocabulary and return candidates."""

from typing import Any

from ..knowledge.vocabulary import search_words as db_search


def _text(arguments: dict[str, Any], key: str) -> str:
    """Return an optional string argument, treating null as empty."""
    value = arguments.get(key, "")
    if value is None:
        return ""
    return str(value)


def execute_search_words(
    template: dict[str, Any], arguments: dict[str, Any]
) -> dict[str, Any]:
    """Execute candidate-word search.

    Args:
        template: Template dictionary (provides the language).
        arguments: Tool arguments (query / syllable count / positional
            constraints / limit).

    Returns:
        ``{"words": [word dictionary, ...]}``.

    """
    language = str(template.get("language", "zh"))
    query = _text(arguments, "query")
    syllable_count = arguments.get("syllable_count")
    if not isinstance(syllable_count, int):
        syllable_count = None
    onset = _text(arguments, "onset")
    nucleus = _text(arguments, "nucleus")
    coda = _text(arguments, "coda")
    tone = _text(arguments, "tone")
    stress = _text(arguments, "stress")
    length = _text(arguments, "length")
    try:
        limit = max(1, min(int(arguments.get("limit", 20)), 50))
    except TypeError, ValueError, OverflowError:
        limit = 20

    from ..config import get_config

    results = db_search(
        language=language,
        query=query,
        syllable_count=syllable_count,
        onset=onset,
        nucleus=nucleus,
        coda=coda,
        tone=tone,
        stress=stress,
        length=length,
        limit=limit,
        context_capacity=get_config().context_capacity,
    )
    return {"words": results}
