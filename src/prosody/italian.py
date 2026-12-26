# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Italian syllable analyzer.

- Orthographic syllable division (digraphs read together) plus heuristic word
  stress: a final stressed vowel (città, perché, virtù) or a consonant-final
  word (amor) -> last syllable stressed; otherwise -> penultimate syllable
  stressed (the most common stress position in Italian).
  Note: the few words stressed on the antepenultimate syllable (sdrucciole)
  cannot be determined from spelling; this is a known limitation.
- syllabify_line handles line-level sinalefe (the final vowel of a word and the
  initial vowel of the next are read as one syllable) and elision apostrophes
  (l'amor -> amor), used for hendecasyllable counting.
"""

import re

from ..models.syllable import Syllable
from .base import SyllableAnalyzer

_VOWELS: set[str] = set("aeiouàèéìòóùAEIOUÀÈÉÌÒÓÙ")
_DIPHTHONGS: set[str] = {
    "ia",
    "ie",
    "io",
    "iu",
    "ua",
    "ue",
    "uo",
    "ui",
    "ai",
    "ei",
    "oi",
    "au",
    "eu",
    "ou",
}
_TRIPHTHONGS: set[str] = {"iei", "uoi"}
_ACCENTED_VOWELS: set[str] = set("àèéìòóù")
_APOSTROPHE_RE = re.compile(r"['’]")
_UNSTRESSED_CONSONANT_MONOSYLLABLES: frozenset[str] = frozenset(
    {
        "ad",
        "al",
        "col",
        "con",
        "dal",
        "del",
        "ed",
        "il",
        "in",
        "nel",
        "non",
        "od",
        "per",
        "sul",
        "un",
    }
)
_WORD_SPLIT_RE = re.compile(r"[^a-zA-ZàèéìòóùÀÈÉÌÒÓÙ0-9'’\-]+")
#: Rising diphthongs: the stress falls on the second vowel, so the leading
#: glide is not part of the rhyme tail (fiore -> "ore", like amore).
_ASCENDING_DIPHTHONGS: frozenset[str] = frozenset(
    {"ia", "ie", "io", "iu", "ua", "ue", "uo", "ui"}
)


def rhyme_tail(syllables: list[Syllable]) -> str:
    """Return the Italian rhyme tail from the last stressed vowel to line end.

    The tail includes the stressed nucleus (minus a leading glide in a rising
    diphthong), its coda and all following syllables. When no syllable is
    marked stressed, the last syllable is used.

    Args:
        syllables: Syllables of one line.

    Returns:
        Rhyme tail string; empty when there are no syllables.

    """
    if not syllables:
        return ""
    stress_idx = len(syllables) - 1
    for idx in range(len(syllables) - 1, -1, -1):
        if syllables[idx].attributes.get("stress") == "heavy":
            stress_idx = idx
            break
    syl = syllables[stress_idx]
    nucleus = syl.nucleus
    if nucleus in _ASCENDING_DIPHTHONGS or nucleus in _TRIPHTHONGS:
        nucleus = nucleus[1:]
    tail = nucleus + syl.coda
    tail += "".join(s.nucleus + s.coda for s in syllables[stress_idx + 1 :])
    return tail


class ItalianAnalyzer(SyllableAnalyzer):
    """Italian syllable analyzer: division, stress heuristic, line-level sinalefe."""

    language = "it"

    @staticmethod
    def _match_nucleus(word: str, i: int) -> tuple[str, int]:
        """Match a single vowel, diphthong or triphthong at index i."""
        for length in (3, 2):
            if i + length <= len(word):
                chunk = word[i : i + length]
                groups = _TRIPHTHONGS if length == 3 else _DIPHTHONGS
                if chunk in groups and not any(ch in _ACCENTED_VOWELS for ch in chunk):
                    return chunk, length
        return word[i], 1

    def count_syllables_in_word(self, word: str) -> int:
        """Return the syllable count of a word (digraphs merged, stress splits).

        When either character of a candidate i/u digraph carries an accent mark
        (à è é ì ò ó ù), the pair is not merged and counts as two syllables
        (hiatus).

        Args:
            word: Italian word.

        Returns:
            Syllable count (at least 1).

        """
        word = _APOSTROPHE_RE.sub("", word.lower().strip(".,;:!?\"'()[]{}"))
        if not word:
            return 0
        i = 0
        n = len(word)
        count = 0
        while i < n:
            if word[i] in _VOWELS:
                count += 1
                _nucleus, step = self._match_nucleus(word, i)
                i += step - 1
            i += 1
        return count if count > 0 else 1

    def _syllabify_word(self, word: str) -> list[Syllable]:
        """Divide a word into syllables and mark stress (heuristic).

        The i/u carrying a stressed vowel (e.g. ì) does not form a digraph with
        the following vowel; it splits into two syllables instead. The stress
        position is decided by :meth:`_mark_word_stress`.

        Args:
            word: Italian word.

        Returns:
            Syllable list (stress in attributes["stress"], "heavy" when
            stressed).

        """
        w = _APOSTROPHE_RE.sub("", word.lower())
        if not w:
            return []
        syls: list[Syllable] = []
        i = 0
        n = len(w)
        onset = ""
        while i < n:
            if w[i] in _VOWELS:
                nucleus, step = self._match_nucleus(w, i)
                i += step
                coda = ""
                while i < n and w[i] not in _VOWELS:
                    coda += w[i]
                    i += 1
                syls.append(
                    Syllable(
                        onset=onset,
                        nucleus=nucleus,
                        coda=coda,
                        attributes={"tone": "", "stress": "", "length": ""},
                    )
                )
                onset = ""
            elif w[i] == "q" and i + 1 < n and w[i + 1] == "u":
                onset += "qu"
                i += 2
            else:
                onset += w[i]
                i += 1
        if not syls:
            return [
                Syllable(
                    nucleus="?", attributes={"tone": "", "stress": "", "length": ""}
                )
            ]

        self._mark_word_stress(w, syls)
        return syls

    def _mark_word_stress(self, word: str, syls: list[Syllable]) -> None:
        """Mark stress by heuristic (written to each syllable's attributes).

        Rules:
        - A syllable with an explicit accent (à è é ì ò ó ù) is stressed;
        - ending in a consonant -> last syllable stressed (tronca);
        - ending in two consonants -> penultimate syllable stressed;
        - a polysyllabic word ending in a vowel -> penultimate syllable stressed
          (piana);
        - a monosyllabic word without an accent mark (e.g. la, mi) is treated as
          an unstressed particle.

        Args:
            word: Lowercased pure-letter word with elision apostrophes removed.
            syls: Already divided syllable list (modified in place).

        """
        n = len(syls)
        accent_idx = -1
        for idx, s in enumerate(syls):
            if any(ch in _ACCENTED_VOWELS for ch in s.nucleus):
                accent_idx = idx
                break

        if accent_idx >= 0:
            stress_idx = accent_idx
        elif n == 1 and word in _UNSTRESSED_CONSONANT_MONOSYLLABLES:
            stress_idx = -1
        elif word[-1] not in _VOWELS:
            if n >= 2 and len(word) >= 2 and word[-2] not in _VOWELS:
                stress_idx = n - 2
            else:
                stress_idx = n - 1
        elif n == 1:
            stress_idx = -1
        else:
            stress_idx = n - 2

        if 0 <= stress_idx < n:
            syls[stress_idx].attributes["stress"] = "heavy"

    def syllabify_line(self, text: str) -> list[Syllable]:
        """Divide a whole line word by word, then apply cross-word sinalefe.

        When two vowels meet at a word boundary but either one is stressed
        (hiatus, e.g. virtù eterna), sinalefe is not applied and the two remain
        separate syllables.

        Args:
            text: One line of Italian verse.

        Returns:
            Syllable list for the whole line (elision handled, sinalefe merged
            where applicable).

        """
        words = [w for w in _WORD_SPLIT_RE.split(text.lower()) if w]
        all_syls: list[Syllable] = []
        for wi, w in enumerate(words):
            syls = self._syllabify_word(w)
            if len(syls) == 1 and syls[0].nucleus == "?":
                continue
            if wi > 0:
                prev_clean = _APOSTROPHE_RE.sub("", words[wi - 1])
                curr_clean = _APOSTROPHE_RE.sub("", w)
                prev_syl = all_syls[-1] if all_syls else None
                can_sinalefe = (
                    prev_clean
                    and curr_clean
                    and prev_clean[-1] in _VOWELS
                    and curr_clean[0] in _VOWELS
                    and prev_syl is not None
                    and prev_syl.coda == ""
                )
                if can_sinalefe:
                    assert prev_syl is not None
                    prev_heavy = prev_syl.attributes.get("stress") == "heavy"
                    next_heavy = syls[0].attributes.get("stress") == "heavy"
                    if prev_heavy or next_heavy:
                        # Hiatus: do not merge; keep both syllables.
                        pass
                    else:
                        all_syls.pop()
            all_syls.extend(syls)
        return all_syls

    def analyze_word(self, word: str) -> list[Syllable]:
        """Analyze the syllables and stress of a word.

        Args:
            word: Italian word.

        Returns:
            Syllable list.

        """
        return self._syllabify_word(word)

    def analyze_line_variants(self, line: str) -> list[list[Syllable]]:
        """Return whole-line division variants (standard division only).

        Sinalefe is mandatory in standard Italian recitation, so a single
        variant is returned.

        Args:
            line: One line of Italian verse.

        Returns:
            Variant list containing only the standard division (sinalefe
            applied).

        """
        return [self.syllabify_line(line)]
