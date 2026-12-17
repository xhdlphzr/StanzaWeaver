# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Focused tests closing remaining hardening coverage branches."""

from __future__ import annotations

import sqlite3
import sys
import types
from pathlib import Path
from typing import Any, Self
from unittest import mock

import pytest

from src import config as config_module
from src import logging_setup as logging_module
from src.knowledge import importer, vocabulary
from src.models.syllable import Syllable
from src.prosody.english import EnglishAnalyzer
from src.prosody.french import FrenchAnalyzer
from src.prosody.meter_validator import MeterValidator
from src.templates import _last_word, _make_syl
from src.templates.rhyme import rhyme_keys
from src.update import _asset_version


class _Resp:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.data


def test_config_ensure_loaded_double_checked_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent second caller sees loaded under the lock and returns."""
    cfg = config_module.Config(tmp_path / "cfg.json")

    class _Lock:
        def __init__(self) -> None:
            self.count = 0

        def __enter__(self) -> Self:
            self.count += 1
            if self.count == 2:
                cfg._loaded = True
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(config_module, "_IO_LOCK", _Lock())
    assert cfg.writer["model"]
    cfg._loaded = False
    assert cfg.writer["model"]


def test_config_atomic_write_cleanup_failure_is_suppressed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cleanup unlink failure is swallowed while the original error propagates."""
    cfg = config_module.Config(tmp_path / "cfg.json")
    monkeypatch.setattr(
        "json.dump",
        lambda *a, **k: (_ for _ in ()).throw(OSError("disk")),
    )
    monkeypatch.setattr(
        Path, "unlink", lambda self, *a, **k: (_ for _ in ()).throw(OSError("unlink"))
    )
    with pytest.raises(OSError, match="disk"):
        cfg._write_atomic({"a": 1})


def test_setup_logging_double_checked_return(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The inner lock check returns a logger if another thread configured it."""
    monkeypatch.setattr(logging_module, "_configured", False)

    class _Ctx:
        def __enter__(self) -> Self:
            logging_module._configured = True
            return self

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(logging_module, "_CONFIG_LOCK", _Ctx())
    logger = logging_module.setup_logging()
    assert logger.name == "stanzaweaver"
    logging_module._configured = False


def test_english_importer_handles_cmudict_import_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure importing cmudict after download returns False."""
    nltk_mod: Any = types.ModuleType("nltk")
    nltk_mod.data = types.SimpleNamespace(find=mock.MagicMock(side_effect=LookupError))
    nltk_mod.download = mock.MagicMock(return_value=True)
    corpus_mod = types.ModuleType("nltk.corpus")
    monkeypatch.setitem(sys.modules, "nltk", nltk_mod)
    monkeypatch.setitem(sys.modules, "nltk.corpus", corpus_mod)
    monkeypatch.delitem(sys.modules, "nltk.corpus.cmudict", raising=False)
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch.object(importer, "insert_words") as insert,
    ):
        assert importer._import_english() is False
    insert.assert_not_called()


def _italian_import_with_xml(
    monkeypatch: pytest.MonkeyPatch, xml: str, analyzer: Any
) -> tuple[bool, mock.MagicMock]:
    """Run the Italian importer against a synthetic XML payload."""
    insert = mock.MagicMock()
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch.object(importer, "_sqlite_delete"),
        mock.patch.object(importer, "insert_words", insert),
        mock.patch.object(importer, "_set_dataset"),
        mock.patch("src.prosody.italian.ItalianAnalyzer", return_value=analyzer),
        mock.patch("urllib.request.urlopen", return_value=_Resp(xml.encode())),
    ):
        result = importer._import_italian()
    return result, insert


def test_italian_importer_empty_gloss_falls_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Empty gloss text continues to the next definitions block."""
    analyzer = mock.MagicMock()
    analyzer._syllabify_word.return_value = [Syllable(nucleus="a")]
    xml = (
        "<glawi><article><title>Parola</title><text>"
        "<definitions><gloss></gloss></definitions>"
        "<definitions><gloss><txt>definizione</txt></gloss></definitions>"
        "</text></article></glawi>"
    )
    result, _insert = _italian_import_with_xml(monkeypatch, xml, analyzer)
    assert result is True


def test_italian_importer_all_empty_titles_returns_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Articles without any usable title yield no words and False."""
    analyzer = mock.MagicMock()
    xml = "<glawi><article><title></title></article></glawi>"
    result, insert = _italian_import_with_xml(monkeypatch, xml, analyzer)
    assert result is False
    insert.assert_not_called()


