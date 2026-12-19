# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Vocabulary dataset import (CC-CEDICT / CMUdict / Lexique / GLAW-IT / Lewis & Short).

Runs automatically on first launch: downloads datasets, parses them into Word
lists, and writes them to SQLite. A dataset already imported is skipped (the
meta table records the version).
"""

import copy
import gzip
import hashlib
import http.client
import io
import re
import sqlite3
import urllib.request
import xml.etree.ElementTree as ET
from logging import Logger
from pathlib import Path
from typing import Any

from ..logging_setup import get_logger
from ..models.syllable import Syllable
from ..models.word import Word
from ..prosody.chinese import CHINESE_INITIALS, FINAL_TO_PARTS
from .vocabulary import (
    _active_connection,
    get_db_path,
    import_transaction,
    init_db,
    insert_words,
    set_en_pron_batch,
)

# Restore y/w zero-initial spellings to pypinyin-style finals so they stay
# consistent with the real-time analysis in prosody/chinese.py
_YW_MAP: dict[str, str] = {
    "yu": "ü",
    "yue": "üe",
    "yun": "ün",
    "yuan": "üan",
    "yi": "i",
    "ya": "ia",
    "yan": "ian",
    "yang": "iang",
    "yao": "iao",
    "ye": "ie",
    "yong": "iong",
    "you": "iu",
    "ying": "ing",
    "wu": "u",
    "wa": "ua",
    "wo": "uo",
    "wai": "uai",
    "wei": "ui",
    "wan": "uan",
    "wen": "uen",
    "wang": "uang",
    "weng": "ueng",
}

logger: Logger = get_logger(__name__)

#: Per-language status of the latest import pass.
_import_status: dict[str, Any] = {"languages": {}, "failures": []}

#: Hard cap for a single downloaded compressed/text payload (64 MiB).
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024

#: Hard cap for streaming decompressed XML (512 MiB).
MAX_DECOMPRESSED_BYTES = 512 * 1024 * 1024

_CEDICT_URL = (
    "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz"
)
_LEXIQUE_URL = "https://www.lexique.org/databases/Lexique382/Lexique382.tsv"
_GLAWIT_URL = "https://redac.univ-tlse2.fr/lexicons/glawit/glawit_2017-06-09.xml.bz2"
_LS_URL = (
    "https://raw.githubusercontent.com/josephholsten/"
    "plaintext-lewis-short/ee1e8310292a4458aaed382210c329b439496d80/"
    "lewis-short.txt"
)

#: Pinned SHA-256 digests for immutable/versioned dataset URLs. CC-CEDICT is
#: intentionally unpinned because its live export changes daily; it relies on
#: HTTPS plus the download/decompression caps instead of a stale digest.
DATASET_SHA256: dict[str, str] = {
    _LEXIQUE_URL: "310a9f9c27d54611964d119b1087e78cad299aab1fc8c4d03fac15da686e23f8",
    _GLAWIT_URL: "ec7c76d89795785d55cad76f161351664559fb61b09ce0906e35ecf1fcf9df28",
    _LS_URL: "54dc7a002df4d973614eff7ce8d6357765a92d0b0bf65b8a1b95067d87d99a74",
}
_active_sha256: dict[str, str] = dict(DATASET_SHA256)

#: Expected SHA-256 of NLTK's downloaded CMUdict archive (pinned data revision).
CMUDICT_SHA256 = "d07cca47fd72ad32ea9d8ad1219f85301eeaf4568f8b6b73747506a71fb5afd6"


def _cmudict_archive_ok(path: Path) -> bool:
    """Return whether the NLTK CMUdict archive matches the pinned digest."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() == CMUDICT_SHA256
    except OSError:
        return False


class _CappedStream:
    """File wrapper that rejects reads beyond a byte limit."""

    def __init__(self, stream: Any, limit: int) -> None:
        """Wrap stream with a read limit."""
        self._stream = stream
        self._limit = limit
        self._total = 0

    def read(self, size: int = -1) -> bytes:
        """Read from the wrapped stream and enforce the byte limit."""
        data = self._stream.read(size)
        self._total += len(data)
        if self._total > self._limit:
            raise ValueError("Decompressed dataset exceeds size limit")
        return bytes(data)


