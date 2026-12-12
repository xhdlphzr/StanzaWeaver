# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Additional app branch coverage tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from flask.testing import FlaskClient

import app as app_module


@pytest.fixture()
def client() -> Any:
    """Provide a Flask test client."""
    app_module.app.testing = True
    with app_module.app.test_client() as flask_client:
        yield flask_client


def _csrf() -> dict[str, str]:
    """Return CSRF JSON headers."""
    return {
        "X-CSRF-Token": app_module._CSRF_TOKEN,
        "Content-Type": "application/json",
    }


def test_merge_order_previous_and_following_paths() -> None:
    """Merge order covers previous-anchor and following-anchor branches."""
    assert app_module._merge_template_order(["a"], ["a", "b"]) == ["a", "b"]
    assert app_module._merge_template_order(["b"], ["a", "b"]) == ["a", "b"]
    assert app_module._merge_template_order([], ["a"]) == ["a"]
    assert app_module._merge_template_order(["a"], ["a", "b", "c"]) == [
        "a",
        "b",
        "c",
    ]


def test_template_source_code_module_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A template class whose module is unavailable returns class source."""
    from src.templates import get

    monkeypatch.setattr(
        app_module,
        "sys",
        SimpleNamespace(modules=SimpleNamespace(get=lambda _name: None)),
    )
    code = app_module._template_source_code("zh_wujue", get("zh_wujue"))
    assert "class" in code


def test_ai_code_already_carried(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AI rewrite success does not duplicate an existing ai_code entry."""
    from src.templates import convert as convert_mod

    monkeypatch.setattr(
        "src.config.get_config",
        lambda: SimpleNamespace(editor={"api_key": "k"}),
    )
    monkeypatch.setattr(
        app_module, "_template_source_code", lambda _key, _tpl: "SOURCE"
    )
    monkeypatch.setattr(
        convert_mod,
        "convert_template",
        lambda *_args, **_kwargs: (
            {
                "source_language": "zh",
                "carried_rules": ["ai_code"],
                "mapped": {},
            },
            None,
        ),
    )

    class _Rewriter:
        def __init__(self, _config: Any) -> None:
            pass

        def rewrite(self, **_kwargs: Any) -> dict[str, Any]:
            return {"status": "ok", "code": "CODE", "notes": "n"}

    monkeypatch.setattr("src.agents.editor_ai.TemplateCodeRewriter", _Rewriter)
    response = client.post(
        "/api/templates/convert",
        json={
            "base_template_key": "zh_wujue",
            "language": "en",
            "ai_rewrite_code": True,
        },
        headers=_csrf(),
    )
    assert response.status_code == 200
    assert response.get_json()["carried_rules"] == ["ai_code"]


def test_config_language_absent_and_invalid(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Config save covers missing and unsupported language values."""
    from src.config import get_config

    config = get_config()
    monkeypatch.setattr(config, "save", lambda: None)
    assert (
        client.post("/api/config", json={"writer": {}}, headers=_csrf()).status_code
        == 200
    )
    assert (
        client.post("/api/config", json={"language": "fr"}, headers=_csrf()).status_code
        == 200
    )


def test_custom_code_blank_lines() -> None:
    """Blank lines in custom code are skipped."""
    code = app_module._build_custom_template_code(
        "Name",
        "zh",
        4,
        [5, 5, 5, 5],
        "tone",
        [],
        "x = 1\n\n",
        "CustomX",
        "custom_x",
    )
    assert "x = 1" in code


def test_generate_paused_without_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """A paused pipeline with no remembered state still exits cleanly."""
    from unittest.mock import patch

    from src.pipeline.pipeline import GenerationPaused, PoetryPipeline

    def fake_run(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise GenerationPaused("paused")

    monkeypatch.setattr(PoetryPipeline, "run", fake_run)
    with (
        patch.object(app_module, "request", SimpleNamespace(sid="no-state-pause")),
        patch.object(app_module.socketio, "emit") as emitted,
    ):
        app_module.handle_generate({"topic": "t", "template_key": "zh_wujue"})
        for _ in range(50):
            if emitted.called:
                break
            import time

            time.sleep(0.01)
        assert not emitted.called
