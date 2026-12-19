# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression tests for app.py hardening fixes.

Covers local Host validation, custom-template name/constraint validation and
rollback, history migration/search/pin robustness, transactional config saves,
validation runtime errors, update refresh, import status and paused payload
fields.
"""

from __future__ import annotations

import builtins
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
from flask.testing import FlaskClient

import app as app_module
from src.config import Config
from src.pipeline.pipeline import PipelineState

INJECTION_ATTR = "_SW_TEMPLATE_INJECTION"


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


def _template_body(**overrides: Any) -> dict[str, Any]:
    """Build a minimal valid custom-template payload."""
    body: dict[str, Any] = {
        "name": "demo",
        "language": "zh",
        "lines": 1,
        "syllables_per_line": [5],
        "constraints": [],
        "code": "",
    }
    body.update(overrides)
    return body


@pytest.fixture()
def templates_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Redirect custom templates to a temp dir and restore the registry."""
    from src.templates import _registry

    snapshot = dict(_registry)
    target = tmp_path / "templates"
    monkeypatch.setenv("STANZAWEAVER_TEMPLATES_DIR", str(target))
    yield target
    _registry.clear()
    _registry.update(snapshot)


# --------------------------------------------------------------------------- #
# Host allowlist
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "localhost.evil.example",
        "127.0.0.1.evil.example",
        "localhost-other.example",
        "127.0.0.1.nip.io:5000",
        "127.0.0.1@evil.example",
        "localhost:5000@evil.example",
        "127.0.0.1/evil",
        "127.0.0.1:notaport",
        "[::1",
    ],
)
def test_host_guard_rejects_lookalike_hosts(host: str) -> None:
    """Only exact local hostnames are accepted; lookalikes and malformed hosts are not."""
    with app_module.app.test_request_context("/", headers={"Host": host}):
        resp = app_module._guard_local_access()
    assert resp is not None
    assert resp[1] == 403


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "127.0.0.1:5000",
        "localhost",
        "localhost:5000",
        "LOCALHOST:5000",
        "[::1]",
        "[::1]:5000",
    ],
)
def test_host_guard_accepts_exact_local_hosts(host: str) -> None:
    """Exact local hostnames, including bracketed IPv6 loopback, are accepted."""
    with app_module.app.test_request_context("/", headers={"Host": host}):
        assert app_module._guard_local_access() is None


def test_host_guard_blocks_lookalike_http_request(client: FlaskClient) -> None:
    """A lookalike Host header cannot reach the templates API."""
    resp = client.get("/api/templates", headers={"Host": "localhost.evil.example"})
    assert resp.status_code == 403


# --------------------------------------------------------------------------- #
# Custom template names, collisions, rollback and constraint validation
# --------------------------------------------------------------------------- #
def test_template_name_with_newline_is_rejected(
    client: FlaskClient, templates_env: Path
) -> None:
    """A newline in the template name must not inject module-level code."""
    name = f"Pwn\nimport builtins; builtins.{INJECTION_ATTR} = True\n#"
    resp = client.post(
        "/api/templates/custom",
        json=_template_body(name=name),
        headers=_csrf(),
    )
    assert resp.status_code == 400
    assert "single line" in resp.get_json()["message"]
    assert not hasattr(builtins, INJECTION_ATTR)
    assert not list(templates_env.glob("custom_*.py"))


def test_build_custom_template_code_escapes_newlines_in_name() -> None:
    """Even direct source generation escapes newline characters in the display name."""
    name = f"Pwn\nimport builtins; builtins.{INJECTION_ATTR} = True\n#"
    safe_name = re.sub(r"\W+", "_", name).strip("_")
    class_name = f"Custom{safe_name.title().replace('_', '')}Template"
    code = app_module._build_custom_template_code(
        name=name,
        language="zh",
        lines=1,
        syllables_per_line=[5],
        dimension="tone",
        constraints=[[]],
        custom_code="",
        class_name=class_name,
        file_key=f"custom_{safe_name}",
    )
    compile(code, "<custom_injection>", "exec")
    namespace: dict[str, Any] = {
        "__name__": "src.templates._injection_test",
        "__package__": "src.templates",
    }
    exec(compile(code, "<custom_injection>", "exec"), namespace)  # noqa: S102
    assert not hasattr(builtins, INJECTION_ATTR)
    assert namespace[class_name].name == name