def _decompress_gzip_limited(raw: bytes, limit: int = MAX_DECOMPRESSED_BYTES) -> bytes:
    """Decompress gzip bytes while enforcing a maximum output size."""
    out = bytearray()
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
        while True:
            chunk = stream.read(64 * 1024)
            if not chunk:
                break
            out.extend(chunk)
            if len(out) > limit:
                raise ValueError("Decompressed dataset exceeds size limit")
    return bytes(out)


def get_import_status() -> dict[str, Any]:
    """Return a defensive copy of the latest import status.

    Returns:
        Dictionary with ``languages`` status mapping and ``failures`` list.
    """
    return copy.deepcopy(_import_status)


def _download_bytes(
    url: str,
    timeout: int = 10,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    expected_sha256: str | None = None,
) -> bytes | None:
    """Download raw resource bytes, returning None on any network error.

    Args:
        url: Resource URL.
        timeout: Socket timeout in seconds.
        max_bytes: Maximum accepted payload size in bytes.
        expected_sha256: Expected SHA-256 hex digest, when pinned.

    Returns:
        Raw bytes, or None when the request failed.
    """
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            try:
                chunk = resp.read(64 * 1024)
            except TypeError:
                raw = resp.read()
                if len(raw) > max_bytes:
                    return None
            else:
                chunks: list[bytes] = []
                total = 0
                while chunk:
                    total += len(chunk)
                    if total > max_bytes:
                        return None
                    chunks.append(chunk)
                    chunk = resp.read(64 * 1024)
                raw = b"".join(chunks)
        if (
            expected_sha256 is not None
            and hashlib.sha256(raw).hexdigest() != expected_sha256.lower()
        ):
            return None
        return bytes(raw)
    except OSError, http.client.HTTPException, EOFError, ValueError:
        return None


def _download_text(
    url: str, timeout: int = 10, expected_sha256: str | None = None
) -> str | None:
    """Download a text resource (return None on failure).

    Network errors (URLError/HTTPError/timeout) are all OSError subclasses.

    Args:
        url: Resource URL.
        timeout: Timeout in seconds.
        expected_sha256: Expected SHA-256 hex digest, when pinned.

    Returns:
        Text content; None on failure.

    """
    raw = _download_bytes(url, timeout=timeout, expected_sha256=expected_sha256)
    if raw is None:
        return None
    return raw.decode("utf-8", errors="replace")


def _dataset_key(name: str) -> str:
    """Return the dataset meta key.

    Args:
        name: Language code.

    Returns:
        "dataset_{lang}".

    """
    return f"dataset_{name}"


def _check_dataset(lang: str, expected: str) -> bool:
    """Check whether a dataset has already been imported.

    Args:
        lang: Language code.
        expected: Expected dataset name.

    Returns:
        True if already imported.

    """
    import sqlite3

    conn = sqlite3.connect(str(get_db_path()))
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.commit()
    cur = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (_dataset_key(lang),)
    ).fetchone()
    count = conn.execute(
        "SELECT COUNT(*) FROM words WHERE language = ?", (lang,)
    ).fetchone()[0]
    conn.close()
    return bool(cur) and cur[0] == expected and int(count) > 0


def _set_dataset(lang: str, name: str) -> None:
    """Record the imported dataset version.

    Args:
        lang: Language code.
        name: Dataset name.

    """
    import sqlite3

    active = _active_connection()
    owns_connection = active is None
    conn = sqlite3.connect(str(get_db_path())) if owns_connection else active
    assert conn is not None
    try:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (_dataset_key(lang), name),
        )
        if owns_connection:
            conn.commit()
    finally:
        if owns_connection:
            conn.close()


