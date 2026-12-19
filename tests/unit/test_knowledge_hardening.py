# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for the knowledge/importer/vocabulary hardening audit.

Covers F14-F25: dataset URLs, the real GLAW-IT structure, batched English
pronunciation import, idempotent imports, legacy schema migration, per-language
error isolation/status, pinyin consistency, rerank candidate pools, embedding
negative caching, zero-syllable semantics and corrupt-JSON/connection handling.
"""

from __future__ import annotations

import bz2
import gzip
import http.client
import io
import json
import sqlite3
import sys
import types
from pathlib import Path
from typing import Any, Self
from unittest import mock

import pytest

from src.knowledge import embeddings, importer, vocabulary
from src.models.syllable import Syllable
from src.models.word import Word
from src.prosody.chinese import ChineseAnalyzer


class _Resp:
    """Minimal urlopen response context manager."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.data


def _alpha(n: int) -> str:
    """Convert a positive integer into an alphabetic string."""
    result = ""
    while n > 0:
        result = chr(ord("a") + (n - 1) % 26) + result
        n = (n - 1) // 26
    return result


def _use_temp_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the vocabulary layer at a fresh database and initialize it."""
    db = tmp_path / "vocab.db"
    monkeypatch.setattr(vocabulary, "_DB_PATH", db)
    vocabulary.init_db()
    return db


def _fake_italian_analyzer() -> Any:
    """Return an ItalianAnalyzer-like mock with a simple syllabifier."""
    analyzer = mock.MagicMock()
    analyzer._syllabify_word.side_effect = lambda _word: [
        Syllable(nucleus="a", attributes={"tone": "", "stress": "", "length": ""})
    ]
    analyzer.count_syllables_in_word.return_value = 2
    return analyzer


# --------------------------------------------------------------------------- #
# F14: dataset URLs
# --------------------------------------------------------------------------- #


def test_dataset_urls_are_live_https_sources() -> None:
    """The Latin and Italian datasets use reachable HTTPS URLs (F14)."""
    assert importer._GLAWIT_URL.startswith("https://")
    assert "redac.univ-tlse2.fr/lexicons/glawit/" in importer._GLAWIT_URL
    assert importer._LS_URL == (
        "https://raw.githubusercontent.com/josephholsten/"
        "plaintext-lewis-short/ee1e8310292a4458aaed382210c329b439496d80/"
        "lewis-short.txt"
    )
    assert importer._CEDICT_URL not in importer.DATASET_SHA256
    assert importer._LS_URL in importer.DATASET_SHA256


# --------------------------------------------------------------------------- #
# F15: real GLAW-IT parsing
# --------------------------------------------------------------------------- #

_GLAW_REAL_XML = """<?xml version="1.0" encoding="utf-8"?>
<glawi lang="it">
  <article>
    <title>casa</title>
    <pageId>742</pageId>
    <text>
      <etymology><etym><txt>dal latino casa, ossia capanna</txt></etym></etymology>
      <pos type="sost">
        <paradigm><inflection form="case"/><inflection form="casa"/></paradigm>
        <definitions>
          <definition><gloss><labels><label type="domain">edilizia</label></labels><txt>edificio costruito per abitazione</txt></gloss></definition>
          <definition><gloss><txt>seconda definizione</txt></gloss></definition>
        </definitions>
      </pos>
    </text>
  </article>
  <article>
    <title>casa</title>
    <text><definitions><definition><gloss><txt>duplicato</txt></gloss></definition></definitions></text>
  </article>
  <article>
    <title></title>
    <text/>
  </article>
  <article>
    <title>voce</title>
    <text>
      <pos>
        <paradigm><inflection form="voci"/><inflection form=""/></paradigm>
      </pos>
    </text>
  </article>
