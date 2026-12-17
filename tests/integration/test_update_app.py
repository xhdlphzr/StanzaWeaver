# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Tests for the application version and update-check endpoints."""

from __future__ import annotations

import sys
from typing import Any

import pytest
from flask.testing import FlaskClient

import app as app_module
from src.update import UpdateError


@pytest.fixture()
def client() -> Any:
    """Provide a Flask test client."""
    app_module.app.testing = True
    with app_module.app.test_client() as flask_client:
        yield flask_client


def test_version_endpoint_source_mode(client: FlaskClient) -> None:
    """Version endpoint reports non-frozen source mode."""
    response = client.get("/api/version")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["status"] == "ok"
    assert payload["version"]
    assert payload["frozen"] is False
    assert payload["update_supported"] is False


def test_update_endpoint_disabled(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Update checks are disabled outside packaged builds."""
    monkeypatch.setenv("STANZAWEAVER_UPDATE_DISABLED", "1")
    response = client.get("/api/update/check")
    assert response.status_code == 200
    assert response.get_json()["status"] == "disabled"


def test_update_endpoint_success(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Packaged builds return the update-check result."""
    monkeypatch.delenv("STANZAWEAVER_UPDATE_DISABLED", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_module, "get_version", lambda: "1.0.0")
    monkeypatch.setattr(
        app_module,
        "check_for_update",
        lambda _version, **_kwargs: {
            "status": "ok",
            "available": True,
            "latest_version": "1.1.0",
        },
    )
    response = client.get("/api/update/check")
    assert response.status_code == 200
    assert response.get_json()["available"] is True


def test_update_endpoint_error(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Update errors are reported without crashing the app."""
    monkeypatch.delenv("STANZAWEAVER_UPDATE_DISABLED", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_module, "get_version", lambda: "1.0.0")

    def fail(_version: str, **_kwargs: Any) -> Any:
        raise UpdateError("offline")

    monkeypatch.setattr(app_module, "check_for_update", fail)
    response = client.get("/api/update/check")
    assert response.status_code == 502
    assert response.get_json()["status"] == "error"


def test_update_endpoint_passes_github_token(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The configured GitHub token is passed to the update checker."""
    monkeypatch.delenv("STANZAWEAVER_UPDATE_DISABLED", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    seen: list[str] = []

    def fake_check(
        _version: str, *, token: str = "", channel: str = "", force: bool = False
    ) -> dict[str, Any]:
        seen.append(f"{token}:{channel}")
        return {"status": "ok", "available": False}

    from src.config import get_config

    config = get_config()
    config.github_token = "tok"
    config.update_channel = "prerelease"
    monkeypatch.setattr(app_module, "check_for_update", fake_check)
    response = client.get("/api/update/check")
    assert response.status_code == 200
    assert seen == ["tok:prerelease"]