@pytest.mark.parametrize("name", ["x²", "½", "abc٣"])
def test_template_name_with_invalid_identifier_is_rejected(
    client: FlaskClient, templates_env: Path, name: str
) -> None:
    """Names whose generated class/function is not a Python identifier are rejected."""
    resp = client.post(
        "/api/templates/custom",
        json=_template_body(name=name),
        headers=_csrf(),
    )
    assert resp.status_code == 400
    assert "identifier" in resp.get_json()["message"]
    assert not list(templates_env.glob("custom_*.py"))


def test_template_name_collision_after_normalization_is_rejected(
    client: FlaskClient, templates_env: Path
) -> None:
    """Two names normalizing to the same file key cannot overwrite each other."""
    from src.templates import _registry

    first = client.post(
        "/api/templates/custom",
        json=_template_body(name="dup name"),
        headers=_csrf(),
    )
    assert first.status_code == 200
    path = templates_env / "custom_dup_name.py"
    original = path.read_text(encoding="utf-8")
    second = client.post(
        "/api/templates/custom",
        json=_template_body(name="dup-name"),
        headers=_csrf(),
    )
    assert second.status_code == 409
    assert "already exists" in second.get_json()["message"]
    assert path.read_text(encoding="utf-8") == original
    assert _registry["custom_dup_name"].name == "dup name"


def test_template_name_case_collision_is_rejected(
    client: FlaskClient, templates_env: Path
) -> None:
    """Names differing only by case collide across Windows filesystems."""
    from src.templates import _registry

    assert (
        client.post(
            "/api/templates/custom",
            json=_template_body(name="casetest"),
            headers=_csrf(),
        ).status_code
        == 200
    )
    resp = client.post(
        "/api/templates/custom",
        json=_template_body(name="CASETEST"),
        headers=_csrf(),
    )
    assert resp.status_code == 409
    assert "already exists" in resp.get_json()["message"]
    assert [p.name for p in templates_env.glob("custom_*.py")] == ["custom_casetest.py"]
    assert _registry["custom_casetest"].name == "casetest"


def test_template_name_starting_with_custom_prefix_registers(
    client: FlaskClient, templates_env: Path
) -> None:
    """A name containing 'custom_' still generates a matching register function."""
    from src.templates import _registry

    resp = client.post(
        "/api/templates/custom",
        json=_template_body(name="custom_demo"),
        headers=_csrf(),
    )
    assert resp.status_code == 200
    key = resp.get_json()["key"]
    assert key == "custom_custom_demo"
    assert key in _registry
    path = templates_env / "custom_custom_demo.py"
    assert path.exists()
    assert "def register_custom_custom_demo()" in path.read_text(encoding="utf-8")

    _registry.pop(key)
    app_module._register_custom_templates()
    assert key in _registry