</glawi>
"""


def test_italian_parser_reads_real_glawit_structure() -> None:
    """Definitions (not etymology) and inflections are extracted (F15)."""
    analyzer = _fake_italian_analyzer()
    inserted: list[Word] = []
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch.object(importer, "_sqlite_delete") as delete,
        mock.patch.object(importer, "insert_words", side_effect=inserted.extend),
        mock.patch.object(importer, "_set_dataset") as set_ds,
        mock.patch("src.prosody.italian.ItalianAnalyzer", return_value=analyzer),
        mock.patch(
            "urllib.request.urlopen", return_value=_Resp(_GLAW_REAL_XML.encode())
        ),
    ):
        result = importer._import_italian()
    assert result is True
    delete.assert_called_with("it")
    by_text = {word.text: word for word in inserted}
    assert by_text["casa"].meaning == "edificio costruito per abitazione"
    assert by_text["case"].meaning == ""
    assert by_text["voci"].meaning == ""
    # Duplicate title is skipped; empty title/form are skipped.
    assert [word.text for word in inserted].count("casa") == 1
    assert "" not in by_text
    set_ds.assert_called_once_with("it", "GLAW-IT")


def test_italian_parser_handles_bz2_payload_and_placeholder() -> None:
    """bz2 payloads are streamed; words without a split fall back to placeholders."""
    xml = (
        "<glawi><article><title>zzz</title><text><definitions><definition>"
        "<gloss><txt>def</txt></gloss></definition></definitions></text></article></glawi>"
    )
    analyzer = mock.MagicMock()
    analyzer._syllabify_word.return_value = []
    analyzer.count_syllables_in_word.return_value = 2
    inserted: list[Word] = []
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch.object(importer, "_sqlite_delete"),
        mock.patch.object(importer, "insert_words", side_effect=inserted.extend),
        mock.patch.object(importer, "_set_dataset"),
        mock.patch("src.prosody.italian.ItalianAnalyzer", return_value=analyzer),
        mock.patch(
            "urllib.request.urlopen",
            return_value=_Resp(bz2.compress(xml.encode())),
        ),
    ):
        assert importer._import_italian() is True
    assert len(inserted) == 1
    assert inserted[0].text == "zzz"
    assert inserted[0].meaning == "def"
    assert len(inserted[0].syllables) == 2
    assert inserted[0].syllables[0].nucleus == "?"


def test_italian_parser_no_articles_returns_false() -> None:
    """Valid XML without any article (or an empty payload) is a failed import."""
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch.object(importer, "insert_words") as insert,
        mock.patch(
            "src.prosody.italian.ItalianAnalyzer", return_value=_fake_italian_analyzer()
        ),
        mock.patch("urllib.request.urlopen", return_value=_Resp(b"<glawi/>")),
    ):
        assert importer._import_italian() is False
    insert.assert_not_called()


# --------------------------------------------------------------------------- #
# F16: batched English pronunciation cache
# --------------------------------------------------------------------------- #


def test_set_en_pron_batch_writes_all_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """set_en_pron_batch stores multiple words and is a no-op for an empty iterable."""
    _use_temp_db(tmp_path, monkeypatch)
    vocabulary.set_en_pron_batch(
        [("cat", [["K", "AE", "T"]]), ("dog", [["D", "AO", "G"]])]
    )
    assert vocabulary.get_en_pron("cat") == [["K", "AE", "T"]]
    assert vocabulary.get_en_pron("dog") == [["D", "AO", "G"]]
    vocabulary.set_en_pron_batch([])
    assert vocabulary.get_en_pron("cat") == [["K", "AE", "T"]]


def test_english_importer_uses_batched_pronunciation_writes() -> None:
    """English import calls set_en_pron_batch, not per-word set_en_pron (F16)."""
    data: dict[str, list[tuple[str, ...]]] = {
        "w" + _alpha(i): [("B", "AE1", "T")] for i in range(1, 601)
    }
    nltk_mod = types.ModuleType("nltk")
    nltk_mod.data = mock.MagicMock()  # type: ignore[attr-defined]
    nltk_mod.data.find.return_value = None
    nltk_mod.download = mock.MagicMock()  # type: ignore[attr-defined]
    corpus_mod = types.ModuleType("nltk.corpus")
    cmudict_mod = types.ModuleType("nltk.corpus.cmudict")
    cmudict_mod.dict = mock.MagicMock(return_value=data)  # type: ignore[attr-defined]
    inserted: list[Word] = []
    with (
        mock.patch.dict(
            "sys.modules",
            {
                "nltk": nltk_mod,
                "nltk.corpus": corpus_mod,
                "nltk.corpus.cmudict": cmudict_mod,
            },
        ),
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch.object(importer, "_sqlite_delete"),
        mock.patch.object(importer, "insert_words", side_effect=inserted.extend),
        mock.patch.object(importer, "set_en_pron_batch") as set_batch,
        mock.patch.object(importer, "_set_dataset") as set_ds,
    ):
        assert importer._import_english() is True
    assert len(inserted) == 600
    batches = [call[0][0] for call in set_batch.call_args_list]
    assert sum(len(batch) for batch in batches) == 600
    assert 1 < len(batches) <= 3
    assert all(len(batch) <= 500 for batch in batches)
    set_ds.assert_called_once_with("en", "CMUdict")


# --------------------------------------------------------------------------- #
# F17: idempotent re-import / cleanup
# --------------------------------------------------------------------------- #


def test_chinese_reimport_clears_partial_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A re-import after an interrupted run must not duplicate words (F17)."""
    _use_temp_db(tmp_path, monkeypatch)
    vocabulary.insert_words(
        [
            Word(
                text="simp",
                language="zh",
                syllables=[Syllable(nucleus="i")],
                meaning="old",
            )
        ]
    )
    payload = gzip.compress(b"trad simp [ni3] /m/\n")
    with mock.patch("urllib.request.urlopen", return_value=_Resp(payload)):
        assert importer._import_chinese() is True
    assert vocabulary.word_count("zh") == 1
    rows = vocabulary.search_words("zh", limit=10)
    assert [(row["text"], row["meaning"]) for row in rows] == [("simp", "m")]


