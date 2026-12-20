# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Flask integration tests for lexicon snapshot update endpoints."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from flask.testing import FlaskClient

import app as app_module
from src.knowledge import lexicon_updates


def _csrf() -> dict[str, str]:
    """Return CSRF headers for JSON POST requests."""
    return {"X-CSRF-Token": app_module._CSRF_TOKEN}


def _state(**overrides: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "updating": False,
        "update_available": True,
        "languages": [{"code": "zh", "name": "CC-CEDICT", "version": "v1"}],
        "last_error": "",
    }
    value.update(overrides)
    return value


@pytest.fixture()
def client() -> Iterator[FlaskClient]:
    """Provide a Flask test client."""
    app_module.app.testing = True
    with app_module.app.test_client() as flask_client:
        yield flask_client


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "_vocab_importing", False)
    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: _state(update_available=False, languages=[]),
    )


def test_lexicon_update_status_reports_and_refreshes(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET status returns idle state; refresh forces a remote check."""
    resp = client.get("/api/lexicon/update/status")
    assert resp.status_code == 200
    assert resp.get_json()["update_available"] is False

    calls: list[bool] = []

    def _check(force: bool = False) -> dict[str, Any]:
        calls.append(force)
        return _state()

    monkeypatch.setattr(lexicon_updates, "check_lexicon_updates", _check)
    refreshed = client.get("/api/lexicon/update/status?refresh=1")
    assert refreshed.status_code == 200
    assert calls == [True]
    assert refreshed.get_json()["languages"][0]["code"] == "zh"


def test_lexicon_update_status_handles_exception(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unexpected status errors degrade to a safe empty payload."""
    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: (_ for _ in ()).throw(RuntimeError("status boom")),
    )
    resp = client.get("/api/lexicon/update/status")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["update_available"] is False
    assert "status boom" in data["last_error"]


def test_lexicon_update_post_validation_and_start(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST requires CSRF, idle import, availability, and starts once."""
    assert client.post("/api/lexicon/update").status_code == 403

    monkeypatch.setattr(app_module, "_vocab_importing", True)
    importing = client.post("/api/lexicon/update", headers=_csrf())
    assert importing.status_code == 409
    assert "import" in importing.get_json()["message"].lower()
    monkeypatch.setattr(app_module, "_vocab_importing", False)

    # No updates available.
    unavailable = client.post("/api/lexicon/update", headers=_csrf())
    assert unavailable.status_code == 409
    assert "No lexicon updates" in unavailable.get_json()["message"]

    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: _state(updating=True),
    )
    busy = client.post("/api/lexicon/update", headers=_csrf())
    assert busy.status_code == 409
    assert "already in progress" in busy.get_json()["message"]

    monkeypatch.setattr(
        lexicon_updates,
        "lexicon_update_status",
        lambda: _state(),
    )
    starts: list[bool] = []

    def _start() -> dict[str, Any]:
        starts.append(True)
        return _state(updating=True)

    monkeypatch.setattr(lexicon_updates, "start_lexicon_update", _start)
    started = client.post("/api/lexicon/update", headers=_csrf())
    assert started.status_code == 202
    assert starts == [True]
    assert started.get_json()["updating"] is True

    monkeypatch.setattr(
        lexicon_updates,
        "start_lexicon_update",
        lambda: _state(updating=False, last_error="worker start failed"),
    )
    failed = client.post("/api/lexicon/update", headers=_csrf())
    assert failed.status_code == 500
    assert "worker start failed" in failed.get_json()["message"]
