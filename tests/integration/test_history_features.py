# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for history search, pinning and migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from flask.testing import FlaskClient

import app as app_module


@pytest.fixture()
def isolated_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Point history at an isolated database for each test."""
    old = app_module._HISTORY_DB_PATH
    db = tmp_path / "history.db"
    app_module.set_history_db_path(db)
    yield db
    app_module.set_history_db_path(old)  # type: ignore[arg-type]


@pytest.fixture()
def client(isolated_history: Path) -> Any:
    """Provide a Flask test client with an isolated history db."""
    app_module.app.testing = True
    with app_module.app.test_client() as flask_client:
        yield flask_client


def _csrf() -> dict[str, str]:
    """Return CSRF JSON headers."""
    return {
        "X-CSRF-Token": app_module._CSRF_TOKEN,
        "Content-Type": "application/json",
    }


def _insert(db: Path, topic: str, poem: str, pinned: bool = False) -> int:
    """Insert one history row directly."""
    app_module._init_history_db()
    conn = sqlite3.connect(str(db))
    cursor = conn.execute(
        "INSERT INTO history (topic, template_name, poem, pinned) VALUES (?, ?, ?, ?)",
        (topic, "tmpl", poem, int(pinned)),
    )
    record_id = int(cursor.lastrowid or 0)
    conn.commit()
    conn.close()
    return record_id


def test_history_migration_adds_pinned(tmp_path: Path) -> None:
    """An old history table is migrated with a pinned column."""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE history (id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT, "
        "template_name TEXT, poem TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.commit()
    conn.close()
    old = app_module._HISTORY_DB_PATH
    app_module.set_history_db_path(db)
    try:
        app_module._init_history_db()
        conn = sqlite3.connect(str(db))
        columns = {row[1] for row in conn.execute("PRAGMA table_info(history)")}
        conn.close()
        assert "pinned" in columns
        assert "centered" in columns
    finally:
        app_module.set_history_db_path(old)  # type: ignore[arg-type]


def test_history_persists_centered_flag(
    client: FlaskClient, isolated_history: Path
) -> None:
    """New records persist ci left alignment; legacy rows keep unknown state."""
    response = client.post(
        "/api/history",
        json={
            "topic": "主题",
            "template_name": "词牌",
            "poem": "诗句",
            "centered": False,
        },
        headers=_csrf(),
    )
    assert response.status_code == 200
    rows = client.get("/api/history").get_json()
    assert rows[0]["centered"] is False
    _insert(isolated_history, "旧主题", "旧诗句")
    legacy = client.get("/api/history").get_json()
    assert legacy[0]["centered"] is None


def test_history_search_and_pin_order(
    client: FlaskClient, isolated_history: Path
) -> None:
    """Search filters records and pinned rows sort first."""
    first = _insert(isolated_history, "春夜", "床前明月光", pinned=False)
    second = _insert(isolated_history, "秋思", "疑是地上霜", pinned=True)
    result = client.get("/api/history?q=春").get_json()
    assert [row["id"] for row in result] == [first]
    all_rows = client.get("/api/history").get_json()
    assert [row["id"] for row in all_rows] == [second, first]
    assert all_rows[0]["pinned"] is True


def test_history_pin_requires_csrf(client: FlaskClient, isolated_history: Path) -> None:
    """Pin endpoint rejects missing CSRF and malformed bodies."""
    record_id = _insert(isolated_history, "主题", "诗句")
    assert (
        client.post(
            "/api/history/pin", json={"id": record_id, "pinned": True}
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/history/pin",
            data="x",
            headers={"X-CSRF-Token": app_module._CSRF_TOKEN},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/history/pin",
            json={"id": "bad"},
            headers=_csrf(),
        ).status_code
        == 400
    )
    response = client.post(
        "/api/history/pin",
        json={"id": record_id, "pinned": True},
        headers=_csrf(),
    )
    assert response.status_code == 200
    assert response.get_json()["pinned"] is True
    assert client.get("/api/history").get_json()[0]["pinned"] is True
