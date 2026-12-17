# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Data model: word entry.

Representation of one word entry in the vocabulary database (SQLite): text,
language, syllable segmentation, and meaning. Chinese and English imports each
take one record; polyphonic characters get one record per reading.
"""

from dataclasses import dataclass, field
from typing import Any

from .syllable import Syllable

SyllableInput = Syllable | dict[str, Any]


def _text(value: Any) -> str:
    """Convert a JSON value to text, treating ``None`` as an empty string.

    Args:
        value: Raw value from a deserialized dictionary.

    Returns:
        The string form, or ``""`` for None.

    """
    return "" if value is None else str(value)


@dataclass
class Word:
    """A word entry.

    Attributes:
        text: Entry text (uppercased for English, kept as-is for Chinese).
        language: Language code (zh/en/it/fr/la).
        syllables: Syllable segmentation list.
        meaning: Meaning (Chinese entries come from CC-CEDICT).

    """

    text: str
    language: str
    syllables: list[Syllable] = field(default_factory=list)
    meaning: str = ""

    @property
    def syllable_count(self) -> int:
        """Return the number of syllables.

        Returns:
            Length of the ``syllables`` list.

        """
        return len(self.syllables)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the word to a dictionary (with syllables as dicts).

        Returns:
            ``{"text": ..., "language": ..., "syllables": [...], "meaning": ...}``.

        """
        return {
            "text": self.text,
            "language": self.language,
            "syllables": [s.to_dict() for s in self.syllables]
            if self.syllables
            else [],
            "meaning": self.meaning,
        }

    @classmethod
    def from_dict(cls, d: Any) -> Word:
        """Rebuild a word entry from a dictionary (inverse of :meth:`to_dict`).

        Args:
            d: Dictionary produced by ``to_dict()``.

        Returns:
            The reconstructed Word instance.

        """
        if not isinstance(d, dict):
            d = {}
        syllables: list[Syllable] = []
        raw_syllables = d.get("syllables", [])
        if not isinstance(raw_syllables, list):
            raw_syllables = []
        for s in raw_syllables:
            if isinstance(s, Syllable):
                syllables.append(s)
            elif isinstance(s, dict):
                syllables.append(Syllable.from_dict(s))
        return cls(
            text=_text(d.get("text")),
            language=_text(d.get("language")),
            syllables=syllables,
            meaning=_text(d.get("meaning")),
        )
