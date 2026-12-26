# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Fetch and pin the raw lexicon snapshots bundled with StanzaWeaver."""

from __future__ import annotations

import bz2
import gzip
import hashlib
import io
import json
import urllib.request
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "bundled_data"
USER_AGENT = "Mozilla/5.0 (StanzaWeaver lexicon snapshot builder)"

DATASETS: dict[str, dict[str, Any]] = {
    "zh": {
        "name": "CC-CEDICT",
        "file": "zh/cedict.txt.gz",
        "compression": "gzip",
        "source_url": (
            "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz"
        ),
        "update_url": (
            "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz"
        ),
        "remote_compression": "gzip",
        "license": "CC-BY-SA-4.0",
        "attribution": (
            "CC-CEDICT - https://www.mdbg.net/chinese/dictionary?page=cc-cedict "
            "(CC BY-SA 4.0)"
        ),
    },
    "en": {
        "name": "CMUdict",
        "file": "en/cmudict.txt.gz",
        "compression": "gzip",
        "source_url": (
            "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/"
            "packages/corpora/cmudict.zip"
        ),
        "update_url": (
            "https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/"
            "packages/corpora/cmudict.zip"
        ),
        "remote_compression": "zip-cmudict",
        "version": "nltk-data-gh-pages",
        "license": "BSD-2-Clause",
        "attribution": (
            "The Carnegie Mellon Pronouncing Dictionary (CMUdict), "
            "Copyright (C) 1993-2008 Carnegie Mellon University."
        ),
    },
    "fr": {
        "name": "Lexique382",
        "file": "fr/lexique382.tsv.gz",
        "compression": "gzip",
        "source_url": "https://www.lexique.org/databases/Lexique382/Lexique382.tsv",
        "update_url": "https://www.lexique.org/databases/Lexique382/Lexique382.tsv",
        "remote_compression": "none",
        "version": "Lexique382",
        "license": "CC-BY-SA-4.0",
        "attribution": (
            "Lexique382 - New, Pallier, Schalchli & Bourgin, "
            "https://www.lexique.org/ (CC BY-SA 4.0)"
        ),
    },
    "it": {
        "name": "GLAW-IT",
        "file": "it/glawit.xml.bz2",
        "compression": "bz2",
        "source_url": (
            "https://redac.univ-tlse2.fr/lexicons/glawit/glawit_2017-06-09.xml.bz2"
        ),
        "update_url": (
            "https://redac.univ-tlse2.fr/lexicons/glawit/glawit_2017-06-09.xml.bz2"
        ),
        "remote_compression": "bz2",
        "version": "glawit-2017-06-09",
        "license": "CC-BY-SA-3.0",
        "attribution": (
            "GLAW-IT - https://redac.univ-tlse2.fr/lexicons/glawit.html (CC BY-SA 3.0)"
        ),
    },
    "la": {
        "name": "Lewis-Short",
        "file": "la/lewis-short.txt.gz",
        "compression": "gzip",
        "source_url": (
            "https://raw.githubusercontent.com/josephholsten/"
            "plaintext-lewis-short/master/lewis-short.txt"
        ),
        "update_url": (
            "https://raw.githubusercontent.com/josephholsten/"
            "plaintext-lewis-short/master/lewis-short.txt"
        ),
        "remote_compression": "none",
        "version": "plaintext-lewis-short-master",
        "license": "CC-BY-SA-3.0",
        "attribution": (
            "Lewis & Short, A Latin Dictionary, Perseus Digital Library (CC BY-SA 3.0)"
        ),
    },
}


def _fetch(url: str, *, method: str = "GET") -> Any:
    """Open one upstream URL with a browser-like user agent."""
    request = urllib.request.Request(
        url, method=method, headers={"User-Agent": USER_AGENT}
    )
    return urllib.request.urlopen(request, timeout=120)


def _decompress(raw: bytes, compression: str) -> bytes:
    """Decompress a snapshot payload according to its container format."""
    if compression == "gzip":
        return gzip.decompress(raw)
    if compression == "bz2":
        return bz2.decompress(raw)
    return raw


def _compress(data: bytes, compression: str) -> bytes:
    """Compress logical bytes deterministically for a snapshot file."""
    if compression == "gzip":
        buffer = io.BytesIO()
        with gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as stream:
            stream.write(data)
        return buffer.getvalue()
    if compression == "bz2":
        return bz2.compress(data)
    return data


def _remote_key(url: str) -> str:
    """Return a stable HEAD-header fingerprint for a mutable update URL."""
    with _fetch(url, method="HEAD") as response:
        headers = response.headers
    parts = [
        headers.get("ETag", ""),
        headers.get("Last-Modified", ""),
        headers.get("Content-Length", ""),
    ]
    return "|".join(part.strip() for part in parts if part.strip())


def _snapshot_date() -> str:
    """Return the current UTC date used by generated snapshot metadata."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def main() -> None:
    """Download upstream datasets, normalize payloads, and write the manifest."""
    generated_at = _snapshot_date()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    licenses = OUTPUT / "licenses"
    licenses.mkdir(exist_ok=True)
    entries: dict[str, Any] = {}
    for lang, spec in DATASETS.items():
        raw = _fetch(spec["source_url"]).read()
        if lang == "en":
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                logical = archive.read("cmudict/cmudict")
                readme = archive.read("cmudict/README")
            (licenses / "CMUdict.txt").write_bytes(readme)
        else:
            logical = _decompress(raw, spec["remote_compression"])
        if lang in ("zh", "it"):
            stored = raw
        else:
            stored = _compress(logical, spec["compression"])
        version = f"snapshot-{generated_at}" if lang == "zh" else str(spec["version"])
        target = OUTPUT / spec["file"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(stored)
        entry = {
            "name": spec["name"],
            "file": spec["file"],
            "compression": spec["compression"],
            "sha256": hashlib.sha256(stored).hexdigest(),
            "size": len(stored),
            "content_sha256": hashlib.sha256(logical).hexdigest(),
            "content_size": len(logical),
            "source_url": spec["source_url"],
            "update_url": spec["update_url"],
            "remote_compression": spec["remote_compression"],
            "remote_key": (
                _remote_key(spec["update_url"]) if spec["update_url"] else None
            ),
            "version": version,
            "license": spec["license"],
        }
        entries[lang] = entry
        notice = licenses / f"{spec['name']}.txt"
        notice.write_text(
            spec["attribution"]
            + "\nSource: "
            + spec["source_url"]
            + "\nLicense: "
            + spec["license"]
            + "\n",
            encoding="utf-8",
        )
        print(f"[{lang}] {spec['name']}: {len(stored)} bytes")
    manifest = {
        "schema": 1,
        "generated_at": generated_at,
        "datasets": entries,
    }
    (OUTPUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[lexicon] wrote {OUTPUT / 'manifest.json'}")


if __name__ == "__main__":
    main()