def _import_chinese() -> bool:
    """Import CC-CEDICT (Chinese entries).

    Each reading of a polyphonic character becomes its own record.
    """
    if _check_dataset("zh", "CC-CEDICT"):
        logger.info("[zh] data already present, skipping")
        return True

    batch: list[Word] = []
    total = 0
    raw = _download_bytes(
        _CEDICT_URL,
        timeout=60,
        expected_sha256=_active_sha256.get(_CEDICT_URL),
    )
    if raw is None:
        logger.warning("[zh] CC-CEDICT download failed")
        return False
    try:
        text = _decompress_gzip_limited(raw).decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001 - corrupt/truncated compressed payload
        logger.warning("[zh] CC-CEDICT error: %s", e)
        return False
    with import_transaction() as conn:
        _sqlite_delete("zh")
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(" ", 2)
            if len(parts) < 2:
                continue
            simplified = parts[1]
            rest = parts[2] if len(parts) > 2 else ""
            # Extract every pinyin group (primary reading, variants, neutral
            # tone, etc.), not just the first
            pinyin_groups = re.findall(r"\[([^\[\]/]+?)\]", rest)
            meaning_match = re.search(r"/(.+?)/", rest)
            if not pinyin_groups:
                continue
            valid_prons: list[list[str]] = []
            for g in pinyin_groups:
                toks = g.split()
                if toks and all(
                    re.fullmatch(r"[a-züv]+[1-5]?", t, re.IGNORECASE) for t in toks
                ):
                    valid_prons.append(toks)
            if not valid_prons:
                continue
            meaning = (
                meaning_match.group(1).replace("/", "; ")[:120] if meaning_match else ""
            )
            seen_pron: set[tuple[str, ...]] = set()
            for toks in valid_prons:
                key = tuple(toks)
                if key in seen_pron:
                    continue
                seen_pron.add(key)
                syls = _parse_pinyin(toks)
                batch.append(
                    Word(
                        text=simplified,
                        language="zh",
                        syllables=syls,
                        meaning=meaning,
                    )
                )
                total += 1
                if len(batch) >= 500:
                    insert_words(batch)
                    batch.clear()
        if batch:
            insert_words(batch)
        if total > 0:
            _set_dataset("zh", "CC-CEDICT")
        else:
            conn.rollback()
    logger.info("[zh@CC-CEDICT] %d", total)
    return total > 0


def _parse_pinyin(raw_list: list[str]) -> list[Syllable]:
    """Parse a list of pinyin syllables (with tone digits).

    Args:
        raw_list: e.g. ["ni3", "hao3"].

    Returns:
        Syllable list (the level/oblique label is stored under ``tone``).

    """
    tone_map: dict[str, str] = {"1": "平", "2": "平", "3": "仄", "4": "仄", "5": "平"}
    results: list[Syllable] = []
    for raw in raw_list:
        tone_num = ""
        base = raw.lower().replace("ü", "v").rstrip("012 ")
        if raw and raw[-1].isdigit():
            tone_num = raw[-1]
            base = raw[:-1].lower().replace("ü", "v")
        onset = ""
        final_part = base
        for init in sorted(CHINESE_INITIALS, key=len, reverse=True):
            if base.startswith(init) and base != init:
                onset = init
                final_part = base[len(init) :]
                break
        if not onset and (final_part.startswith(("y", "w"))):
            final_part = _YW_MAP.get(final_part, final_part[1:])
        nucleus, coda = FINAL_TO_PARTS.get(final_part, (final_part, ""))
        results.append(
            Syllable(
                onset=onset,
                nucleus=nucleus,
                coda=coda,
                attributes={
                    "tone": tone_map.get(tone_num, ""),
                    "stress": "",
                    "length": "",
                },
            )
        )
    return results


def _parse_pinyin_for_word(word: str, raw_list: list[str]) -> list[Syllable]:
    """Parse pinyin readings for one imported word.

    Args:
        word: Word text being imported.
        raw_list: Raw pinyin readings.

    Returns:
        Parsed syllable list, normalized to match the live analyzer.
    """
    return _parse_pinyin(raw_list)