def test_italian_malformed_xml_preserves_existing_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A corrupt GLAW-IT XML must not delete the previously imported vocabulary."""
    _use_temp_db(tmp_path, monkeypatch)
    vocabulary.insert_words(
        [
            Word(
                text="vecchia",
                language="it",
                meaning="old",
                syllables=[
                    Syllable(attributes={"tone": "", "stress": "", "length": ""})
                ],
            )
        ]
    )
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch(
            "urllib.request.urlopen",
            return_value=_Resp(b"<glawi><article><title>broken"),
        ),
    ):
        assert importer._import_italian() is False
    rows = vocabulary.search_words("it", limit=10)
    assert [row["text"] for row in rows] == ["vecchia"]


def test_failed_batch_insert_rolls_back_old_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An SQLite failure during replacement restores the previous language rows."""
    _use_temp_db(tmp_path, monkeypatch)
    vocabulary.insert_words(
        [
            Word(
                text="旧词",
                language="zh",
                syllables=[
                    Syllable(attributes={"tone": "", "stress": "", "length": ""})
                ],
            )
        ]
    )
    payload = gzip.compress("舊詞 旧词 [jiu4 ci2] /old word/\n".encode())
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch("urllib.request.urlopen", return_value=_Resp(payload)),
        mock.patch.object(
            importer,
            "insert_words",
            side_effect=sqlite3.OperationalError("disk full"),
        ),
        pytest.raises(sqlite3.OperationalError, match="disk full"),
    ):
        importer._import_chinese()
    rows = vocabulary.search_words("zh", limit=10)
    assert [row["text"] for row in rows] == ["旧词"]


def test_latin_small_import_and_empty_import_are_atomic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Latin leaves a final small batch to flush; an empty import rolls back."""
    _use_temp_db(tmp_path, monkeypatch)
    vocabulary.insert_words(
        [
            Word(
                text="vetera",
                language="la",
                syllables=[Syllable(nucleus="a")],
            )
        ]
    )
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch(
            "urllib.request.urlopen",
            return_value=_Resp(b"[header]\n"),
        ),
    ):
        assert importer._import_latin() is False
    assert [row["text"] for row in vocabulary.search_words("la", limit=10)] == [
        "vetera"
    ]

    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch(
            "urllib.request.urlopen",
            return_value=_Resp(b"arma weapon\n"),
        ),
    ):
        assert importer._import_latin() is True
    rows = vocabulary.search_words("la", limit=10)
    assert [row["text"] for row in rows] == ["arma"]


def test_cmudict_archive_digest_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The NLTK CMUdict archive digest is checked; missing/tampered files fail."""
    import hashlib

    archive = tmp_path / "cmudict.zip"
    data = b"cmudict-archive"
    archive.write_bytes(data)
    monkeypatch.setattr(importer, "CMUDICT_SHA256", hashlib.sha256(data).hexdigest())
    assert importer._cmudict_archive_ok(archive) is True
    archive.write_bytes(b"tampered")
    assert importer._cmudict_archive_ok(archive) is False
    assert importer._cmudict_archive_ok(tmp_path / "missing.zip") is False


