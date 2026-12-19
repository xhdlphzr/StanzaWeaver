# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Latin syllable analyzer.

- Supports macrons (āēīōūȳ) and breve marks (ăĕĭŏŭ).
- Length determination: dictionary/symbol marks take precedence; without a
  mark, a diphthong (ae/oe/au/eu/ei/ui) is long, and a vowel followed by two or
  more consonants (including across words) is long; everything else is short.
- u after qu/gu/su followed by a vowel is consonantal (quō, lingua, suāvis) and
  does not form a syllable.
"""

import re
import unicodedata
from typing import Any

from ..models.syllable import Syllable
from .base import SyllableAnalyzer

_LONG_MARKERS: dict[str, str] = {
    "ā": "a",
    "ē": "e",
    "ī": "i",
    "ō": "o",
    "ū": "u",
    "ȳ": "y",
    "Ā": "a",
    "Ē": "e",
    "Ī": "i",
    "Ō": "o",
    "Ū": "u",
    "Ȳ": "y",
}
_SHORT_MARKERS: dict[str, str] = {
    "ă": "a",
    "ĕ": "e",
    "ĭ": "i",
    "ŏ": "o",
    "ŭ": "u",
    "y̆": "y",
    "Ă": "a",
    "Ĕ": "e",
    "Ĭ": "i",
    "Ŏ": "o",
    "Ŭ": "u",
}
_VOWELS: set[str] = set("aeiouyAEIOUY") | set(_LONG_MARKERS) | set(_SHORT_MARKERS)
_DIPHTHONGS: set[str] = {
    "ae",
    "oe",
    "au",
    "eu",
    "ei",
    "ui",
    "AE",
    "OE",
    "AU",
    "EU",
    "EI",
    "UI",
}
# Latin stops (muta): next to a liquid (l/r) they form muta cum liquida, which
# counts as only one consonant slot.
# Note: f is a fricative, not a stop, so "fl"/"fr" are not muta cum liquida.
_STOPS: set[str] = set("bcdgkpqt")

# Used only to test whether a word-final/word-initial letter is a vowel (after
# stripping combining marks).
_VOWEL_BASE: set[str] = set("aeiouy")


def _strip_macron(text: str) -> str:
    """Strip combining marks (macron/breve), keeping only ASCII lowercase.

    Used to normalize diphthongs with macrons such as "āe" to "ae" before a
    table lookup.

    Args:
        text: String that may contain combining marks.

    Returns:
        Pure ASCII lowercase form with combining marks removed.

    """
    return "".join(
        c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)
    )


def _is_vowel_char(ch: str) -> bool:
    """Return whether a character is a Latin vowel, ignoring length marks.

    Args:
        ch: Single character.

    Returns:
        True for a/e/i/o/u/y in any case or marked form.

    """
    return _strip_macron(ch).lower() in _VOWEL_BASE


def _is_consonantal_u_start(word: str, i: int) -> bool:
    """Return whether ``word[i:]`` starts a consonantal qu/gu/su cluster.

    In suus/suum the u after s is a vowel, so "su" is not treated as a
    consonantal onset when the next vowel is itself u.

    Args:
        word: Lowercased word.
        i: Candidate index.

    Returns:
        True when the letters at i begin a consonantal u cluster.

    """
    ch = word[i]
    if ch == "q":
        return i + 1 < len(word) and word[i + 1] == "u"
    if ch in "gs":
        return (
            i + 2 < len(word)
            and word[i + 1] == "u"
            and word[i + 2] in _VOWELS
            and word[i + 2] != "u"
        )
    return False


def _is_consonantal_i(word: str, i: int) -> bool:
    """Return whether ``word[i]`` is a consonantal i before a vowel.

    Word-initial i before a vowel (iam, Iunonis) and intervocalic i
    (Troiae, maior) are glides, not vowel nuclei. Other i positions
    (in, alius, ibi) remain vowels.
    """
    if word[i] != "i" or i + 1 >= len(word):
        return False
    if not _is_vowel_char(word[i + 1]):
        return False
    return i == 0 or _is_vowel_char(word[i - 1])


def _cluster_split(units: list[str]) -> tuple[str, str, int]:
    """Split an intervocalic consonant cluster into coda, onset and weight.

    A stop + liquid cluster (muta cum liquida) is an onset of the next
    syllable and one consonant slot. A single consonant is also the next
    onset. Otherwise the first unit closes the previous syllable and the rest
    form the next onset.

    Args:
        units: Consonant units (single letters or qu/gu/su clusters).

    Returns:
        (previous coda, next onset, effective consonant weight).

    """
    if not units:
        return "", "", 0
    if len(units) == 2 and units[0] in _STOPS and units[1] in "lr":
        return "", "".join(units), 1
    if len(units) == 1:
        return "", units[0], 2 if units[0] == "x" else 1
    weight = sum(2 if unit == "x" else 1 for unit in units)
    return units[0], "".join(units[1:]), weight


class LatinAnalyzer(SyllableAnalyzer):
    """Latin syllable analyzer: division + length (marks/diphthongs/consonants)."""

    language = "la"

    def analyze_word(self, word: str) -> list[Syllable]:
        """Analyze the syllables and vowel lengths of a word.

        Syllable = (onset consonants) + vowel nucleus (may be a diphthong) +
        (coda consonants).
        - Consonantal u (qu/gu/su followed by a vowel) forms the whole cluster
          as the onset of the current syllable and does not create a separate
          syllable.
        - muta cum liquida (stop + liquid clusters) is the next syllable's
          onset and counts as one consonant slot; other clusters put their
          first consonant in the previous coda and the rest in the next onset.
        - Length: a macron/diphthong is long; an effective coda of >= 2
          consonant slots is also long (x counts as 2).

        Args:
            word: Latin word (may contain length marks).

        Returns:
            Syllable list (length in attributes["length"]).

        """
        word = word.strip(".,;:!?\"'()[]{}")
        if not word:
            return []
        raw = word.lower()
        entries: list[dict[str, Any]] = []
        pending: list[str] = []
        i = 0
        n = len(raw)
        while i < n:
            ch = raw[i]
            if _is_consonantal_u_start(raw, i):
                pending.append(ch + "u")
                i += 2
                continue
            if _is_consonantal_i(raw, i):
                pending.append(ch)
                i += 1
                continue
            if ch in _VOWELS:
                vowel_base = ch
                is_long = False
                if ch in _LONG_MARKERS:
                    vowel_base = _LONG_MARKERS[ch]
                    is_long = True
                elif ch in _SHORT_MARKERS:
                    vowel_base = _SHORT_MARKERS[ch]
                cand_norm = _strip_macron(ch + raw[i + 1]) if i + 1 < n else ""
                is_ui = cand_norm == "ui"
                ui_allowed = is_ui and pending in (["c"], ["h"])
                if i + 1 < n and cand_norm in _DIPHTHONGS and (not is_ui or ui_allowed):
                    nucleus = cand_norm
                    is_long = True
                    i += 1
                else:
                    nucleus = vowel_base.lower()
                if entries:
                    previous = entries[-1]
                    coda, onset, weight = _cluster_split(pending)
                    previous["after"] = pending
                    previous["coda"] = coda
                    previous["weight"] = weight
                else:
                    onset = "".join(pending)
                entries.append(
                    {
                        "onset": onset,
                        "nucleus": nucleus,
                        "base_long": is_long,
                        "after": [],
                        "coda": "",
                        "weight": 0,
                    }
                )
                pending = []
                i += 1
            else:
                if ch not in " .-":
                    pending.append(ch)
                i += 1

        if not entries:
            return [
                Syllable(
                    nucleus="?", attributes={"tone": "", "stress": "", "length": ""}
                )
            ]
        last_entry = entries[-1]
        last_entry["after"] = pending
        last_entry["coda"] = "".join(pending)
        last_entry["weight"] = sum(2 if unit == "x" else 1 for unit in pending)
        return [
            Syllable(
                onset=entry["onset"],
                nucleus=entry["nucleus"],
                coda=entry["coda"],
                attributes={
                    "tone": "",
                    "stress": "",
                    "length": (
                        "long"
                        if entry["base_long"] or entry["weight"] >= 2
                        else "short"
                    ),
                },
            )
            for entry in entries
        ]

    def analyze_line(self, text: str) -> list[Syllable]:
        """Analyze a whole line (cross-word length and Latin elision included).

        Cross-word length: if the final vowel of a word is followed by >= 2
        consonants at the start of the next word, it is long.
        Elision: when the preceding word ends in a vowel (or m) and the next
        word starts with a vowel (or h), the preceding word's final syllable is
        swallowed, reducing the syllable count by one.

        Args:
            text: One line of Latin text.

        Returns:
            Syllable list.

        """
        words = [w for w in re.split(r"[^A-Za-zāēīōūȳăĕĭŏŭĀĒĪŌŪȲĂĔĬŎŬ'-]+", text) if w]
        result: list[Syllable] = []
        m = len(words)
        for wi, w in enumerate(words):
            syls = self.analyze_word(w)
            if not syls:
                continue
            if len(syls) == 1 and syls[0].nucleus == "?":
                continue
            elided = False
            if wi + 1 < m:
                last_char = w[-1].lower()
                if _is_vowel_char(last_char) or last_char == "m":
                    nxt_word = words[wi + 1].lower()
                    nstart_char = next((c for c in nxt_word if c.isalpha()), "")
                    if _is_vowel_char(nstart_char) or nxt_word.startswith("h"):
                        elided = True
            if elided:
                # Elision: the preceding word's final vowel (or m) is swallowed
                # by the next word's initial vowel/h, removing one syllable.
                syls = syls[:-1]
            elif wi + 1 < m:
                lead = self._leading_consonant_count(words[wi + 1])
                if lead >= 2:
                    syls[-1].attributes["length"] = "long"
            result.extend(syls)
        return result

    @staticmethod
    def _leading_consonant_count(w: str) -> int:
        """Count the effective consonant slots in a word-initial consonant run.

        x counts as 2, u in qu/gu/su is consonantal, and muta cum liquida counts
        as only 1.

        Args:
            w: Latin word.

        Returns:
            Number of effective consonant slots; 0 when there is no leading
            consonant.

        """
        w = w.strip(".,;:!?\"'()[]{}").lower()
        n = len(w)
        i = 0
        cons: list[str] = []
        while i < n and w[i] not in _VOWELS:
            ch = w[i]
            if ch in "qgs" and i + 2 < n and w[i + 1] == "u" and w[i + 2] in _VOWELS:
                cons.append(ch + "u")
                i += 2
                continue
            cons.append(ch)
            i += 1
        eff = 0
        for c in cons:
            eff += 2 if c == "x" else 1
        if len(cons) == 2 and cons[0][0] in _STOPS and cons[1][0] in "lr":
            eff = 1
        return eff

    def analyze_line_variants(self, line: str) -> list[list[Syllable]]:
        """Return whole-line division variants (standard division only).

        In standard Latin scansion muta cum liquida merges into one beat, so
        only the standard division is returned.

        Args:
            line: One line of Latin verse.

        Returns:
            Variant list containing only the standard division.

        """
        return [self.analyze_line(line)]