def _sqlite_delete(lang: str) -> None:
    """Delete word entries for one language.

    Args:
        lang: Language code.

    """
    active = _active_connection()
    owns_connection = active is None
    conn = sqlite3.connect(str(get_db_path())) if owns_connection else active
    assert conn is not None
    try:
        conn.execute("DELETE FROM words WHERE language = ?", (lang,))
        if lang == "en":
            conn.execute("DELETE FROM en_pron")
        if owns_connection:
            conn.commit()
    finally:
        if owns_connection:
            conn.close()


# ── English: CMUdict ──


def _import_english() -> bool:
    """Import CMUdict (English; each pronunciation variant becomes its own record).

    Secondary stress is recorded as ``heavy``.
    """
    if _check_dataset("en", "CMUdict"):
        logger.info("[en] data already present, skipping")
        return True
    try:
        import nltk  # type: ignore[import-untyped]

        nltk.data.find("corpora/cmudict.zip")
    except LookupError:
        downloaded = nltk.download("cmudict", quiet=True)
        if downloaded is False:
            logger.warning("[en] CMUdict download failed")
            return False
    try:
        archive_pointer = nltk.data.find("corpora/cmudict.zip")
    except LookupError:
        archive_pointer = None
    if archive_pointer is not None:
        archive_path = Path(str(archive_pointer))
        if archive_path.is_file() and not _cmudict_archive_ok(archive_path):
            logger.warning("[en] CMUdict archive checksum mismatch")
            return False
    try:
        from nltk.corpus import cmudict  # type: ignore[import-untyped]

        cmudict_data = cmudict.dict()
    except (ImportError, LookupError, OSError) as e:
        logger.warning("[en] CMUdict unavailable: %s", e)
        return False

    from ..prosody.english import EnglishAnalyzer

    en_analyzer = EnglishAnalyzer()
    batch: list[Word] = []
    pron_batch: list[tuple[str, list[list[str]]]] = []
    total = 0
    with import_transaction() as conn:
        _sqlite_delete("en")
        for word, pron_list in cmudict_data.items():
            key = str(word).lower()
            if not key.isalpha():
                continue
            seen: set[tuple[str, ...]] = set()
            pron_holder: list[list[str]] = []
            for phones in pron_list:
                phones_list = [str(p) for p in phones]
                pron_key = tuple(phones_list)
                if pron_key in seen:
                    continue
                seen.add(pron_key)
                pron_holder.append(phones_list)
                syls = en_analyzer._parse_phones(phones_list)
                if syls:
                    batch.append(
                        Word(text=key, language="en", syllables=syls, meaning="")
                    )
                    total += 1
                    if len(batch) >= 500:
                        insert_words(batch)
                        batch.clear()
            if pron_holder:
                pron_batch.append((key, pron_holder))
                if len(pron_batch) >= 500:
                    set_en_pron_batch(list(pron_batch))
                    pron_batch.clear()
        if batch:
            insert_words(batch)
        if pron_batch:
            set_en_pron_batch(list(pron_batch))
        if total > 0:
            _set_dataset("en", "CMUdict")
        else:
            conn.rollback()
    logger.info("[en@CMUdict] %d", total)
    return total > 0


# ── French: Lexique ──