def test_sqlite_delete_also_clears_english_pronunciations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting the English dataset also removes its pronunciation cache (F17)."""
    _use_temp_db(tmp_path, monkeypatch)
    vocabulary.insert_words(
        [
            Word(
                text="cat",
                language="en",
                syllables=[Syllable(nucleus="a")],
            )
        ]
    )
    vocabulary.set_en_pron("cat", [["K", "AE", "T"]])
    importer._sqlite_delete("en")
    assert vocabulary.word_count("en") == 0
    assert vocabulary.get_en_pron("cat") is None


# --------------------------------------------------------------------------- #
# F18: legacy schema migration
# --------------------------------------------------------------------------- #


def test_init_db_migrates_legacy_words_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pre-syllables_json database is rebuilt and forced to re-import (F18)."""
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE words (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            text TEXT NOT NULL,
            language TEXT NOT NULL,
            meaning TEXT DEFAULT '',
            onset TEXT DEFAULT '', nucleus TEXT DEFAULT '', coda TEXT DEFAULT '',
            tone TEXT DEFAULT '', stress TEXT DEFAULT '', length TEXT DEFAULT '',
            syllable_count INTEGER DEFAULT 1
        );
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO meta (key, value) VALUES ('vocab_version', '1');
        INSERT INTO meta (key, value) VALUES ('dataset_zh', 'CC-CEDICT');
        INSERT INTO words (text, language, meaning) VALUES ('旧', 'zh', 'old');
        """
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(vocabulary, "_DB_PATH", db)
    vocabulary.init_db()
    check = sqlite3.connect(str(db))
    try:
        columns = {row[1] for row in check.execute("PRAGMA table_info(words)")}
        meta = dict(check.execute("SELECT key, value FROM meta").fetchall())
        old_rows = check.execute("SELECT COUNT(*) FROM words").fetchone()[0]
    finally:
        check.close()
    assert {
        "syllables_json",
        "syllable_count",
        "text",
        "language",
        "meaning",
    } <= columns
    assert "dataset_zh" not in meta
    assert old_rows == 0
    vocabulary.insert_words(
        [Word(text="绿", language="zh", syllables=[Syllable(nucleus="v")])]
    )
    results = vocabulary.search_words("zh", limit=5)
    assert [row["text"] for row in results] == ["绿"]


# --------------------------------------------------------------------------- #
# F19/F20: error isolation and import status
# --------------------------------------------------------------------------- #


def test_chinese_truncated_gzip_returns_false_instead_of_raising() -> None:
    """A truncated gzip payload fails the language but does not raise (F19)."""
    payload = gzip.compress(b"trad simp [ni3] /m/\n" * 50)
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch.object(importer, "insert_words") as insert,
        mock.patch.object(importer, "_set_dataset") as set_ds,
        mock.patch(
            "urllib.request.urlopen", return_value=_Resp(payload[: len(payload) // 2])
        ),
    ):
        assert importer._import_chinese() is False
    insert.assert_not_called()
    set_ds.assert_not_called()


def test_italian_truncated_bz2_returns_false_instead_of_raising() -> None:
    """A truncated bz2 payload fails the language but does not raise (F19)."""
    raw = bz2.compress(_GLAW_REAL_XML.encode())
    with (
        mock.patch.object(importer, "_check_dataset", return_value=False),
        mock.patch.object(importer, "insert_words") as insert,
        mock.patch(
            "src.prosody.italian.ItalianAnalyzer", return_value=_fake_italian_analyzer()
        ),
        mock.patch("urllib.request.urlopen", return_value=_Resp(raw[: len(raw) // 2])),
    ):
        assert importer._import_italian() is False
    insert.assert_not_called()


def test_download_text_handles_incomplete_read() -> None:
    """http.client.IncompleteRead is treated as a failed download (F19)."""

    class _IncompleteResp(_Resp):
        def read(self) -> bytes:
            raise http.client.IncompleteRead(b"partial")

    with mock.patch("urllib.request.urlopen", return_value=_IncompleteResp(b"")):
        assert importer._download_text("https://example.test/data") is None


def test_english_import_returns_false_when_cmudict_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing/un-downloadable NLTK corpus fails English without raising (F19)."""
    nltk_mod = types.ModuleType("nltk")
    nltk_mod.data = mock.MagicMock()  # type: ignore[attr-defined]
    nltk_mod.data.find.side_effect = LookupError
    nltk_mod.download = mock.MagicMock(return_value=False)  # type: ignore[attr-defined]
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