def test_template_registration_failure_rolls_back_file_and_registry(
    client: FlaskClient,
    templates_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A module that registers then raises is unregistered and its file removed."""
    from src.templates import PoetryTemplate, _registry, register

    def _boom_load(file_path: Path) -> Any:
        class _Boom(PoetryTemplate):
            name = "boom"
            language = "zh"
            lines = 1
            syllables_per_line = (5,)

        register("custom_rollback", _Boom())
        raise RuntimeError("registration boom")

    monkeypatch.setattr(app_module, "_load_custom_template_module", _boom_load)
    resp = client.post(
        "/api/templates/custom",
        json=_template_body(name="rollback"),
        headers=_csrf(),
    )
    assert resp.status_code == 500
    assert "Template registration failed" in resp.get_json()["message"]
    assert not (templates_env / "custom_rollback.py").exists()
    assert "custom_rollback" not in _registry


def test_template_missing_register_function_is_failure(
    client: FlaskClient,
    templates_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A module without the expected register function is not reported as created."""
    from types import SimpleNamespace

    from src.templates import _registry

    monkeypatch.setattr(
        app_module, "_load_custom_template_module", lambda _path: SimpleNamespace()
    )
    resp = client.post(
        "/api/templates/custom",
        json=_template_body(name="noreg"),
        headers=_csrf(),
    )
    assert resp.status_code == 500
    assert "registration" in resp.get_json()["message"].lower()
    assert not (templates_env / "custom_noreg.py").exists()
    assert "custom_noreg" not in _registry


def test_template_invalid_custom_code_is_not_written(
    client: FlaskClient, templates_env: Path
) -> None:
    """Generated source is compiled before touching the templates directory."""
    resp = client.post(
        "/api/templates/custom",
        json=_template_body(name="syntaxbad", code="def broken(:\n"),
        headers=_csrf(),
    )
    assert resp.status_code == 500
    assert "invalid" in resp.get_json()["message"].lower()
    assert not (templates_env / "custom_syntaxbad.py").exists()


def test_template_write_failure_leaves_no_file(
    client: FlaskClient,
    templates_env: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A write failure returns 500 and does not leave a partial file behind."""
    original = Path.write_text

    def _partial_write(self: Path, data: str, *a: Any, **k: Any) -> int:
        if self.name.startswith("custom_"):
            original(self, data[:20], *a, **k)
            raise OSError("disk full")
        return original(self, data, *a, **k)

    monkeypatch.setattr(Path, "write_text", _partial_write)
    resp = client.post(
        "/api/templates/custom",
        json=_template_body(name="writefail"),
        headers=_csrf(),
    )
    assert resp.status_code == 500
    assert "Failed to write template file" in resp.get_json()["message"]
    assert not (templates_env / "custom_writefail.py").exists()


@pytest.mark.parametrize(
    "payload",
    [
        {"constraints": "bad"},
        {"constraints": [[]], "alternatives": "bad"},
        {"alternatives": ["bad"]},
        {"constraints": ["bad-line"]},
        {"constraints": [[[]]]},
        {"constraints": [[{"attributes": "x"}]]},
        {"constraints": [[{"attributes": {"tone": ["x"]}}]]},
    ],
)
def test_route_rejects_malformed_constraints(
    client: FlaskClient, templates_env: Path, payload: dict[str, Any]
) -> None:
    """Malformed constraint tables/lines/cells/attributes return 400 JSON."""
    resp = client.post(
        "/api/templates/custom",
        json=_template_body(**payload),
        headers=_csrf(),
    )
    assert resp.status_code == 400
    assert resp.is_json
    assert "constraint" in resp.get_json()["message"].lower()
    assert not list(templates_env.glob("custom_*.py"))


def test_create_helper_rejects_malformed_constraints() -> None:
    """The persist helper itself validates constraint cells."""
    status, payload = app_module._create_custom_template(
        name="badcell",
        language="zh",
        lines=1,
        syllables_per_line=[1],
        alternatives=[[[{"attributes": "x"}]]],
        custom_code="",
    )
    assert status == 400
    assert "constraint" in payload["message"].lower()


# --------------------------------------------------------------------------- #
# History: migration concurrency, pin/search validation, DB errors
# --------------------------------------------------------------------------- #
def _set_history_db(db: Path) -> Path | None:
    """Point history at a temporary DB and return the previous path."""
    old = app_module._HISTORY_DB_PATH
    app_module.set_history_db_path(db)
    return old


def _insert_history(topic: str, poem: str, pinned: bool = False) -> int:
    """Insert a history row directly and return its id."""
    app_module._init_history_db()
    conn = sqlite3.connect(str(app_module.get_history_db_path()))
    try:
        cursor = conn.execute(
            "INSERT INTO history (topic, template_name, poem, pinned) VALUES (?, ?, ?, ?)",
            (topic, "tmpl", poem, int(pinned)),
        )
        conn.commit()
        return int(cursor.lastrowid or 0)
    finally:
        conn.close()


def test_history_migration_concurrent_is_idempotent(tmp_path: Path) -> None:
    """Concurrent first-run requests on a legacy DB must not fail the migration."""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE history (id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT, "
        "template_name TEXT, poem TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.commit()
    conn.close()
    old = _set_history_db(db)
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def _migrate() -> None:
        try:
            barrier.wait()
            app_module._init_history_db()
        except BaseException as exc:  # noqa: BLE001 - collected for assertion
            errors.append(exc)

    try:
        threads = [threading.Thread(target=_migrate) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        conn = sqlite3.connect(str(db))
        columns = {row[1] for row in conn.execute("PRAGMA table_info(history)")}
        conn.close()
        assert "pinned" in columns
    finally:
        app_module.set_history_db_path(old)  # type: ignore[arg-type]


def test_history_pin_missing_record_returns_not_found(client: FlaskClient) -> None:
    """Pinning a nonexistent id must not report success."""
    resp = client.post(
        "/api/history/pin",
        json={"id": 999999, "pinned": True},
        headers=_csrf(),
    )
    assert resp.status_code == 404
    assert resp.get_json()["status"] == "error"


def test_history_pin_rejects_non_boolean_pinned(client: FlaskClient) -> None:
    """A string 'false' must not be coerced into a truthy pinned value."""
    record_id = _insert_history("主题", "诗句")
    resp = client.post(
        "/api/history/pin",
        json={"id": record_id, "pinned": "false"},
        headers=_csrf(),
    )
    assert resp.status_code == 400
    rows = client.get("/api/history").get_json()
    assert next(row for row in rows if row["id"] == record_id)["pinned"] is False


def test_history_search_escapes_like_wildcards(client: FlaskClient) -> None:
    """Search treats '%' and '_' as literal characters."""
    percent_id = _insert_history("100% real", "poem-percent")
    underscore_id = _insert_history("a_b", "poem-underscore")
    other_id = _insert_history("axb", "poem-other")
    percent_rows = client.get("/api/history", query_string={"q": "100%"}).get_json()
    assert [row["id"] for row in percent_rows] == [percent_id]
    underscore_rows = client.get("/api/history", query_string={"q": "a_b"}).get_json()
    assert [row["id"] for row in underscore_rows] == [underscore_id]
    all_rows = client.get("/api/history", query_string={"q": "%"}).get_json()
    assert [row["id"] for row in all_rows] == [percent_id]
    assert other_id not in {row["id"] for row in all_rows}


def test_history_db_errors_return_json(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite failures in read, pin and save routes become JSON 500 errors."""

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(sqlite3, "connect", _boom)
    read = client.get("/api/history")
    assert read.status_code == 500
    assert read.is_json
    assert read.get_json()["status"] == "error"
    pin = client.post(
        "/api/history/pin", json={"id": 1, "pinned": True}, headers=_csrf()
    )
    assert pin.status_code == 500
    assert pin.is_json
    assert pin.get_json()["status"] == "error"
    save = client.post(
        "/api/history",
        json={"topic": "t", "template_name": "x", "poem": "p"},
        headers=_csrf(),
    )
    assert save.status_code == 500
    assert save.is_json
    assert save.get_json()["status"] == "error"


# --------------------------------------------------------------------------- #
# Transactional config save
# --------------------------------------------------------------------------- #
WRITER = {"base_url": "http://w", "api_key": "wk", "model": "wm"}
CHECKER = {"base_url": "http://c", "api_key": "ck", "model": "cm"}


def test_rejected_config_does_not_mutate_live_config(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A later invalid field must not leave earlier valid fields applied."""
    cfg = Config(tmp_path / "cfg.json")
    monkeypatch.setattr("src.config.get_config", lambda: cfg)
    resp = client.post(
        "/api/config",
        json={"writer": WRITER, "checker": "oops"},
        headers=_csrf(),
    )
    assert resp.status_code == 400
    assert cfg.writer["base_url"] == "https://api.openai.com/v1"
    assert cfg.writer["api_key"] == ""
    assert not (tmp_path / "cfg.json").exists()


def test_rejected_config_token_not_persisted_later(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Rejected token/channel values are not saved by a later valid request."""
    cfg = Config(tmp_path / "cfg.json")
    monkeypatch.setattr("src.config.get_config", lambda: cfg)
    bad = client.post(
        "/api/config",
        json={"github_token": "ghp_secret", "update_channel": "nightly"},
        headers=_csrf(),
    )
    assert bad.status_code == 400
    assert cfg.github_token == ""
    ok = client.post("/api/config", json={"language": "zh"}, headers=_csrf())
    assert ok.status_code == 200
    assert cfg.github_token == ""
    assert cfg.update_channel == "stable"
    assert "github_token" not in cfg.data


def test_config_save_failure_rolls_back_memory(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A Config.save OSError returns JSON 500 and leaves live config unchanged."""
    cfg = Config(tmp_path / "cfg.json")
    monkeypatch.setattr("src.config.get_config", lambda: cfg)

    def _boom() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(cfg, "save", _boom)
    resp = client.post(
        "/api/config",
        json={"writer": WRITER, "language": "zh", "github_token": "tok"},
        headers=_csrf(),
    )
    assert resp.status_code == 500
    assert resp.is_json
    assert resp.get_json()["status"] == "error"
    assert cfg.writer["base_url"] == "https://api.openai.com/v1"
    assert cfg.writer["api_key"] == ""
    assert cfg.language == "en"
    assert cfg.github_token == ""
    assert cfg._snapshot == cfg.data


def test_config_success_applies_everything(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A fully valid payload is applied atomically and persisted."""
    cfg = Config(tmp_path / "cfg.json")
    monkeypatch.setattr("src.config.get_config", lambda: cfg)
    resp = client.post(
        "/api/config",
        json={
            "writer": WRITER,
            "checker": CHECKER,
            "editor": {"base_url": "http://e", "api_key": "ek", "model": "em"},
            "github_token": "tok",
            "update_channel": "prerelease",
            "language": "zh",
        },
        headers=_csrf(),
    )
    assert resp.status_code == 200
    assert cfg.writer == WRITER
    assert cfg.checker == CHECKER
    assert cfg.editor["base_url"] == "http://e"
    assert cfg.github_token == "tok"
    assert cfg.update_channel == "prerelease"
    assert cfg.language == "zh"
    assert (tmp_path / "cfg.json").exists()


# --------------------------------------------------------------------------- #
# Validation runtime exceptions
# --------------------------------------------------------------------------- #
def test_validate_poem_runtime_error_returns_json(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A template validator exception is reported as a JSON error, not HTML."""
    from src.prosody.meter_validator import MeterValidator

    def _boom(self: Any, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("bad template")

    monkeypatch.setattr(MeterValidator, "validate", _boom)
    resp = client.post(
        "/api/validate-poem",
        json={"template_key": "zh_wujue", "lines": ["春"]},
        headers=_csrf(),
    )
    assert resp.status_code == 500
    assert resp.is_json
    data = resp.get_json()
    assert data["status"] == "error"
    assert "bad template" in data["message"]


def test_validate_manual_edit_runtime_error_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Manual-edit validation catches template validator exceptions."""
    from src.prosody.meter_validator import MeterValidator
    from src.templates import get as get_template

    state = PipelineState(
        template_key="zh_wujue", template=get_template("zh_wujue").to_dict()
    )

    def _boom(self: Any, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("bad template")

    monkeypatch.setattr(MeterValidator, "validate", _boom)
    passed, errors = app_module._validate_manual_edit(state, ["春"], "t")
    assert passed is False
    assert errors and "bad template" in errors[0]


def test_manual_edit_runtime_error_emits_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A manual-edit validator exception emits manual_edit_error instead of raising."""
    from types import SimpleNamespace
    from unittest.mock import patch

    from src.prosody.meter_validator import MeterValidator
    from src.templates import get as get_template

    state = PipelineState(
        template_key="zh_wujue", template=get_template("zh_wujue").to_dict()
    )
    app_module._active_states["runtime-edit"] = {
        "pipeline_state": state,
        "paused": True,
    }

    def _boom(self: Any, *_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("bad template")

    monkeypatch.setattr(MeterValidator, "validate", _boom)
    try:
        with patch.object(app_module, "request", SimpleNamespace(sid="runtime-edit")):
            app_module._active_jobs.pop("runtime-edit", None)
            with patch.object(app_module, "emit") as emitted:
                app_module.handle_manual_edit({"lines": ["春"]})
                assert emitted.called
                name = emitted.call_args.args[0]
                assert name == "manual_edit_error"
    finally:
        app_module._active_states.pop("runtime-edit", None)


# --------------------------------------------------------------------------- #
# Update check: refresh flag and unexpected errors
# --------------------------------------------------------------------------- #
def test_update_refresh_passes_force(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """?refresh=1 bypasses the update cache by passing force=True."""
    import sys

    monkeypatch.delenv("STANZAWEAVER_UPDATE_DISABLED", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_module, "get_version", lambda: "1.0.0")
    calls: list[dict[str, Any]] = []

    def _fake(_version: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"status": "ok", "available": False}

    monkeypatch.setattr(app_module, "check_for_update", _fake)
    resp = client.get("/api/update/check?refresh=1")
    assert resp.status_code == 200
    assert calls[-1]["force"] is True
    resp = client.get("/api/update/check")
    assert resp.status_code == 200
    assert calls[-1]["force"] is False


def test_update_unexpected_error_returns_json(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unexpected update-check exception becomes a JSON 500 error."""
    import sys

    monkeypatch.delenv("STANZAWEAVER_UPDATE_DISABLED", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(app_module, "get_version", lambda: "1.0.0")

    def _boom(_version: str, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(app_module, "check_for_update", _boom)
    resp = client.get("/api/update/check")
    assert resp.status_code == 500
    assert resp.is_json
    assert resp.get_json()["status"] == "error"


# --------------------------------------------------------------------------- #
# Import status and paused payload
# --------------------------------------------------------------------------- #
def test_import_status_defaults_to_not_importing(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a running auto-import thread, importing is false by default."""
    monkeypatch.setattr(app_module, "_vocab_importing", False)
    resp = client.get("/api/import-status")
    assert resp.status_code == 200
    assert resp.get_json()["importing"] is False


def test_import_status_exposes_importer_details(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Importer per-language details are merged with the app's importing flag."""
    from src.knowledge import importer

    monkeypatch.setattr(
        importer,
        "get_import_status",
        lambda: {
            "importing": True,
            "languages": {"zh": {"status": "ok", "error": ""}},
            "failures": [],
        },
    )
    monkeypatch.setattr(app_module, "_vocab_importing", False)
    data = client.get("/api/import-status").get_json()
    assert data["importing"] is False
    assert data["languages"]["zh"]["status"] == "ok"
    assert data["failures"] == []


def test_state_payload_includes_centered_and_language() -> None:
    """Paused/manual-edit payloads carry template centering and language."""
    state = PipelineState(
        template_key="zh_custom",
        template={"language": "zh", "centered": False},
        draft=["句"],
        title="题",
    )
    payload = app_module._state_payload(state, "paused")
    assert payload["centered"] is False
    assert payload["language"] == "zh"
    assert payload["formatted_poem"].startswith("题")
    default_payload = app_module._state_payload(PipelineState(), "paused")
    assert default_payload["centered"] is True
    assert default_payload["language"] == ""


def test_config_context_capacity_roundtrip_and_validation(
    client: FlaskClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """GET/POST /api/config expose and validate context_capacity."""
    cfg = Config(tmp_path / "cfg.json")
    monkeypatch.setattr("src.config.get_config", lambda: cfg)
    initial = client.get("/api/config", headers=_csrf())
    assert initial.status_code == 200
    assert initial.get_json()["context_capacity"] == 200

    saved = client.post("/api/config", json={"context_capacity": 750}, headers=_csrf())
    assert saved.status_code == 200
    assert cfg.context_capacity == 750
    assert (
        client.get("/api/config", headers=_csrf()).get_json()["context_capacity"] == 750
    )

    for bad in (True, "750", 750.0, 19, 5001):
        resp = client.post(
            "/api/config", json={"context_capacity": bad}, headers=_csrf()
        )
        assert resp.status_code == 400
        assert "Context capacity" in resp.get_json()["message"]
    assert cfg.context_capacity == 750