def _import_french() -> bool:
    """Import Lexique382 (French word forms).

    The real syllable structure is derived by FrenchAnalyzer.
    """
    from ..prosody.french import FrenchAnalyzer

    _fr_analyzer = FrenchAnalyzer()
    if _check_dataset("fr", "Lexique382"):
        logger.info("[fr] data already present, skipping")
        return True
    text = _download_text(
        _LEXIQUE_URL,
        timeout=15,
        expected_sha256=_active_sha256.get(_LEXIQUE_URL),
    )
    total = 0
    if text:
        lines = text.splitlines()
        if len(lines) > 1:
            with import_transaction() as conn:
                _sqlite_delete("fr")
                hdr = lines[0].split("\t")
                wc = next((i for i, h in enumerate(hdr) if h.lower() == "ortho"), 0)
                sc = next(
                    (i for i, h in enumerate(hdr) if h.lower() in ("nbsyl", "nbsyll")),
                    -1,
                )
                pc = next((i for i, h in enumerate(hdr) if h.lower() == "phon"), -1)
                seen: set[str] = set()
                batch: list[Word] = []
                for line in lines[1:]:
                    cols = line.split("\t")
                    if len(cols) <= wc:
                        continue
                    w = cols[wc].strip().lower()
                    if not w or w in seen:
                        continue
                    seen.add(w)
                    n = 1
                    if sc >= 0 and sc < len(cols):
                        try:
                            n = int(cols[sc])
                        except ValueError:
                            n = 1
                    phon = cols[pc] if pc >= 0 and pc < len(cols) else ""
                    syls = _fr_analyzer._syllabify_word(w)
                    n = max(n, 1)
                    if not syls:
                        syls = [
                            Syllable(
                                nucleus="?",
                                attributes={"tone": "", "stress": "", "length": ""},
                            )
                            for _ in range(n)
                        ]
                    elif len(syls) != n:
                        placeholder = Syllable(
                            nucleus="?",
                            attributes={"tone": "", "stress": "", "length": ""},
                        )
                        if len(syls) < n:
                            while len(syls) < n:
                                syls.append(placeholder)
                        else:
                            syls = syls[:n]
                    batch.append(
                        Word(text=w, language="fr", syllables=syls, meaning=phon)
                    )
                    total += 1
                    if len(batch) >= 500:
                        insert_words(batch)
                        batch.clear()
                if batch:
                    insert_words(batch)
                if total > 0:
                    _set_dataset("fr", "Lexique382")
                else:
                    conn.rollback()
    logger.info("[fr@Lexique] %d", total)
    return total > 0


# ── Italian: GLAW-IT ──


def _consume_glaw(raw: bytes, append: Any) -> None:
    """Stream-parse a GLAW-IT XML payload and append each word."""
    import bz2

    if raw[:3] == b"BZh":
        stream: Any = bz2.BZ2File(io.BytesIO(raw), "rb")
    else:
        stream = io.BytesIO(raw)
    try:
        capped = _CappedStream(stream, MAX_DECOMPRESSED_BYTES)
        for _event, article in ET.iterparse(capped, events=("end",)):
            if article.tag != "article":
                continue
            title_el = article.find("title")
            title = ""
            if title_el is not None and title_el.text:
                title = title_el.text.strip()
            if title:
                meaning = ""
                for definitions in article.iter("definitions"):
                    gloss = definitions.find(".//gloss")
                    if gloss is None:
                        continue
                    txt = gloss.find(".//txt")
                    text_value = txt.text if txt is not None and txt.text else ""
                    if not text_value:
                        text_value = "".join(gloss.itertext()).strip()
                    if text_value:
                        meaning = text_value.strip()[:120]
                        break
                append(title, meaning)
                for element in article.iter():
                    form = element.attrib.get("form")
                    if form:
                        append(form, "")
            article.clear()
    finally:
        stream.close()