def test_import_all_isolates_failures_and_records_status() -> None:
    """One failing language does not stop the rest and is reported (F19/F20)."""
    called: list[str] = []

    def _boom() -> bool:
        called.append("zh")
        raise EOFError("truncated gzip")

    def _ok(name: str) -> Any:
        def _inner() -> bool:
            called.append(name)
            return True

        return _inner

    with (
        mock.patch.object(importer, "init_db"),
        mock.patch.object(importer, "_import_chinese", _boom),
        mock.patch.object(importer, "_import_english", _ok("en")),
        mock.patch.object(importer, "_import_french", _ok("fr")),
        mock.patch.object(importer, "_import_italian", _ok("it")),
        mock.patch.object(importer, "_import_latin", _ok("la")),
    ):
        status = importer.import_all()
    assert called == ["zh", "en", "fr", "it", "la"]
    assert status["languages"]["zh"]["status"] == "failed"
    assert "truncated gzip" in status["languages"]["zh"]["error"]
    for lang in ("en", "fr", "it", "la"):
        assert status["languages"][lang]["status"] == "ok"
    assert status["failures"] == ["zh"]
    # get_import_status returns a defensive copy.
    snapshot = importer.get_import_status()
    assert snapshot["languages"]["zh"]["status"] == "failed"
    snapshot["languages"]["zh"]["status"] = "tampered"
    snapshot["failures"].append("en")
    fresh = importer.get_import_status()
    assert fresh["languages"]["zh"]["status"] == "failed"
    assert fresh["failures"] == ["zh"]


def test_import_all_marks_false_returns_as_failed() -> None:
    """An importer returning False (e.g. download failed) is reported as failed."""
    with (
        mock.patch.object(importer, "init_db"),
        mock.patch.object(importer, "_import_chinese", lambda: True),
        mock.patch.object(importer, "_import_english", lambda: False),
        mock.patch.object(importer, "_import_french", lambda: True),
        mock.patch.object(importer, "_import_italian", lambda: True),
        mock.patch.object(importer, "_import_latin", lambda: True),
    ):
        status = importer.import_all()
    assert status["languages"]["en"]["status"] == "failed"
    assert status["languages"]["en"]["error"]
    assert status["failures"] == ["en"]


# --------------------------------------------------------------------------- #
# F21: importer pinyin consistency with the live analyzer
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("char", "raw"),
    [
        ("绿", "lü4"),
        ("女", "nü3"),
        ("略", "lüe4"),
        ("虐", "nüe4"),
        ("儿", "er2"),
        ("而", "er2"),
        ("耳", "er3"),
        ("二", "er4"),
        ("衣", "yi1"),
        ("张", "zhang1"),
    ],
)
def test_importer_syllables_match_live_analyzer(char: str, raw: str) -> None:
    """Imported syllables agree with ChineseAnalyzer for ü, er and y/w cases (F21)."""
    live = ChineseAnalyzer().analyze_word(char)[0]
    imported = importer._parse_pinyin_for_word(char, [raw])[0]
    live_tuple = (
        live.onset,
        live.nucleus,
        live.coda,
        live.attributes["tone"],
    )
    imported_tuple = (
        imported.onset,
        imported.nucleus,
        imported.coda,
        imported.attributes["tone"],
    )
    assert imported_tuple == live_tuple


