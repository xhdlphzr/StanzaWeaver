# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Branch coverage tests for importers and vocabulary search."""

from __future__ import annotations

import gzip
import sys
import urllib.request
from types import SimpleNamespace
from typing import Any, Self

import pytest

from src.knowledge import importer, vocabulary
from src.models.word import Word


class _Resp:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.data


def test_importers_empty_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty source data leaves batches empty and skips dataset markers."""
    monkeypatch.setattr(importer, "_check_dataset", lambda *_args: False)
    monkeypatch.setattr(importer, "insert_words", lambda _batch: None)
    monkeypatch.setattr(importer, "_set_dataset", lambda *_args: None)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _Resp(gzip.compress(b"")),
    )
    importer._import_chinese()

    monkeypatch.setattr(importer, "_download_text", lambda *_args, **_kwargs: "")
    importer._import_french()
    importer._import_latin()

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _Resp(b""),
    )
    importer._import_italian()


def test_import_english_empty_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty CMUdict leaves the English batch empty."""
    fake_nltk = SimpleNamespace(
        data=SimpleNamespace(find=lambda *_a: None, download=lambda *_a, **_k: None),
        corpus=SimpleNamespace(cmudict=SimpleNamespace(dict=dict)),
    )
    monkeypatch.setitem(sys.modules, "nltk", fake_nltk)
    monkeypatch.setitem(sys.modules, "nltk.corpus", fake_nltk.corpus)
    monkeypatch.setattr(importer, "_check_dataset", lambda *_args: False)
    monkeypatch.setattr(importer, "insert_words", lambda _batch: None)
    monkeypatch.setattr(importer, "_set_dataset", lambda *_args: None)
    importer._import_english()


def test_vocabulary_constraint_loops(monkeypatch: Any) -> None:
    """Search loops cover unmatched syllables and partial constraints."""
    vocabulary.init_db()
    vocabulary.insert_words(
        [
            Word(
                text="testword",
                language="en",
                syllables=[],
                meaning="",
            )
        ]
    )
    vocabulary.search_words("en", nucleus="NOPE", limit=5)
    vocabulary.search_words("en", onset="NOPE", limit=5)
    assert isinstance(vocabulary.search_words("en", query="test", limit=5), list)


def test_french_text_without_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    """A non-empty French file with no usable rows leaves the batch empty."""
    monkeypatch.setattr(importer, "_check_dataset", lambda *_args: False)
    monkeypatch.setattr(importer, "insert_words", lambda _batch: None)
    monkeypatch.setattr(importer, "_set_dataset", lambda *_args: None)
    monkeypatch.setattr(
        importer,
        "_download_text",
        lambda *_args, **_kwargs: "ortho\tnbsyl\tphon\n\t1\tx\n",
    )
    importer._import_french()


def test_italian_form_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Italian form scan iterates multiple ignored/valid entries."""
    text = '<title>word</title>form="dup" form="dup" form="other"'
    monkeypatch.setattr(importer, "_check_dataset", lambda *_args: False)
    monkeypatch.setattr(importer, "insert_words", lambda _batch: None)
    monkeypatch.setattr(importer, "_set_dataset", lambda *_args: None)
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *_a, **_k: _Resp(text.encode())
    )
    importer._import_italian()


def test_vocabulary_match_loop() -> None:
    """A word with syllables and no matching constraint scans all syllables."""
    from src.models.syllable import Syllable

    vocabulary.init_db()
    vocabulary.insert_words(
        [
            Word(
                text="loopword",
                language="en",
                syllables=[Syllable(nucleus="A"), Syllable(nucleus="B")],
                meaning="",
            )
        ]
    )
    vocabulary.search_words("en", onset="NOPE", limit=5)


def test_vocabulary_scan_mismatched_syllables(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fake row with syllables exercises both loop-exit paths."""
    import json

    class _FakeConn:
        def execute(self, *_args: Any) -> Any:
            return SimpleNamespace(
                fetchall=lambda: [
                    (
                        "fake",
                        "en",
                        "",
                        json.dumps(
                            [
                                {
                                    "onset": "B",
                                    "nucleus": "A",
                                    "coda": "",
                                    "attributes": {},
                                },
                                {
                                    "onset": "K",
                                    "nucleus": "A",
                                    "coda": "",
                                    "attributes": {},
                                },
                            ]
                        ),
                        2,
                    )
                ]
            )

        def close(self) -> None:
            return None

    monkeypatch.setattr(vocabulary, "_get_conn", lambda: _FakeConn())
    assert vocabulary.search_words("en", onset="NOPE", limit=5) == []
    assert vocabulary.search_words("en", limit=5)