def _import_italian() -> bool:
    """Import GLAW-IT (Italian word forms and meanings)."""
    if _check_dataset("it", "GLAW-IT"):
        logger.info("[it] data already present, skipping")
        return True
    from ..prosody.italian import ItalianAnalyzer

    raw = _download_bytes(
        _GLAWIT_URL, timeout=120, expected_sha256=_active_sha256.get(_GLAWIT_URL)
    )
    if raw is None:
        logger.warning("[it] GLAW-IT download failed")
        return False
    analyzer = ItalianAnalyzer()
    seen: set[str] = set()
    batch: list[Word] = []
    total = 0

    def _syllables(word: str) -> list[Syllable]:
        """Compute syllables, falling back to placeholder syllables."""
        syls = analyzer._syllabify_word(word)
        if not syls:
            count = max(analyzer.count_syllables_in_word(word), 1)
            syls = [
                Syllable(
                    nucleus="?",
                    attributes={"tone": "", "stress": "", "length": ""},
                )
                for _ in range(count)
            ]
        return syls

    def _append(word: str, meaning: str) -> None:
        """Append one unique word to the batch and flush if needed."""
        nonlocal total
        w = word.strip().lower()
        if not w or w in seen:
            return
        seen.add(w)
        batch.append(
            Word(text=w, language="it", syllables=_syllables(w), meaning=meaning)
        )
        total += 1
        if len(batch) >= 500:
            insert_words(batch)
            batch.clear()

    try:
        with import_transaction() as conn:
            _sqlite_delete("it")
            _consume_glaw(raw, _append)
            if total > 0:
                if batch:
                    insert_words(batch)
                _set_dataset("it", "GLAW-IT")
            else:
                conn.rollback()
    except Exception as e:  # noqa: BLE001 - corrupt/truncated payload or XML
        logger.warning("[it] GLAW-IT error: %s", e)
        return False
    if total == 0:
        logger.warning("[it] GLAW-IT contained no articles")
        return False
    logger.info("[it@GLAW-IT] %d", total)
    return True


# ── Latin: Lewis & Short ──


def _import_latin() -> bool:
    """Import Lewis & Short (Latin entries).

    Vowel length is judged by orthographic heuristics.
    """
    if _check_dataset("la", "Lewis-Short"):
        logger.info("[la] data already present, skipping")
        return True
    from ..prosody.latin import LatinAnalyzer

    analyzer = LatinAnalyzer()
    seen: set[str] = set()
    batch: list[Word] = []
    total = 0
    text = _download_text(
        _LS_URL, timeout=60, expected_sha256=_active_sha256.get(_LS_URL)
    )
    if text:
        with import_transaction() as conn:
            _sqlite_delete("la")
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                if line[0] in "[({\"'":
                    continue
                parts = line.split(None, 1)
                w = parts[0].strip().lower()
                clean = re.sub(r"[^a-zāēīōūȳăĕĭŏŭ]", "", w)
                if not clean or clean in seen:
                    continue
                meaning = parts[1].strip()[:120] if len(parts) > 1 else ""
                seen.add(clean)
                syllables = analyzer.analyze_line(clean)
                if not syllables:
                    syllables = [
                        Syllable(
                            nucleus="?",
                            attributes={"tone": "", "stress": "", "length": ""},
                        )
                        for _ in range(len(clean))
                    ]
                batch.append(
                    Word(
                        text=clean, language="la", syllables=syllables, meaning=meaning
                    )
                )
                total += 1
                if len(batch) >= 500:
                    insert_words(batch)
                    batch.clear()
            if batch:
                insert_words(batch)
            if total > 0:
                _set_dataset("la", "Lewis-Short")
            else:
                conn.rollback()
    logger.info("[la@L&S] %d", total)
    return total > 0


def import_all() -> dict[str, Any]:
    """Import every language vocabulary (idempotent; imported datasets are skipped)."""
    global _import_status
    init_db()
    logger.info("[StanzaWeaver] Importing vocabulary...")
    languages: dict[str, dict[str, str]] = {}
    failures: list[str] = []
    steps: list[tuple[str, object]] = [
        ("zh", _import_chinese),
        ("en", _import_english),
        ("fr", _import_french),
        ("it", _import_italian),
        ("la", _import_latin),
    ]
    for lang, importer_func in steps:
        try:
            result = importer_func()  # type: ignore[operator]
            if result is False:
                languages[lang] = {
                    "status": "failed",
                    "error": "dataset download or parsing failed",
                }
                failures.append(lang)
            else:
                languages[lang] = {"status": "ok", "error": ""}
        except Exception as e:  # noqa: BLE001 - isolate language failures
            logger.warning(
                "[StanzaWeaver] Vocabulary import for %s failed: %s", lang, e
            )
            languages[lang] = {"status": "failed", "error": str(e)}
            failures.append(lang)
    _import_status = {"languages": languages, "failures": failures}
    logger.info("[StanzaWeaver] Ready")
    return get_import_status()