def test_parse_pinyin_normalizes_umlaut_to_v() -> None:
    """The pinyin parser emits the pypinyin ``v`` spelling, not ``ü`` (F21)."""
    syl = importer._parse_pinyin(["lü4"])[0]
    assert (syl.onset, syl.nucleus, syl.coda) == ("l", "v", "")
    fallback = importer._parse_pinyin_for_word("AB", ["ni3"])
    assert fallback[0].nucleus == "i"


# --------------------------------------------------------------------------- #
# F22: rerank candidate pool
# --------------------------------------------------------------------------- #


def test_rerank_sees_candidates_beyond_sql_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A best semantic match after the first ``limit`` rows must be reachable (F22)."""
    _use_temp_db(tmp_path, monkeypatch)
    vocabulary.insert_words(
        [
            Word(text=f"w{i}", language="en", syllables=[Syllable(nucleus="a")])
            for i in range(30)
        ]
    )

    class _Model:
        def encode(
            self, texts: list[str], normalize_embeddings: bool = True
        ) -> list[list[float]]:
            return [
                [1.0, 0.0] if text in ("needle", "w29") else [0.0, 1.0]
                for text in texts
            ]

    monkeypatch.setattr(embeddings, "_MODEL", _Model())
    monkeypatch.setattr(embeddings, "_MODEL_ERROR", None, raising=False)
    results = vocabulary.search_words("en", query="needle", limit=20)
    assert len(results) == 20
    assert results[0]["text"] == "w29"


# --------------------------------------------------------------------------- #
# F23: embedding negative cache
# --------------------------------------------------------------------------- #


def test_embedding_model_failure_is_negative_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed model load is attempted once, not on every rerank call (F23)."""
    fake_st = mock.MagicMock(side_effect=RuntimeError("offline"))
    fake_module = types.SimpleNamespace(SentenceTransformer=fake_st)
    monkeypatch.setattr(embeddings, "_MODEL", None)
    monkeypatch.setattr(embeddings, "_MODEL_ERROR", None, raising=False)
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_module)
    candidates: list[dict[str, Any]] = [{"text": "a"}, {"text": "b"}]
    assert embeddings.rerank("query", candidates) == candidates
    assert embeddings.rerank("query", candidates) == candidates
    assert fake_st.call_count == 1
    assert embeddings._MODEL_ERROR is not None


# --------------------------------------------------------------------------- #
# F24: zero-syllable semantics
# --------------------------------------------------------------------------- #


def test_zero_syllable_word_is_stored_as_zero_and_not_count_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Empty syllable lists must not be stored/matched as one syllable (F24)."""
    db = _use_temp_db(tmp_path, monkeypatch)
    vocabulary.insert_words(
        [
            Word(text="EMPTY", language="en", syllables=[], meaning="空"),
            Word(text="ONE", language="en", syllables=[Syllable(nucleus="a")]),
        ]
    )
    conn = sqlite3.connect(str(db))
    try:
        stored = dict(conn.execute("SELECT text, syllable_count FROM words").fetchall())
    finally:
        conn.close()
    assert stored == {"EMPTY": 0, "ONE": 1}
    assert [row["text"] for row in vocabulary.search_words("en", syllable_count=1)] == [
        "ONE"
    ]
    empty = vocabulary.search_words("en", limit=10)
    row = next(row for row in empty if row["text"] == "EMPTY")
    assert row["syllables"] == []
    assert row["matched_syllable"] is None


# --------------------------------------------------------------------------- #
# F25: corrupt JSON / connection cleanup
# --------------------------------------------------------------------------- #


def test_get_en_pron_closes_connection_on_db_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The connection is closed even when the query raises (F25)."""

    class _BrokenConn:
        closed = False

        def execute(self, *_args: Any) -> Any:
            raise sqlite3.OperationalError("boom")

        def close(self) -> None:
            self.closed = True

    conn = _BrokenConn()
    monkeypatch.setattr(vocabulary, "_get_conn", lambda: conn)
    assert vocabulary.get_en_pron("word") is None
    assert conn.closed is True


