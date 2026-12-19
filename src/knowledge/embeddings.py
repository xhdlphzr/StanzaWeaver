# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Entry vector reranking.

Rank candidate words by semantic similarity with a multilingual
sentence-transformers model; degrade silently to the original order when the
model is unavailable or offline.

No numpy dependency: ``encode(normalize_embeddings=True)`` already returns
normalized vectors, so pure-Python dot products are enough (and avoid pulling in
heavy numeric dependencies).
"""

import threading
import time
from typing import Any

from ..logging_setup import get_logger

_MODEL: Any = None
#: Error text from a failed model load; prevents retrying a download/load on
#: every search call while the process is running.
_MODEL_ERROR: str | None = None
_MODEL_ERROR_AT: float = 0.0
_MODEL_RETRY_INTERVAL = 300.0
_MODEL_LOCK = threading.Lock()
_MODEL_NAME = "paraphrase-multilingual-MiniLM-L12-v2"

logger = get_logger(__name__)


def _get_model() -> Any:
    """Load the embedding model lazily (only on the first call).

    Returns:
        SentenceTransformer instance (or any object exposing ``encode``).

    Raises:
        RuntimeError: A previous load attempt failed; the cached error is
            re-raised without trying again.

    """
    global _MODEL, _MODEL_ERROR, _MODEL_ERROR_AT
    with _MODEL_LOCK:
        if _MODEL_ERROR is not None:
            if time.monotonic() - _MODEL_ERROR_AT < _MODEL_RETRY_INTERVAL:
                raise RuntimeError(_MODEL_ERROR)
            _MODEL_ERROR = None
        if _MODEL is None:
            try:
                from sentence_transformers import SentenceTransformer

                _MODEL = SentenceTransformer(_MODEL_NAME)
            except Exception as exc:
                _MODEL_ERROR = f"{type(exc).__name__}: {exc}"
                _MODEL_ERROR_AT = time.monotonic()
                raise
    return _MODEL


def _to_float_list(vec: Any) -> list[float]:
    """Convert a vector to a list of floats.

    Accepts the numpy array or iterable returned by ``encode``.

    Args:
        vec: A single vector.

    Returns:
        A list of floats.

    """
    return [float(x) for x in vec]


def rerank(
    query: str, candidates: list[dict[str, Any]], top_k: int = 20
) -> list[dict[str, Any]]:
    """Rerank candidate words by semantic similarity.

    Args:
        query: Query text.
        candidates: List of candidate word dictionaries.
        top_k: Number of results to return.

    Returns:
        Reranked list (keeps the original order on failure).

    """
    if not query or not candidates:
        return candidates
    try:
        model = _get_model()
        texts = [str(c["text"]) for c in candidates]
        query_vec = _to_float_list(model.encode([query], normalize_embeddings=True)[0])
        doc_rows = model.encode(texts, normalize_embeddings=True)
        for c, row in zip(candidates, doc_rows):
            vec = _to_float_list(row)
            c["_score"] = sum(a * b for a, b in zip(query_vec, vec))
        candidates.sort(key=lambda c: float(c.get("_score", 0)), reverse=True)
    except Exception as exc:  # noqa: BLE001 - keep the original order on failure
        logger.warning("Embedding rerank unavailable: %s", exc)
    return candidates[:top_k]