def test_italian_importer_exact_batch_flush_leaves_empty_final_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """500 words flush exactly once and leave no residual batch."""
    analyzer = mock.MagicMock()
    analyzer._syllabify_word.return_value = [Syllable(nucleus="a")]
    articles = "".join(f"<article><title>w{i}</title></article>" for i in range(500))
    xml = f"<glawi>{articles}</glawi>"
    result, insert = _italian_import_with_xml(monkeypatch, xml, analyzer)
    assert result is True
    assert insert.call_count == 1


def test_decode_vocabulary_corrupt_variants(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Non-list JSON and invalid syllable counts degrade to placeholders."""
    db = tmp_path / "v.db"
    monkeypatch.setattr(vocabulary, "_DB_PATH", db)
    vocabulary.init_db()
    conn = sqlite3.connect(str(db))
    conn.executemany(
        "INSERT INTO words (text, language, meaning, syllables_json, syllable_count) "
        "VALUES (?, ?, ?, ?, ?)",
        [
            ("OBJ", "en", "", "{}", 1),
            ("BADCOUNT", "en", "", "{oops", "bad"),
            ("NONE", "en", "", "{oops", None),
        ],
    )
    conn.commit()
    conn.close()
    rows = {r["text"]: r for r in vocabulary.search_words("en", limit=10)}
    assert [s["nucleus"] for s in rows["OBJ"]["syllables"]] == ["?"]
    assert rows["BADCOUNT"]["syllables"] == []
    assert rows["NONE"]["syllables"] == []
    assert vocabulary.search_words("en", limit=0) == []


def test_get_en_pron_rejects_other_json_shapes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Stored pronunciation JSON must be a list of lists."""
    db = tmp_path / "v.db"
    monkeypatch.setattr(vocabulary, "_DB_PATH", db)
    vocabulary.init_db()
    conn = sqlite3.connect(str(db))
    conn.executemany(
        "INSERT INTO en_pron (word, phones_json) VALUES (?, ?)",
        [("obj", "{}"), ("baditems", "[1]")],
    )
    conn.commit()
    conn.close()
    assert vocabulary.get_en_pron("obj") is None
    assert vocabulary.get_en_pron("baditems") is None


def test_english_hyphen_rhyme_tail_branch() -> None:
    """Hyphenated words look up their final component for rhyme tails."""
    assert EnglishAnalyzer().rhyme_tails("self-same") == []


def test_french_is_silent_ent_short_word() -> None:
    """Words ending in -ent with length <= 3 are not treated as silent verbs."""
    analyzer = FrenchAnalyzer()
    assert len(analyzer.analyze_word("ent")) == 1


def test_validate_line_reports_missing_trailing_constraints() -> None:
    """A one-syllable line reports missing constraints for extra positions."""
    template = {
        "language": "zh",
        "lines": 1,
        "syllables_per_line": [1],
        "syllable_constraints": [
            [
                _make_syl(attributes={"tone": "平"}),
                _make_syl(attributes={"tone": "仄"}),
            ]
        ],
    }
    result = MeterValidator().validate_line("床", 0, template)
    assert any("missing" in e for e in result.errors)


def test_last_word_edge_tokens_and_generic_rhyme() -> None:
    """Generic last-word and rhyme helpers cover empty tokens and non-zh branches."""
    assert _last_word("hi ---", "A-Za-z0-9'-") == "hi"
    assert _last_word("---", "A-Za-z0-9'-") == ""
    syl = Syllable(nucleus="a", coda="t")
    assert rhyme_keys("it", "citta", [syl]) is not None
    assert rhyme_keys("la", "arma", [syl]) == {"la:at"}
    assert _asset_version({"tag_name": 1}) == ""


def test_structural_ci_unanalyzable_rhyme_line_reports_error() -> None:
    """A ci group line whose rhyme cannot be determined is rejected."""
    from src.templates.structural import check_ci_rules

    rules = {
        "kind": "ci",
        "attribute": "stress",
        "level_value": "heavy",
        "oblique_value": "light",
        "rhyme_groups": [{"lines": [0, 1], "tone": ""}],
        "same_rhyme_groups": [],
        "different_rhyme_groups": [],
        "refrains": [],
        "forbid_three_level_tail_lines": [],
    }
    poem = ["happy", "blorf"]
    syllables = [
        [Syllable(attributes={"stress": "heavy"})],
        [Syllable(attributes={"stress": "light"})],
    ]
    errors = check_ci_rules("en", poem, syllables, rules)
    assert any("cannot be determined" in e for e in errors)