def test_get_en_pron_corrupt_json_returns_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A corrupt phones_json value falls back to CMUdict instead of raising (F25)."""
    db = _use_temp_db(tmp_path, monkeypatch)
    conn = sqlite3.connect(str(db))
    conn.execute(
        "INSERT INTO en_pron (word, phones_json) VALUES (?, ?)", ("bad", "{oops")
    )
    conn.commit()
    conn.close()
    assert vocabulary.get_en_pron("bad") is None


def test_search_words_corrupt_syllables_json_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Corrupt/non-dict syllable payloads produce placeholders, not a crash (F25)."""
    db = _use_temp_db(tmp_path, monkeypatch)
    conn = sqlite3.connect(str(db))
    conn.executemany(
        "INSERT INTO words (text, language, meaning, syllables_json, syllable_count) "
        "VALUES (?, ?, ?, ?, ?)",
        [
            ("BADJSON", "en", "", "{oops", 2),
            ("NONDICT", "en", "", json.dumps([1, "x"]), 2),
        ],
    )
    conn.commit()
    conn.close()
    rows = {row["text"]: row for row in vocabulary.search_words("en", limit=10)}
    assert [s["nucleus"] for s in rows["BADJSON"]["syllables"]] == ["?", "?"]
    assert [s["nucleus"] for s in rows["NONDICT"]["syllables"]] == ["?", "?"]
    assert vocabulary.search_words("en", onset="x", limit=10) == []


def test_search_words_closes_connection_when_query_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A constrained query error still closes the SQLite connection."""
    closed: list[bool] = []

    class _BrokenConn:
        def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("boom")

        def close(self) -> None:
            closed.append(True)

    monkeypatch.setattr(vocabulary, "_get_conn", lambda: _BrokenConn())
    with pytest.raises(RuntimeError, match="boom"):
        vocabulary.search_words("en", onset="x", limit=5)
    assert closed == [True]


def test_download_size_cap_and_streaming_chunks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Downloads enforce a byte cap for both chunked and simple responses."""

    class _ChunkResp:
        def __init__(self, chunks: list[bytes]) -> None:
            self.chunks = chunks

        def __enter__(self) -> Any:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self, size: int = -1) -> bytes:
            return self.chunks.pop(0) if self.chunks else b""

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_k: _ChunkResp([b"abc", b"def"]),
    )
    assert importer._download_bytes("https://example.test/x", max_bytes=6) == b"abcdef"
    assert importer._download_bytes("https://example.test/x", max_bytes=5) is None

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_k: _Resp(b"too-big"),
    )
    assert importer._download_bytes("https://example.test/x", max_bytes=3) is None


def test_gzip_decompression_limit() -> None:
    """A gzip bomb over the decompressed cap is rejected."""
    payload = gzip.compress(b"x" * 100)
    with pytest.raises(ValueError, match="exceeds size limit"):
        importer._decompress_gzip_limited(payload, limit=10)


def test_capped_stream_limit() -> None:
    """The streaming XML reader rejects reads beyond its byte cap."""
    stream = importer._CappedStream(io.BytesIO(b"abcdef"), limit=3)
    assert stream.read(3) == b"abc"
    with pytest.raises(ValueError, match="exceeds size limit"):
        stream.read(3)


def test_dataset_download_hash_verification(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pinned dataset hashes accept matching bytes and reject tampered bytes."""
    import hashlib

    payload = b"verified dataset"
    digest = hashlib.sha256(payload).hexdigest()
    with mock.patch("urllib.request.urlopen", lambda *_a, **_k: _Resp(payload)):
        assert (
            importer._download_bytes(
                "https://example.test/data", expected_sha256=digest
            )
            == payload
        )
        assert (
            importer._download_bytes(
                "https://example.test/data", expected_sha256="0" * 64
            )
            is None
        )
    assert importer.DATASET_SHA256[importer._LEXIQUE_URL]
    assert importer._LEXIQUE_URL.startswith("https://")
