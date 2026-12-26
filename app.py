# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""StanzaWeaver application entry point (Flask + SocketIO + pywebview).

- HTTP API: template list, LLM config, history, custom templates, import
  status;
- SocketIO: generate / feedback events drive the four-step pipeline and
  push progress/done/error;
- Security: local access only (Host check) + CSRF token protection for
  write endpoints;
- Vocabulary import on first run (background thread).
"""

import importlib.util
import inspect
import json
import os
import secrets
import shutil
import sys
import threading
import time
import webbrowser
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from flask import Flask, has_request_context, jsonify, render_template, request
from flask_socketio import SocketIO, emit

from src import self_updater
from src.logging_setup import get_logger, setup_logging
from src.templates import (
    custom_template_schemes,
    has_template,
    list_dicts,
    set_order,
    template_helpers,
    unregister,
)
from src.templates.en import register_english_templates
from src.templates.fr import register_french_templates
from src.templates.it import register_italian_templates
from src.templates.la import register_latin_templates
from src.templates.zh import register_chinese_templates
from src.update import UpdateError, check_for_update, clear_update_cache
from src.version import get_version

logger = get_logger(__name__)

setup_logging()

register_chinese_templates()
register_english_templates()
register_italian_templates()
register_french_templates()
register_latin_templates()

#: Default display order of built-in templates (registration order; used by
#: the "reset template order" action).
_DEFAULT_BUILTIN_ORDER: list[str] = [item["key"] for item in list_dicts()]

_vocab_importing = False

#: Lock protecting template registry reads/mutations made by this module.
_templates_lock = threading.RLock()

#: Lock protecting per-session job/state dictionaries.
_session_lock = threading.RLock()

#: Lock serializing activity checks with their state reservations so that
#: generation, lexicon updates, and self-update installs cannot both start.
_activity_lock = threading.RLock()

#: Exact local hostnames accepted in the Host header and Socket.IO Origin.
_ALLOWED_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _list_templates() -> list[dict[str, Any]]:
    """Return the template list while holding the app-side registry lock."""
    with _templates_lock:
        return list_dicts()


def _set_template_order(keys: list[str]) -> list[str]:
    """Reorder the template registry while holding the app-side registry lock."""
    with _templates_lock:
        return set_order(keys)


def _host_is_local(host: str) -> bool:
    """Return whether a raw Host header names an exact local host.

    Args:
        host: Raw Host header value (may include a port and bracketed IPv6).

    Returns:
        True only for exact loopback hostnames, never for prefix lookalikes.
    """
    try:
        parsed = urlsplit(f"//{host}")
        _ = parsed.port
    except ValueError:
        return False
    return (
        parsed.netloc == host
        and parsed.username is None
        and parsed.password is None
        and parsed.hostname in _ALLOWED_LOCAL_HOSTS
    )


def _socket_origin_allowed(origin: Any, _environ: Any = None) -> bool:
    """Return whether a Socket.IO Origin may connect.

    Missing Origin is allowed for non-browser clients (the CSRF token is
    still required at connect time). Browser origins must use http(s) on an
    exact local hostname.

    Args:
        origin: Raw Origin header (or None).
        _environ: Unused WSGI environment supplied by engine.io.

    Returns:
        True when the origin is allowed.
    """
    if not origin:
        return True
    try:
        parsed = urlsplit(str(origin))
    except ValueError:
        return False
    return (
        parsed.scheme in ("http", "https")
        and parsed.username is None
        and parsed.password is None
        and parsed.hostname in _ALLOWED_LOCAL_HOSTS
    )


def _auto_import() -> None:
    """Background thread: import the vocabulary automatically on first run."""
    global _vocab_importing
    from src.knowledge.vocabulary import init_db

    _vocab_importing = True
    try:
        init_db()
        logger.info("[StanzaWeaver] Checking vocabulary...")
        from src.knowledge.importer import import_all

        import_all()
    except Exception as e:  # noqa: BLE001 - vocabulary import failure: log only
        logger.error("[StanzaWeaver] Vocabulary import failed: %s", e)
    finally:
        _vocab_importing = False
        _llm_ping_event.set()


def _vocabulary_busy() -> bool:
    """Return whether silent initial import or lexicon updating is active."""
    if _vocab_importing:
        return True
    try:
        from src.knowledge import lexicon_updates

        return bool(lexicon_updates.lexicon_update_status().get("updating"))
    except Exception:  # noqa: BLE001 - optional status lookup
        return False


def _ping_one_endpoint(endpoint_name: str) -> None:
    """Probe the connectivity of a single LLM endpoint.

    Args:
        endpoint_name: Endpoint name ("writer" / "checker" / "editor").

    """
    from src.agents.base import LLMClient
    from src.config import get_config

    cfg = get_config()
    ep = getattr(cfg, endpoint_name)
    if not ep.get("api_key"):
        _llm_status[endpoint_name] = "unknown"
        return
    try:
        client = LLMClient(
            base_url=str(ep["base_url"]),
            api_key=str(ep["api_key"]),
            model=str(ep["model"]),
        )
        client.chat([{"role": "user", "content": "hi"}])
        _llm_status[endpoint_name] = "ok"
    except Exception:  # noqa: BLE001 - ping fallback
        _llm_status[endpoint_name] = "error"


def _auto_ping() -> None:
    """Probe LLM endpoints at startup, then only after config changes.

    No periodic polling: this avoids mistaking actions such as the user's
    "cancel settings" for a connectivity re-check; connectivity is refreshed
    only when config is saved (or vocabulary import finishes, or the check
    button is clicked).
    """
    time.sleep(5)
    while True:
        socketio.emit(
            "llm_status",
            {"writer": "checking", "checker": "checking", "editor": "checking"},
        )
        _ping_one_endpoint("writer")
        _ping_one_endpoint("checker")
        _ping_one_endpoint("editor")
        socketio.emit("llm_status", dict(_llm_status))
        _llm_ping_event.wait()
        _llm_ping_event.clear()


def _start_background_threads() -> None:
    """Start the background import/connectivity-probe threads on demand.

    Only called when ``start_server`` starts the HTTP service; it is skipped
    in the test environment (conftest injects STANZA_WEAVER_TEST=1) to keep
    async threads from reading a test-redirected database path and polluting
    the temporary vocabulary, and to avoid network requests on a bare
    ``import app``.
    """
    global _vocab_importing
    if os.environ.get("STANZA_WEAVER_TEST") != "1":
        _vocab_importing = True
        threading.Thread(target=_auto_import, daemon=True).start()
        threading.Thread(target=_auto_ping, daemon=True).start()


app = Flask(__name__, template_folder="templates", static_folder="static")
socketio = SocketIO(
    app,
    cors_allowed_origins=_socket_origin_allowed,  # type: ignore[arg-type]
    async_mode="threading",
)

_active_states: dict[str, dict[str, Any]] = {}
_active_sequences: dict[str, dict[str, Any]] = {}
_pause_events: dict[str, Any] = {}
_sequence_cancel_events: dict[str, threading.Event] = {}
_active_jobs: dict[str, object] = {}
_history_db_lock = threading.RLock()
_CSRF_TOKEN = secrets.token_hex(16)
_llm_status: dict[str, str] = {
    "writer": "unknown",
    "checker": "unknown",
    "editor": "unknown",
}
MAX_CUSTOM_TEMPLATE_SYLLABLES = 100
MAX_CUSTOM_TEMPLATE_ALTERNATIVES = 8
_llm_ping_event = threading.Event()

#: Self-update installation state exposed to the frontend status poll.
_update_install_state: dict[str, Any] = {
    "status": "idle",
    "progress": 0,
    "message": "",
    "version": "",
}
_update_install_lock = threading.RLock()
_pending_update_prepared: dict[str, Any] | None = None

#: Delay between launching the detached helper and exiting the app.
UPDATE_RESTART_DELAY = 0.8


#: Environment variable: overrides the custom template directory (Docker or
#: portable deployments can point it at a persistent directory).
_CUSTOM_TEMPLATES_DIR_ENV = "STANZAWEAVER_TEMPLATES_DIR"


def _custom_templates_dir() -> Path:
    """Return the directory that holds custom template files.

    Source runs use the in-repo ``src/templates`` (convenient for
    development); PyInstaller builds live in an install directory that is
    usually read-only and gets replaced wholesale on upgrade, so the user
    data directory ``~/.stanza_weaver/templates`` is used instead. Can be
    overridden with ``STANZAWEAVER_TEMPLATES_DIR``.

    Returns:
        Custom template directory path (not guaranteed to exist).

    """
    override = os.environ.get(_CUSTOM_TEMPLATES_DIR_ENV, "").strip()
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        return Path.home() / ".stanza_weaver" / "templates"
    return Path(__file__).parent / "src" / "templates"


def _legacy_custom_templates_dir() -> Path | None:
    """Return the old custom template directory of compiled builds.

    It lives inside the install directory and is kept for compatibility /
    migration.

    Returns:
        Legacy directory path; None in source mode or when identical to the
        new directory.

    """
    if not getattr(sys, "frozen", False):
        return None
    legacy = Path(__file__).parent / "src" / "templates"
    try:
        if legacy.resolve() == _custom_templates_dir().resolve():
            return None
    except OSError:
        pass
    return legacy


def _migrate_legacy_custom_templates(primary: Path, legacy: Path | None) -> None:
    """Copy custom templates from the old install directory (skip existing).

    Args:
        primary: New custom template directory.
        legacy: Legacy template directory (may be None).

    """
    if legacy is None or not legacy.exists():
        return
    try:
        primary.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.warning(
            "[StanzaWeaver] Failed to create custom template directory %s: %s",
            primary,
            e,
        )
        return
    for f in sorted(legacy.glob("custom_*.py")):
        dest = primary / f.name
        if dest.exists():
            continue
        try:
            shutil.copy2(f, dest)
            logger.info(
                "[StanzaWeaver] Migrated custom template %s -> %s", f.name, primary
            )
        except OSError as e:
            logger.warning(
                "[StanzaWeaver] Failed to migrate custom template %s: %s", f.name, e
            )


def _load_custom_template_module(file_path: Path) -> Any:
    """Load a custom template module from a file.

    Supports the user data directory of compiled builds. Generated
    templates reuse the base classes and language modules of the
    ``src.templates`` package via relative imports, so the module name is
    fixed to ``src.templates.<file name>`` regardless of the directory.

    Args:
        file_path: Template source file path.

    Returns:
        The executed module object.

    Raises:
        ImportError: When no valid module spec can be built for the file.

    """
    module_name = f"src.templates.{file_path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load template module: {file_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


def _register_custom_templates() -> None:
    """Register custom templates (restored automatically on restart).

    Source mode reads ``src/templates``; compiled builds read the user data
    directory and also migrate templates from the old install directory
    (``_internal/src/templates``). The old directory loads first and the new
    one second, so a user-directory template wins on name collisions.
    """
    primary = _custom_templates_dir()
    legacy = _legacy_custom_templates_dir()
    _migrate_legacy_custom_templates(primary, legacy)
    directories: list[Path] = []
    if legacy is not None and legacy.exists():
        directories.append(legacy)
    if primary.exists():
        directories.append(primary)
    with _templates_lock:
        for tpl_dir in directories:
            for f in sorted(tpl_dir.glob("custom_*.py")):
                try:
                    module = _load_custom_template_module(f)
                    for attr in dir(module):
                        if attr.startswith("register_custom_"):
                            getattr(module, attr)()
                except Exception as e:  # noqa: BLE001 - user code; log failures
                    logger.error(
                        "[StanzaWeaver] Failed to register custom template %s: %s",
                        f.name,
                        e,
                    )


def _template_order_path() -> Path:
    """Path of the file that persists the user-defined template order.

    Returns:
        ``~/.stanza_weaver/template_order.json``.

    """
    return Path.home() / ".stanza_weaver" / "template_order.json"


def _load_template_order() -> list[str]:
    """Read the saved template order.

    Returns:
        List of keys; empty when the file is missing, corrupt, or invalid.

    """
    path = _template_order_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return []
    if not isinstance(data, list):
        return []
    return [str(key) for key in data]


def _save_template_order(keys: list[str]) -> None:
    """Write the template order to the user data directory.

    Args:
        keys: Template keys in display order.

    Raises:
        OSError: Raised on write failure; the caller decides whether to
            report it.

    """
    path = _template_order_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(list(keys), ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _default_template_order() -> list[str]:
    """Compute the template order after "reset to default".

    Built-in templates come first in their default registration order;
    custom templates keep their current relative order and are appended
    after the built-ins; the remaining templates keep their current order
    and are appended last.

    Returns:
        Full key order following the default rules.
    """
    current = [item["key"] for item in _list_templates()]
    current_set = set(current)
    builtins = [key for key in _DEFAULT_BUILTIN_ORDER if key in current_set]
    builtin_set = set(builtins)
    customs = [
        key for key in current if key.startswith("custom_") and key not in builtin_set
    ]
    extras = [
        key
        for key in current
        if key not in builtin_set and not key.startswith("custom_")
    ]
    return builtins + customs + extras


def _merge_template_order(saved: list[str], current: list[str]) -> list[str]:
    """Merge a saved display order with templates added after it was saved.

    New templates are inserted at their default position: after the nearest
    preceding default template that already exists in the saved order, or
    before the nearest following one when there is no preceding anchor. This
    keeps newly added templates grouped with their language peers instead of
    appending them to the very end.

    Args:
        saved: Previously saved template key order.
        current: Current registration order (default order) of all templates.

    Returns:
        Merged key order containing every current template exactly once.

    """
    current_set = set(current)
    merged: list[str] = []
    seen: set[str] = set()
    for key in saved:
        if key in current_set and key not in seen:
            merged.append(key)
            seen.add(key)
    for index, key in enumerate(current):
        if key in seen:
            continue
        insert_at = len(merged)
        # Every earlier current key is already in merged, so this loop's
        # no-anchor exit is unreachable.
        for previous in reversed(current[:index]):  # pragma: no branch
            if previous in merged:  # pragma: no branch
                insert_at = merged.index(previous) + 1
                break
        else:
            for following in current[index + 1 :]:
                if following in merged:
                    insert_at = merged.index(following)
                    break
        merged.insert(insert_at, key)
        seen.add(key)
    return merged


def _apply_saved_template_order() -> None:
    """Apply the saved template order at startup (skipped in tests)."""
    if os.environ.get("STANZA_WEAVER_TEST") == "1":
        return
    saved = _load_template_order()
    if not saved:
        return
    with _templates_lock:
        current = [item["key"] for item in _list_templates()]
        _set_template_order(_merge_template_order(saved, current))


_register_custom_templates()
_apply_saved_template_order()


@app.before_request
def _guard_local_access() -> Any:
    """Allow local access only (Host check).

    Returns:
        None to pass; a jsonify Response to reject with 403.

    """
    host = request.headers.get("Host", "")
    if not _host_is_local(host):
        return jsonify({"status": "error", "message": "Non-local access denied"}), 403
    return None


def _require_csrf() -> bool:
    """Validate the CSRF token.

    Returns:
        True when the token matches.

    """
    return request.headers.get("X-CSRF-Token", "") == _CSRF_TOKEN


@app.route("/api/import-status")
def api_import_status() -> Any:
    """Query the vocabulary import status.

    Returns:
        JSON Response with an importing boolean field.

    """
    payload: dict[str, Any] = {}
    try:
        from src.knowledge import importer

        status_reader = getattr(importer, "get_import_status", None)
        if callable(status_reader):
            status = status_reader()
            if isinstance(status, dict):
                payload.update(status)
    except Exception as e:  # noqa: BLE001 - status endpoint should stay available
        logger.warning("[StanzaWeaver] Unable to read import status: %s", e)
    payload["importing"] = bool(_vocab_importing)
    return jsonify(payload)


@app.route("/api/lexicon/update/status")
def api_lexicon_update_status() -> Any:
    """Return bundled-lexicon update availability, optionally checking remotely."""
    from src.knowledge import lexicon_updates

    try:
        if request.args.get("refresh") == "1":
            payload = lexicon_updates.start_lexicon_check(force=True)
        else:
            payload = lexicon_updates.start_lexicon_check(force=False)
    except Exception as e:  # noqa: BLE001 - optional feature must not break UI
        logger.warning("Unable to check lexicon updates: %s", e)
        payload = {
            "updating": False,
            "checking": False,
            "checked": False,
            "update_available": False,
            "languages": [],
            "last_error": str(e),
        }
    return jsonify(payload)


@app.route("/api/lexicon/update", methods=["POST"])
def api_lexicon_update() -> Any:
    """Start updating available lexicon snapshots from their upstream sources."""
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    with _activity_lock:
        if _vocab_importing:
            return jsonify(
                {"status": "error", "message": "Vocabulary import is still in progress"}
            ), 409
        if _self_update_busy():
            return jsonify(
                {
                    "status": "error",
                    "message": "Cannot update vocabulary while a software update is in progress",
                }
            ), 409
        with _session_lock:
            if _active_jobs:
                return jsonify(
                    {
                        "status": "error",
                        "message": "Cannot update vocabulary while generation is in progress",
                    }
                ), 409
        from src.knowledge import lexicon_updates

        before = lexicon_updates.lexicon_update_status()
        if before["updating"]:
            return jsonify(
                {
                    "status": "error",
                    "message": "Lexicon update is already in progress",
                    "state": before,
                }
            ), 409
        if before["checking"]:
            return jsonify(
                {
                    "status": "error",
                    "message": "Lexicon update check is still in progress",
                    "state": before,
                }
            ), 409
        if not before["update_available"]:
            return jsonify(
                {
                    "status": "error",
                    "message": "No lexicon updates are available",
                    "state": before,
                }
            ), 409
        payload = lexicon_updates.start_lexicon_update()
    if not payload["updating"] and payload.get("last_error"):
        return jsonify(
            {
                "status": "error",
                "message": str(payload["last_error"]),
                "state": payload,
            }
        ), 500
    return jsonify(payload), 202


def _update_supported() -> bool:
    """Return whether in-app update checks are available.

    Returns:
        True only for packaged desktop builds without the disable flag.

    """
    return bool(getattr(sys, "frozen", False)) and not os.environ.get(
        "STANZAWEAVER_UPDATE_DISABLED"
    )


@app.route("/api/version")
def api_version() -> Any:
    """Return the running application version and update capability.

    Returns:
        JSON Response with version, frozen and update_supported fields.

    """
    return jsonify(
        {
            "status": "ok",
            "version": get_version(),
            "frozen": bool(getattr(sys, "frozen", False)),
            "update_supported": _update_supported(),
        }
    )


@app.route("/api/update/check")
def api_update_check() -> Any:
    """Check GitHub Releases for a newer downloadable version.

    Returns:
        JSON Response with update availability and installer link.

    """
    if not _update_supported():
        return jsonify(
            {
                "status": "disabled",
                "current_version": get_version(),
                "available": False,
                "message": "Update checks are only available in packaged builds",
            }
        )
    try:
        from src.config import get_config

        refresh = str(request.args.get("refresh", "")).strip().lower()
        force = refresh in ("1", "true", "yes")
        return jsonify(
            check_for_update(
                get_version(),
                token=get_config().github_token,
                channel=get_config().update_channel,
                force=force,
            )
        )
    except UpdateError as e:
        logger.warning("[StanzaWeaver] Update check failed: %s", e)
        return jsonify({"status": "error", "message": str(e)}), 502
    except Exception as e:  # noqa: BLE001 - unexpected update error
        logger.warning("[StanzaWeaver] Update check crashed: %s", e)
        return jsonify({"status": "error", "message": str(e)}), 500


def _update_install_snapshot() -> dict[str, Any]:
    """Return a thread-safe copy of the self-update installation state."""
    with _update_install_lock:
        return dict(_update_install_state)


def _self_update_busy() -> bool:
    """Return whether a software update is downloading, staged, or installing."""
    with _update_install_lock:
        return _update_install_state["status"] in (
            "downloading",
            "installing",
            "restarting",
            "needs_confirmation",
        )


def _set_update_install_state(status: str, **fields: Any) -> dict[str, Any]:
    """Update the self-update state atomically."""
    with _update_install_lock:
        _update_install_state["status"] = status
        _update_install_state.update(fields)
        return dict(_update_install_state)


@app.route("/api/update/install/status")
def api_update_install_status() -> Any:
    """Return progress/status of the current self-update installation."""
    return jsonify(_update_install_snapshot())


@app.route("/api/update/result")
def api_update_result() -> Any:
    """Return and consume the result written by the detached update helper."""
    try:
        result = self_updater.read_update_result()
    except Exception as e:  # noqa: BLE001 - result endpoint must stay available
        logger.warning("Unable to read update result: %s", e)
        result = None
    return jsonify(result or {"status": "none"})


def _finish_update_install(prepared: dict[str, Any]) -> None:
    """Launch the installer for a prepared update, then exit the app."""
    global _pending_update_prepared

    with _update_install_lock:
        _pending_update_prepared = None
        _update_install_state.update(
            {"status": "installing", "progress": 100, "message": ""}
        )
    try:
        self_updater.install_prepared(
            prepared, executable=Path(sys.executable), pid=os.getpid()
        )
        _set_update_install_state("restarting", progress=100)
        time.sleep(UPDATE_RESTART_DELAY)
        _exit_desktop()
    except Exception as e:  # noqa: BLE001 - report any update failure to UI
        _discard_prepared_update(prepared)
        logger.error("Self-update failed: %s", e)
        _set_update_install_state("error", message=str(e))


def _discard_prepared_update(prepared: dict[str, Any] | None) -> None:
    """Best-effort removal of a staged update directory."""
    if not prepared:
        return
    work_dir = prepared.get("work_dir")
    if work_dir is None:
        return
    with suppress(Exception):
        shutil.rmtree(Path(work_dir), ignore_errors=True)


def _run_update_install(info: dict[str, Any]) -> None:
    """Worker thread: download, verify, launch installer and exit the app."""
    global _pending_update_prepared

    def on_progress(done: int, total: int, _label: str) -> None:
        """Update download progress as a percentage."""
        percent = min(99, int(done * 100 / total)) if total > 0 else 0
        with _update_install_lock:
            _update_install_state["progress"] = max(0, percent)

    prepared: dict[str, Any] | None = None
    try:
        prepared = self_updater.prepare_update(info, progress=on_progress)
        verification = self_updater.verify_prepared(prepared)
    except Exception as e:  # noqa: BLE001 - report any update failure to UI
        _discard_prepared_update(prepared)
        logger.error("Self-update failed: %s", e)
        _set_update_install_state("error", message=str(e))
        return
    if not verification["verified"]:
        reason = (
            str(verification["reason"]) or "Update authenticity could not be verified"
        )
        with _update_install_lock:
            _pending_update_prepared = prepared
            _update_install_state.update(
                {
                    "status": "needs_confirmation",
                    "progress": 100,
                    "message": reason,
                }
            )
        return
    _finish_update_install(prepared)


@app.route("/api/update/install", methods=["POST"])
def api_update_install() -> Any:
    """Start downloading and installing an available self-update.

    Returns:
        JSON Response (202 when the background updater starts).
    """
    global _pending_update_prepared

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    if not _update_supported():
        return jsonify(
            {
                "status": "error",
                "message": "Update installation is only available in packaged builds",
            }
        ), 400
    with _activity_lock:
        if _vocabulary_busy():
            return jsonify(
                {
                    "status": "error",
                    "message": "Vocabulary is being updated; please wait before installing the app update",
                }
            ), 409
        with _update_install_lock:
            if _update_install_state["status"] == "needs_confirmation":
                return jsonify(
                    {
                        "status": "needs_confirmation",
                        "progress": 100,
                        "message": _update_install_state["message"],
                        "version": _update_install_state["version"],
                    }
                ), 409
            if _update_install_state["status"] in (
                "downloading",
                "installing",
                "restarting",
            ):
                return jsonify(
                    {"status": "error", "message": "An update is already in progress"}
                ), 409
            _pending_update_prepared = None
            _update_install_state.update(
                {
                    "status": "downloading",
                    "progress": 0,
                    "message": "",
                    "version": "",
                }
            )
    try:
        from src.config import get_config

        config = get_config()
        info = check_for_update(
            get_version(),
            token=config.github_token,
            channel=config.update_channel,
        )
    except UpdateError as e:
        _set_update_install_state("error", message=str(e))
        return jsonify({"status": "error", "message": str(e)}), 502
    except Exception as e:  # noqa: BLE001 - unexpected update check error
        _set_update_install_state("error", message=str(e))
        return jsonify({"status": "error", "message": str(e)}), 500
    if not isinstance(info, dict) or not info.get("available"):
        message = "No update is available"
        _set_update_install_state("error", message=message)
        return jsonify({"status": "error", "message": message}), 400
    if not info.get("can_update"):
        message = "This release does not provide self-update assets"
        _set_update_install_state("error", message=message)
        return jsonify({"status": "error", "message": message}), 400
    version = str(info.get("latest_version", ""))
    with _update_install_lock:
        _update_install_state["version"] = version
    worker = threading.Thread(
        target=_run_update_install, args=(dict(info),), daemon=True
    )
    try:
        worker.start()
    except Exception as e:  # noqa: BLE001 - worker creation failure is recoverable
        message = f"Unable to start update worker: {e}"
        _set_update_install_state("error", message=message)
        logger.error("Self-update worker failed to start: %s", e)
        return jsonify({"status": "error", "message": message}), 500
    return jsonify(_update_install_snapshot()), 202


@app.route("/api/update/install/confirm", methods=["POST"])
def api_update_install_confirm() -> Any:
    """Install a downloaded update whose authenticity was not verified.

    Returns:
        JSON Response (202 when the install helper starts).
    """
    global _pending_update_prepared

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    with _activity_lock:
        if _vocabulary_busy():
            return jsonify(
                {
                    "status": "error",
                    "message": "Vocabulary is being updated; please wait before installing the app update",
                }
            ), 409
        with _update_install_lock:
            prepared = _pending_update_prepared
            if (
                _update_install_state["status"] != "needs_confirmation"
                or prepared is None
            ):
                return jsonify(
                    {
                        "status": "error",
                        "message": "No update is awaiting confirmation",
                    }
                ), 409
            waiting_message = str(_update_install_state["message"])
            _pending_update_prepared = None
            _update_install_state.update(
                {"status": "installing", "progress": 100, "message": ""}
            )
    worker = threading.Thread(
        target=_finish_update_install, args=(prepared,), daemon=True
    )
    try:
        worker.start()
    except Exception as e:  # noqa: BLE001 - keep staged update confirmable
        with _update_install_lock:
            _pending_update_prepared = prepared
            _update_install_state.update(
                {
                    "status": "needs_confirmation",
                    "progress": 100,
                    "message": waiting_message,
                }
            )
        message = f"Unable to start update worker: {e}"
        logger.error("Self-update helper failed to start: %s", e)
        return jsonify({"status": "error", "message": message}), 500
    return jsonify(_update_install_snapshot()), 202


@app.route("/api/update/install/cancel", methods=["POST"])
def api_update_install_cancel() -> Any:
    """Discard a staged update that is awaiting authenticity confirmation."""
    global _pending_update_prepared

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    with _update_install_lock:
        prepared = _pending_update_prepared
        if _update_install_state["status"] != "needs_confirmation" or prepared is None:
            return jsonify(
                {
                    "status": "error",
                    "message": "No update is awaiting confirmation",
                }
            ), 409
        _pending_update_prepared = None
        _update_install_state.update(
            {
                "status": "idle",
                "progress": 0,
                "message": "",
                "version": "",
            }
        )
    _discard_prepared_update(prepared)
    return jsonify(_update_install_snapshot())


@app.route("/api/llm-status")
def api_llm_status() -> Any:
    """Query LLM endpoint connectivity status.

    Returns:
        JSON Response with the writer and checker statuses
        ("unknown" / "checking" / "ok" / "error").

    """
    return jsonify(dict(_llm_status))


@app.route("/api/llm-ping", methods=["POST"])
def api_llm_ping() -> Any:
    """Manually trigger an LLM endpoint connectivity probe.

    Returns:
        JSON Response with the latest writer and checker statuses.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    _llm_status["writer"] = "checking"
    _llm_status["checker"] = "checking"
    _llm_status["editor"] = "checking"
    _ping_one_endpoint("writer")
    _ping_one_endpoint("checker")
    _ping_one_endpoint("editor")
    socketio.emit("llm_status", dict(_llm_status))
    return jsonify(dict(_llm_status))


_I18N_DIR = Path(__file__).parent / "i18n"


@app.route("/api/i18n/<lang>")
def api_i18n(lang: str) -> Any:
    """Return the translation JSON for the given language.

    Args:
        lang: Language code ("zh" or "en").

    Returns:
        JSON Response, translation dictionary.

    """
    if lang not in ("zh", "en"):
        lang = "zh"
    yaml_path = _I18N_DIR / f"{lang}.yaml"
    if not yaml_path.exists():
        yaml_path = _I18N_DIR / "zh.yaml"
    with open(yaml_path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return jsonify(data)


@app.route("/")
def index() -> str:
    """Main page (injects the CSRF token).

    Returns:
        Rendered HTML string.

    """
    return render_template("index.html", csrf_token=_CSRF_TOKEN)


@app.route("/api/templates")
def api_templates() -> Any:
    """Template list endpoint.

    Returns:
        JSON Response, list of template dictionaries.

    """
    return jsonify(_list_templates())


@app.route("/api/templates/meta")
def api_templates_meta() -> Any:
    """Per-language constraint metadata for the custom template editor.

    Returns:
        JSON Response: {language: {"attribute", "values", "helpers"}}.

    """
    meta: dict[str, dict[str, Any]] = {}
    for lang, (attribute, values) in custom_template_schemes().items():
        meta[lang] = {
            "attribute": attribute,
            "values": list(values),
            "helpers": list(template_helpers(lang)),
        }
    return jsonify(meta)


@app.route("/api/templates/order", methods=["POST"])
def api_reorder_templates() -> Any:
    """Persist the user-defined template display order.

    Returns:
        JSON Response: the reordered key list on success.

    Raises:
        400: Invalid request format.
        403: CSRF token validation failed.
        500: Failed to write the order file.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    raw_order = data.get("order")
    if not isinstance(raw_order, list) or not all(
        isinstance(key, str) for key in raw_order
    ):
        return jsonify(
            {"status": "error", "message": "Order must be a list of template keys"}
        ), 400
    with _templates_lock:
        previous = [item["key"] for item in _list_templates()]
        ordered = _set_template_order(raw_order)
        try:
            _save_template_order(ordered)
        except OSError as e:
            _set_template_order(previous)
            return jsonify(
                {"status": "error", "message": f"Failed to save template order: {e}"}
            ), 500
    socketio.emit("templates_updated", {"count": len(_list_templates())})
    logger.info("Template order updated: %d templates", len(ordered))
    return jsonify({"status": "ok", "order": ordered})


@app.route("/api/templates/order/reset", methods=["POST"])
def api_reset_template_order() -> Any:
    """Reset the template order to the default order.

    Built-in templates return to their default order; custom templates keep
    their relative order and follow the built-ins.

    Returns:
        JSON Response: the reset key order on success.

    Raises:
        403: CSRF token validation failed.
        500: Failed to write the order file.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    with _templates_lock:
        previous = [item["key"] for item in _list_templates()]
        ordered = _set_template_order(_default_template_order())
        try:
            _save_template_order(ordered)
        except OSError as e:
            _set_template_order(previous)
            return jsonify(
                {"status": "error", "message": f"Failed to save template order: {e}"}
            ), 500
    socketio.emit("templates_updated", {"count": len(_list_templates())})
    logger.info("Template order reset to default: %d templates", len(ordered))
    return jsonify({"status": "ok", "order": ordered})


@app.route("/api/templates/delete", methods=["POST"])
def api_delete_template() -> Any:
    """Delete a custom template (unregister it and remove the on-disk source).

    Returns:
        JSON Response: the deleted key on success.

    Raises:
        400: Invalid request format or an attempt to delete a built-in.
        403: CSRF token validation failed.
        404: Template not found.
        500: Failed to delete the template file.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    key = str(data.get("key", "")).strip()
    if not key:
        return jsonify(
            {"status": "error", "message": "Select a template to delete"}
        ), 400
    with _templates_lock:
        registered_keys = [item["key"] for item in _list_templates()]
        if key not in registered_keys:
            return jsonify({"status": "error", "message": "Template not found"}), 404
        if not key.startswith("custom_"):
            return jsonify(
                {"status": "error", "message": "Built-in templates cannot be deleted"}
            ), 400
        targets: list[tuple[Path, bytes]] = []
        for directory in (_custom_templates_dir(), _legacy_custom_templates_dir()):
            if directory is None:
                continue
            path = directory / f"{key}.py"
            if not path.exists():
                continue
            try:
                targets.append((path, path.read_bytes()))
            except OSError as e:
                return jsonify(
                    {
                        "status": "error",
                        "message": f"Failed to delete template file: {e}",
                    }
                ), 500
        removed: list[tuple[Path, bytes]] = []
        try:
            for path, original in targets:
                path.unlink()
                removed.append((path, original))
        except OSError as e:
            for path, original in reversed(removed):
                with suppress(OSError):
                    path.write_bytes(original)
            return jsonify(
                {
                    "status": "error",
                    "message": f"Failed to delete template file: {e}",
                }
            ), 500
        unregister(key)
        sys.modules.pop(f"src.templates.{key}", None)
        try:
            _save_template_order([item["key"] for item in _list_templates()])
        except OSError as e:
            logger.warning(
                "Failed to save template order after deleting a template: %s", e
            )
        count = len(_list_templates())
    socketio.emit("templates_updated", {"count": count})
    logger.info("Custom template deleted: %s", key)
    return jsonify({"status": "ok", "key": key, "count": count})


def _template_source_code(base_key: str, template: Any) -> str:
    """Return the source code of a source template for AI rewriting.

    Custom templates prefer the on-disk source file; when it is missing,
    equivalent source is rebuilt from the template spec. Built-in templates
    return the template class source plus helper functions/constants defined
    in the same module, so the AI can understand rule code such as
    three-ping-tails, isolated-ping, and step patterns.

    Args:
        base_key: Source template key.
        template: Source template object (PoetryTemplate instance).

    Returns:
        Source text; empty string when unavailable.
    """
    if base_key.startswith("custom_"):
        for directory in (_custom_templates_dir(), _legacy_custom_templates_dir()):
            if directory is None:
                continue
            path = directory / f"{base_key}.py"
            if not path.exists():
                continue
            try:
                return path.read_text(encoding="utf-8")
            except OSError:
                continue
        try:
            data = template.to_dict()
            from src.templates.convert import convert_syllable_count

            alternatives = list(
                data.get("syllable_constraint_alternatives")
                or [data.get("syllable_constraints") or []]
            )
            syllables = [
                convert_syllable_count(item)
                for item in data.get("syllables_per_line") or []
            ]
            language = str(data.get("language", ""))
            dimension, _ = custom_template_schemes().get(language, ("", ()))
            safe_name = base_key[len("custom_") :]
            return _build_custom_template_code(
                name=str(data.get("name", "")),
                language=language,
                lines=len(syllables),
                syllables_per_line=syllables,
                dimension=dimension,
                constraints=list(alternatives[0]),
                custom_code=str(data.get("custom_code", "")),
                class_name=f"Custom{safe_name.title().replace('_', '')}Template",
                file_key=base_key,
                alternatives=alternatives,
                rhyme_scheme=str(data.get("rhyme_scheme", "")),
                rhyme_distinct=bool(data.get("rhyme_distinct", False)),
                structural_rules=data.get("structural_rules"),
                rule_note=str(data.get("rule_note", "")),
                centered=bool(data.get("centered", True)),
            )
        except Exception as e:  # noqa: BLE001 - source rebuild: AI reference only
            logger.warning(
                "Failed to rebuild custom template source %s: %s", base_key, e
            )
            return ""

    class_object = type(template)
    parts: list[str] = []
    try:
        parts.append(inspect.getsource(class_object))
    except OSError, TypeError:
        return ""
    module = sys.modules.get(class_object.__module__)
    if module is not None:
        for name, obj in vars(module).items():
            if inspect.isfunction(obj):
                if getattr(obj, "__module__", None) != module.__name__:
                    continue
                try:
                    parts.append(inspect.getsource(obj))
                except OSError, TypeError:
                    continue
            elif (
                name.startswith("_")
                and not name.startswith("__")
                and isinstance(obj, (dict, frozenset, tuple, list, set))
            ):
                parts.append(f"{name} = {obj!r}")
    return "\n\n".join(parts)


@app.route("/api/templates/convert", methods=["POST"])
def api_convert_template() -> Any:
    """Unified cross-language template conversion endpoint.

    Reads the source template's full spec (line count / syllables per line /
    per-position constraints / rhyme scheme / custom code) and converts only
    the per-position constraint attribute values into target-language values
    according to the mapping; everything else is copied verbatim. The
    frontend "apply conversion" action and the template editor AI's
    set_from_template tool share this implementation.

    Returns:
        JSON Response: the converted template spec on success; an error
        message on failure.

    Raises:
        400: Invalid request format, unknown template/language, or an
            invalid mapping.
        403: CSRF token validation failed.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    base_key = str(data.get("base_template_key", "")).strip()
    language = str(data.get("language", ""))
    if not base_key:
        return jsonify({"status": "error", "message": "Select a source template"}), 400
    from src.templates.convert import convert_template

    spec, error = convert_template(base_key, language, data.get("mapping"))
    if error:
        return jsonify({"status": "error", "message": error}), 400

    if bool(data.get("ai_rewrite_code", False)):
        spec["ai_rewrite_requested"] = True
        spec["ai_rewrite_applied"] = False
        ai_error = ""
        try:
            from src.agents.editor_ai import TemplateCodeRewriter
            from src.config import get_config
            from src.templates import get as get_template

            editor_config = get_config().editor
            if not editor_config.get("api_key"):
                ai_error = (
                    "Template AI is not configured; set a template AI API key "
                    "in Settings first"
                )
            else:
                source_template = get_template(base_key)
                source_code = _template_source_code(base_key, source_template)
                if not source_code:
                    ai_error = "Unable to get source template code; AI rewrite skipped"
                else:
                    rewritten = TemplateCodeRewriter(editor_config).rewrite(
                        source_language=str(spec.get("source_language", "")),
                        target_language=language,
                        mapping=dict(spec.get("mapped") or {}),
                        source_code=source_code,
                        target_spec=spec,
                        rule_note=str(spec.get("rule_note", "") or ""),
                    )
                    if rewritten.get("status") == "ok":
                        spec["code"] = str(rewritten.get("code", ""))
                        spec["ai_rewrite_applied"] = True
                        spec["ai_rewrite_notes"] = str(rewritten.get("notes", ""))
                        carried = list(spec.get("carried_rules") or [])
                        if "ai_code" not in carried:
                            carried.append("ai_code")
                        spec["carried_rules"] = carried
                        spec["dropped_rules"] = [
                            rule
                            for rule in spec.get("dropped_rules", [])
                            if not str(rule).startswith("Custom code not carried")
                        ]
                    else:
                        ai_error = str(
                            rewritten.get("message", "Template code rewrite failed")
                        )
        except Exception as e:  # noqa: BLE001 - AI rewrite: deterministic fallback
            ai_error = f"Template code AI rewrite failed: {e}"
        if ai_error:
            spec["ai_rewrite_error"] = ai_error
    return jsonify(spec)


@app.route("/api/config", methods=["GET"])
def api_get_config() -> Any:
    """Read the LLM configuration.

    Returns:
        JSON Response with the writer and checker endpoint configs.

    Raises:
        403: CSRF token validation failed.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    from src.config import get_config

    config = get_config()
    return jsonify(
        {
            "writer": config.writer,
            "checker": config.checker,
            "editor": config.editor,
            "github_token": config.github_token,
            "update_channel": config.update_channel,
            "language": config.language,
            "context_capacity": config.context_capacity,
        }
    )


@app.route("/api/config", methods=["POST"])
def api_save_config() -> Any:
    """Save the LLM configuration.

    Returns:
        JSON Response (success or error).

    Raises:
        400: Invalid request format.
        403: CSRF token validation failed.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    from src.config import (
        MAX_CONTEXT_CAPACITY,
        MIN_CONTEXT_CAPACITY,
        get_config,
    )

    config = get_config()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    updates: dict[str, Any] = {}
    for key in ("writer", "checker", "editor"):
        if key in data:
            value = data[key]
            if not isinstance(value, dict):
                return jsonify(
                    {"status": "error", "message": f"Invalid format for {key} config"}
                ), 400
            updates[key] = value
    if "github_token" in data:
        token = data["github_token"]
        if not isinstance(token, str):
            return jsonify({"status": "error", "message": "Invalid GitHub token"}), 400
        updates["github_token"] = token
    if "update_channel" in data:
        channel = data["update_channel"]
        if channel not in ("stable", "prerelease"):
            return jsonify(
                {"status": "error", "message": "Invalid update channel"}
            ), 400
        updates["update_channel"] = channel
    if "language" in data:
        lang = data["language"]
        if lang in ("zh", "en"):
            updates["language"] = lang
    if "context_capacity" in data:
        capacity = data["context_capacity"]
        if (
            isinstance(capacity, bool)
            or not isinstance(capacity, int)
            or not MIN_CONTEXT_CAPACITY <= capacity <= MAX_CONTEXT_CAPACITY
        ):
            return jsonify(
                {
                    "status": "error",
                    "message": (
                        "Context capacity must be an integer between "
                        f"{MIN_CONTEXT_CAPACITY} and {MAX_CONTEXT_CAPACITY}"
                    ),
                }
            ), 400
        updates["context_capacity"] = capacity
    try:
        with config.transaction():
            for key, value in updates.items():
                setattr(config, key, value)
            config.save()
    except OSError as e:
        return jsonify(
            {"status": "error", "message": f"Failed to save configuration: {e}"}
        ), 500
    clear_update_cache()
    logger.info(
        "LLM configuration saved (writer.base_url=%s, checker.base_url=%s, "
        "editor.base_url=%s)",
        config.writer["base_url"],
        config.checker["base_url"],
        config.editor["base_url"],
    )
    _llm_status["writer"] = "unknown"
    _llm_status["checker"] = "unknown"
    _llm_status["editor"] = "unknown"
    _llm_ping_event.set()
    return jsonify({"status": "ok"})


@socketio.on("connect")
def handle_connect(auth: Any = None) -> bool | None:
    """Accept a Socket.IO connection only with the page's CSRF token.

    Args:
        auth: Socket.IO auth dictionary supplied by the client.

    Returns:
        None when accepted, False to reject the handshake.
    """
    if has_request_context():
        origin = request.headers.get("Origin")
        if origin and not _socket_origin_allowed(origin):
            return False
    if not isinstance(auth, dict):
        return False
    token = auth.get("csrf_token")
    if not isinstance(token, str) or not secrets.compare_digest(token, _CSRF_TOKEN):
        return False
    return None


def _state_payload(state: Any, event: str = "state") -> dict[str, Any]:
    """Build a serializable payload for paused/manual-edit events.

    Args:
        state: PipelineState.
        event: Event name (for future extensions).

    Returns:
        JSON-serializable state payload.

    """
    return {
        "event": event,
        "step": state.current_step,
        "draft": list(state.draft),
        "title": state.title,
        "centered": bool(state.template.get("centered", True)),
        "language": str(state.template.get("language", "")),
        "formatted_poem": state.formatted_poem
        or "\n".join([state.title, *state.draft] if state.title else state.draft),
        "step_details": state.step_details,
        "round_details": state.round_details,
        "checker_pass": state.checker_pass,
        "checker_suggestions": state.checker_suggestions,
        "refine_rounds": state.refine_rounds,
    }


def _emit_done(session_id: str, result: Any) -> None:
    """Push a done event to the session.

    Args:
        session_id: SocketIO session ID.
        result: Pipeline result state.

    """
    socketio.emit(
        "done",
        {
            "draft": result.draft,
            "final_poem": result.final_poem,
            "title": result.title,
            "formatted_poem": result.formatted_poem,
            "language": str(result.template.get("language", "")),
            "centered": bool(result.template.get("centered", True)),
            "checker_pass": result.checker_pass,
            "checker_suggestions": result.checker_suggestions,
            "step_details": result.step_details,
            "round_details": result.round_details,
        },
        to=session_id,
    )


@socketio.on("generate")
def handle_generate(data: Any = None) -> None:
    """Start generation: run the four-step pipeline in a background thread.

    Args:
        data: Event payload (topic, template_key).

    """
    from src.pipeline.pipeline import GenerationPaused, PoetryPipeline

    if not isinstance(data, dict):
        emit("error", {"message": "Invalid request payload"})
        return
    with _activity_lock:
        if _vocabulary_busy():
            emit(
                "error",
                {"message": "Vocabulary is being updated; please wait and try again"},
            )
            return

        topic = str(data.get("topic", ""))
        template_key = str(data.get("template_key", ""))
        session_id = request.sid  # type: ignore[attr-defined]  # socketio

        if not topic or not template_key:
            emit("error", {"message": "Topic and template must not be empty"})
            return

        logger.info(
            "generate started session=%s template=%s topic=%r",
            session_id,
            template_key,
            topic,
        )
        pipeline = PoetryPipeline()
        with _session_lock:
            if session_id in _active_jobs:
                emit("error", {"message": "A generation is already in progress"})
                return
            job_token = object()
            _active_jobs[session_id] = job_token
            pause_event = threading.Event()
            _pause_events[session_id] = pause_event
            _active_states[session_id] = {"paused": False}

    def _job_is_current() -> bool:
        """Return whether this thread still owns the session job."""
        return _active_jobs.get(session_id) is job_token

    def _cleanup_job() -> None:
        """Remove job/pause bookkeeping for this thread only."""
        with _session_lock:
            _active_jobs.pop(session_id, None)
            _pause_events.pop(session_id, None)

    def on_progress(state_dict: dict[str, Any]) -> None:
        """Push pipeline progress to the session.

        Args:
            state_dict: Pipeline state dictionary.

        """
        if _job_is_current():
            socketio.emit("progress", state_dict, to=session_id)

    def on_state(state: Any) -> None:
        """Remember the live pipeline state for pause/manual editing.

        Args:
            state: PipelineState.

        """
        with _session_lock:
            if not _job_is_current():
                return
            entry = _active_states.setdefault(session_id, {"paused": False})
            entry["pipeline_state"] = state
            entry["paused"] = False

    def run() -> None:
        """Run the four-step pipeline in a background thread and emit events."""
        try:
            result = pipeline.run(
                topic=topic,
                template_key=template_key,
                on_progress=on_progress,
                on_state=on_state,
                pause_event=pause_event,
            )
        except GenerationPaused:
            with _session_lock:
                if not _job_is_current():
                    return
                state = _active_states.get(session_id, {}).get("pipeline_state")
                if state is not None:
                    entry = _active_states.setdefault(session_id, {})
                    entry["pipeline_state"] = state
                    entry["paused"] = True
                    _cleanup_job()
                    socketio.emit(
                        "paused", _state_payload(state, "paused"), to=session_id
                    )
                else:
                    _cleanup_job()
            return
        except Exception as e:  # noqa: BLE001 - generation thread: emit error
            with _session_lock:
                if not _job_is_current():
                    return
                _cleanup_job()
            logger.error("generate failed session=%s: %s", session_id, e)
            socketio.emit(
                "error", {"message": f"Generation failed: {e}"}, to=session_id
            )
            return
        with _session_lock:
            if not _job_is_current():
                return
            _active_states[session_id] = {
                "pipeline_state": result,
                "paused": False,
            }
            _cleanup_job()
        logger.info(
            "generate finished session=%s checker_pass=%s rounds=%s",
            session_id,
            result.checker_pass,
            result.refine_rounds,
        )
        _emit_done(session_id, result)

    threading.Thread(target=run, daemon=True).start()


@socketio.on("pause_generation")
def handle_pause_generation() -> None:
    """Request a pause at the next safe pipeline boundary."""
    session_id = request.sid  # type: ignore[attr-defined]
    if session_id not in _active_jobs:
        emit("error", {"message": "No active generation to pause"})
        return
    event = _pause_events.get(session_id)
    if event is None:
        emit("error", {"message": "No active generation to pause"})
        return
    event.set()
    emit("pause_requested")


def _validate_manual_edit(
    state: Any, lines: list[str], title: str
) -> tuple[bool, list[str]]:
    """Validate manually edited lines for the active template.

    Args:
        state: PipelineState.
        lines: Edited poem lines.
        title: Edited title.

    Returns:
        (passed, errors).

    """
    from src.prosody.meter_validator import MeterValidator
    from src.templates import get as get_template

    try:
        template_obj = get_template(state.template_key)
    except KeyError, ValueError:
        return False, ["Unknown template"]
    try:
        result = MeterValidator().validate(lines, template_obj.to_dict(), template_obj)
    except Exception as e:  # noqa: BLE001 - user custom code/runtime failure
        return False, [str(e)]
    return result.passed, result.errors


@socketio.on("manual_edit")
def handle_manual_edit(data: Any = None) -> None:
    """Apply a manual poem edit to the remembered pipeline state."""
    if not isinstance(data, dict):
        emit("error", {"message": "Invalid request payload"})
        return
    with _session_lock:
        session_id = request.sid  # type: ignore[attr-defined]
        if session_id in _active_jobs:
            emit("error", {"message": "A generation is still running"})
            return
        state = _active_states.get(session_id, {}).get("pipeline_state")
        if state is None:
            emit("error", {"message": "No active generation to edit"})
            return
        raw_lines = data.get("lines")
        if not isinstance(raw_lines, list) or not raw_lines:
            emit("error", {"message": "Poem lines must not be empty"})
            return
        lines = [str(line) for line in raw_lines]
        title = str(data.get("title", state.title))
        passed, errors = _validate_manual_edit(state, lines, title)
        if not passed:
            emit("manual_edit_error", {"errors": errors})
            return
        state.draft = lines
        state.title = title
        state.checker_pass = False
        state.final_poem = []
        from src.templates import get as get_template

        template_obj = get_template(state.template_key)
        poem_lines = [title, *lines]
        formatted = str(template_obj.format_poem(poem_lines, state.punctuation or None))
        state.formatted_poem = formatted if title else formatted.lstrip("\n")
        state.round_details.append(
            {
                "round": max(
                    [int(item.get("round", 0)) for item in state.round_details] or [0]
                )
                + 1,
                "status": "manual",
                "content": "Manual edit",
                "poem": list(lines),
                "title": title,
                "punctuation": list(state.punctuation),
            }
        )
        emit("manual_edit_saved", _state_payload(state, "manual_edit"))


@socketio.on("resume_generation")
def handle_resume_generation() -> None:
    """Resume a paused generation from the edited pipeline state."""
    session_id = request.sid  # type: ignore[attr-defined]
    with _activity_lock:
        if _vocabulary_busy():
            emit(
                "error",
                {"message": "Vocabulary is being updated; please wait and try again"},
            )
            return
        with _session_lock:
            if session_id in _active_jobs:
                emit("error", {"message": "A generation is already in progress"})
                return
            entry = _active_states.get(session_id, {})
            state = entry.get("pipeline_state")
            if state is None or not entry.get("paused"):
                emit("error", {"message": "No paused generation to resume"})
                return
            job_token = object()
            _active_jobs[session_id] = job_token
            event = threading.Event()
            _pause_events[session_id] = event
            entry["paused"] = False
            _active_states[session_id] = entry
    from src.pipeline.pipeline import GenerationPaused, PoetryPipeline

    pipeline = PoetryPipeline()

    def _job_is_current() -> bool:
        """Return whether this thread still owns the resume job."""
        return _active_jobs.get(session_id) is job_token

    def _cleanup_job() -> None:
        """Remove resume job/pause bookkeeping for this thread only."""
        with _session_lock:
            _active_jobs.pop(session_id, None)
            _pause_events.pop(session_id, None)

    def on_progress(state_dict: dict[str, Any]) -> None:
        if _job_is_current():
            socketio.emit("progress", state_dict, to=session_id)

    def on_state(live: Any) -> None:
        with _session_lock:
            if not _job_is_current():
                return
            entry = _active_states.setdefault(session_id, {"paused": False})
            entry["pipeline_state"] = live
            entry["paused"] = False

    def run() -> None:
        try:
            result = pipeline.continue_with_feedback(
                state=state,
                user_feedback="",
                on_progress=on_progress,
                on_state=on_state,
                pause_event=event,
            )
        except GenerationPaused:
            with _session_lock:
                if not _job_is_current():
                    return
                live = _active_states.get(session_id, {}).get("pipeline_state", state)
                entry = _active_states.setdefault(session_id, {})
                entry["pipeline_state"] = live
                entry["paused"] = True
                _cleanup_job()
            socketio.emit("paused", _state_payload(live, "paused"), to=session_id)
            return
        except Exception as e:  # noqa: BLE001 - resume thread: emit error
            with _session_lock:
                if not _job_is_current():
                    return
                _cleanup_job()
            logger.error("resume failed session=%s: %s", session_id, e)
            socketio.emit(
                "error", {"message": f"Generation failed: {e}"}, to=session_id
            )
            return
        with _session_lock:
            if not _job_is_current():
                return
            _active_states[session_id] = {
                "pipeline_state": result,
                "paused": False,
            }
            _cleanup_job()
        _emit_done(session_id, result)

    threading.Thread(target=run, daemon=True).start()


@socketio.on("feedback")
def handle_feedback(data: Any = None) -> None:
    """Continue from user feedback: re-run Step 3 polishing with it.

    Args:
        data: Event payload (user feedback text).

    """
    if not isinstance(data, dict):
        emit("error", {"message": "Invalid request payload"})
        return
    with _activity_lock:
        if _vocabulary_busy():
            emit(
                "error",
                {"message": "Vocabulary is being updated; please wait and try again"},
            )
            return

        from src.pipeline.pipeline import GenerationPaused, PoetryPipeline

        feedback = str(data.get("feedback", ""))
        session_id = request.sid  # type: ignore[attr-defined]  # socketio

        with _session_lock:
            if session_id in _active_jobs:
                emit("error", {"message": "A generation is already in progress"})
                return
            session_data = _active_states.get(session_id, {})
            pipeline_state = session_data.get("pipeline_state")
            if pipeline_state is None:
                emit(
                    "error",
                    {"message": "No active generation session; generate a poem first"},
                )
                return
            job_token = object()
            _active_jobs[session_id] = job_token
            pause_event = threading.Event()
            _pause_events[session_id] = pause_event
            _active_states[session_id] = {
                "pipeline_state": pipeline_state,
                "paused": False,
            }

    pipeline = PoetryPipeline()

    def _job_is_current() -> bool:
        """Return whether this thread still owns the feedback job."""
        return _active_jobs.get(session_id) is job_token

    def _cleanup_job() -> None:
        """Remove feedback job/pause bookkeeping for this thread only."""
        with _session_lock:
            _active_jobs.pop(session_id, None)
            _pause_events.pop(session_id, None)

    def on_progress(state_dict: dict[str, Any]) -> None:
        """Push pipeline progress to the session.

        Args:
            state_dict: Pipeline state dictionary.

        """
        if _job_is_current():
            socketio.emit("progress", state_dict, to=session_id)

    def on_state(live: Any) -> None:
        """Remember live feedback-continuation state."""
        with _session_lock:
            if not _job_is_current():
                return
            entry = _active_states.setdefault(session_id, {"paused": False})
            entry["pipeline_state"] = live
            entry["paused"] = False

    def run() -> None:
        """Re-run the pipeline in a background thread and emit events."""
        try:
            result = pipeline.continue_with_feedback(
                state=pipeline_state,
                user_feedback=feedback,
                on_progress=on_progress,
                on_state=on_state,
                pause_event=pause_event,
            )
        except GenerationPaused:
            with _session_lock:
                if not _job_is_current():
                    return
                live = _active_states.get(session_id, {}).get(
                    "pipeline_state", pipeline_state
                )
                entry = _active_states.setdefault(session_id, {})
                entry["pipeline_state"] = live
                entry["paused"] = True
                _cleanup_job()
            socketio.emit("paused", _state_payload(live, "paused"), to=session_id)
            return
        except Exception as e:  # noqa: BLE001 - feedback thread: emit error
            with _session_lock:
                if not _job_is_current():
                    return
                _cleanup_job()
            logger.error("feedback failed session=%s: %s", session_id, e)
            socketio.emit(
                "error", {"message": f"Feedback processing failed: {e}"}, to=session_id
            )
            return
        with _session_lock:
            if not _job_is_current():
                return
            _active_states[session_id] = {
                "pipeline_state": result,
                "paused": False,
            }
            _cleanup_job()
        logger.info(
            "feedback finished session=%s checker_pass=%s rounds=%s",
            session_id,
            result.checker_pass,
            result.refine_rounds,
        )
        _emit_done(session_id, result)

    threading.Thread(target=run, daemon=True).start()


def _sequence_payload(state: Any) -> dict[str, Any]:
    """Convert the poem-sequence state into a serializable dictionary.

    Args:
        state: SequenceState.

    Returns:
        Sequence dictionary usable by the frontend.

    """
    return {
        "title": state.title,
        "plan_text": state.plan_text,
        "plan_completed": state.plan_completed,
        "completed": state.completed,
        "ok": state.ok,
        "poems": [
            {
                "title": p.final_title or p.title,
                "planned_title": p.title,
                "template_key": p.template_key,
                "language": p.language,
                "centered": p.centered,
                "prompt": p.prompt,
                "draft": list(p.draft),
                "checker_pass": p.checker_pass,
                "checker_suggestions": p.checker_suggestions,
                "formatted_poem": p.formatted_poem,
                "rounds": p.rounds,
                "done": p.done,
            }
            for p in state.poems
        ],
    }


@socketio.on("generate_sequence")
def handle_generate_sequence(data: Any = None) -> None:
    """Start sequence generation: plan → generate/check each poem → assemble.

    Args:
        data: Event payload (topic = overall goal; template_keys = meters).

    """
    from src.pipeline.sequence import PoemSequencePipeline

    if not isinstance(data, dict):
        emit("error", {"message": "Invalid request payload"})
        return
    with _activity_lock:
        if _vocabulary_busy():
            emit(
                "error",
                {"message": "Vocabulary is being updated; please wait and try again"},
            )
            return

        topic = str(data.get("topic", ""))
        session_id = request.sid  # type: ignore[attr-defined]  # socketio

        if not topic:
            emit("error", {"message": "Sequence topic must not be empty"})
            return

        template_keys: list[str] | None = None
        if "template_keys" in data:
            raw = data.get("template_keys")
            if not isinstance(raw, list) or not raw:
                emit("error", {"message": "Select a meter for each poem"})
                return
            template_keys = [str(item) for item in raw]

        logger.info("generate_sequence started session=%s topic=%r", session_id, topic)
        pipeline = PoemSequencePipeline()
        with _session_lock:
            if session_id in _active_jobs:
                emit("error", {"message": "A generation is already in progress"})
                return
            job_token = object()
            _active_jobs[session_id] = job_token
            cancel_event = threading.Event()
            _sequence_cancel_events[session_id] = cancel_event

    def _job_is_current() -> bool:
        """Return whether this thread still owns the sequence job."""
        return _active_jobs.get(session_id) is job_token

    def _cleanup_job() -> None:
        """Remove the sequence job marker when still owned by this thread."""
        with _session_lock:
            _active_jobs.pop(session_id, None)
            _sequence_cancel_events.pop(session_id, None)

    def on_progress(state_dict: dict[str, Any]) -> None:
        """Push sequence planning/generation progress to the session.

        Args:
            state_dict: Sequence state dictionary.

        """
        if _job_is_current():
            socketio.emit("sequence_progress", state_dict, to=session_id)

    def run() -> None:
        """Run the sequence pipeline in a background thread and emit events."""
        try:
            state = pipeline.run(
                topic,
                on_progress=on_progress,
                template_keys=template_keys,
                cancel_event=cancel_event,
            )
        except Exception as e:  # noqa: BLE001 - sequence thread: emit error
            with _session_lock:
                if not _job_is_current():
                    return
                _cleanup_job()
            logger.error("generate_sequence failed session=%s: %s", session_id, e)
            socketio.emit(
                "error", {"message": f"Sequence generation failed: {e}"}, to=session_id
            )
            return
        with _session_lock:
            if not _job_is_current():
                return
            _active_sequences[session_id] = {"sequence_state": state}
            _cleanup_job()
        logger.info(
            "generate_sequence finished session=%s poems=%s ok=%s",
            session_id,
            len(state.poems),
            state.ok,
        )
        socketio.emit("sequence_done", _sequence_payload(state), to=session_id)

    threading.Thread(target=run, daemon=True).start()


@socketio.on("disconnect")
def handle_disconnect() -> None:
    """Disconnect: clean up the session state."""
    session_id = request.sid  # type: ignore[attr-defined]  # socketio
    with _session_lock:
        event = _pause_events.pop(session_id, None)
        if event is not None:
            event.set()
        sequence_event = _sequence_cancel_events.pop(session_id, None)
        if sequence_event is not None:
            sequence_event.set()
        _active_states.pop(session_id, None)
        _active_sequences.pop(session_id, None)
        _active_jobs.pop(session_id, None)
        _active_jobs.pop(f"template:{session_id}", None)


def _validate_constraint_tables(
    alternatives: Any,
    *,
    lines: int,
    syllables_per_line: list[int],
) -> str | None:
    """Validate constraint tables supplied to the custom-template API.

    Args:
        alternatives: Candidate constraint tables.
        lines: Expected number of poem lines.
        syllables_per_line: Expected syllable count per line.

    Returns:
        Error message, or None when the tables are structurally valid.
    """
    if not isinstance(alternatives, list):
        return "Invalid constraints: expected a list of constraint tables"
    for table in alternatives:
        if not isinstance(table, list):
            return "Invalid constraints: each table must be a list"
        if len(table) > lines:
            return "Invalid constraints: table has too many rows"
        for row_idx, row in enumerate(table):
            if not isinstance(row, list):
                return "Invalid constraints: each row must be a list"
            if row_idx < len(syllables_per_line) and len(row) > int(
                syllables_per_line[row_idx]
            ):
                return "Invalid constraints: row has too many cells"
            for cell in row:
                if not isinstance(cell, dict):
                    return "Invalid constraints: each cell must be an object"
                attributes = cell.get("attributes", {})
                if not isinstance(attributes, dict):
                    return "Invalid constraints: cell attributes must be an object"
                for attr_key, attr_value in attributes.items():
                    if not isinstance(attr_key, str) or not isinstance(attr_value, str):
                        return "Invalid constraints: attribute values must be strings"
                for field in ("onset", "nucleus", "coda"):
                    if field in cell and not isinstance(cell[field], str):
                        return f"Invalid constraints: {field} must be a string"
    return None


def _render_constraint_table(constraints: list[Any]) -> str:
    """Render one per-position constraint table as Python literal source.

    Args:
        constraints: Per-position constraints (line -> cell -> {attributes}).

    Returns:
        Python list literal source.

    """
    constraints_code: list[str] = []
    for line_c in constraints:
        cells: list[str] = []
        for c in line_c if isinstance(line_c, list) else []:
            attrs = c.get("attributes", {}) if isinstance(c, dict) else {}
            non_empty = {k: str(v) for k, v in attrs.items() if v}
            if non_empty:
                rendered = json.dumps(non_empty, ensure_ascii=False)
                cells.append(f"_make_syl(attributes={rendered})")
            else:
                cells.append("_make_syl()")
        constraints_code.append("[" + ", ".join(cells) + "]")
    if not constraints_code:
        return "[]"
    return "[\n            " + ",\n            ".join(constraints_code) + "\n        ]"


def _build_custom_template_code(
    name: str,
    language: str,
    lines: int,
    syllables_per_line: list[int],
    dimension: str,
    constraints: list[Any],
    custom_code: str,
    class_name: str,
    file_key: str,
    alternatives: list[Any] | None = None,
    rhyme_scheme: str = "",
    rhyme_distinct: bool = False,
    structural_rules: dict[str, Any] | None = None,
    rule_note: str = "",
    centered: bool = True,
) -> str:
    """Generate Python source for a custom template (written to disk).

    Args:
        name: Template display name.
        language: Language code (zh/en/fr/it/la).
        lines: Number of lines.
        syllables_per_line: Syllables per line.
        dimension: Per-position constraint attribute key ("" = none).
        constraints: Per-position constraints (line -> cell -> {attributes}).
        custom_code: Extra validate_full code supplied by the user.
        class_name: Generated template class name.
        file_key: Registration key (custom_<name>).
        alternatives: Multiple constraint tables (any one suffices);
            constraints is used when empty.
        rhyme_scheme: Normalized rhyme scheme (e.g. "ABABCDCDEFEFGG"; empty
            means no rhyme).
        rhyme_distinct: Whether distinct rhyme groups must all differ.
        structural_rules: Materialized structural rules (e.g. jinti tone
            skeleton / three-ping-tails / isolated-ping).
        rule_note: User-written template rule description (given to the
            writer AI as a prompt).
        centered: Whether custom poems are displayed centered by default.

    Returns:
        Source text that can be written directly to
        src/templates/custom_*.py.

    """
    tables: list[Any] = (
        list(alternatives)
        if alternatives
        else ([list(constraints)] if constraints else [])
    )
    if not tables:
        tables = [[]]
    rendered_tables = [_render_constraint_table(list(table or [])) for table in tables]

    # REUSE header for the generated file. The SPDX tag is split and joined so
    # this file never contains a contiguous literal that REUSE would
    # misinterpret as a license expression (reuse lint reports it invalid).
    spdx_line = "# SPDX-License-" + "Identifier: MIT"
    rhyme_import = "from .rhyme import check_rhyme_scheme\n" if rhyme_scheme else ""
    structural_import = (
        "from .structural import check_structural_rules\n" if structural_rules else ""
    )
    rule_parts = [
        (
            f"Custom meter template: {lines} lines; syllables per line: "
            f"{', '.join(str(s) for s in syllables_per_line)}"
        )
    ]
    if len(tables) > 1:
        rule_parts.append(
            f"{len(tables)} alternative syllable-constraint variants; "
            "satisfying any one is enough"
        )
    from src.templates.rhyme import rhyme_scheme_description

    rhyme_desc = rhyme_scheme_description(rhyme_scheme)
    if rhyme_desc:
        rule_parts.append(
            rhyme_desc
            + (
                " (distinct rhyme groups must not share words)"
                if rhyme_distinct
                else ""
            )
        )
    if structural_rules:
        if structural_rules.get("kind") == "ci":
            rule_parts.append(
                "Ci-form structural rules (rhyme groups / refrain / rhyme "
                "change / three-level-tone tail) are preserved by conversion"
            )
        else:
            rule_parts.append(
                "Near-style (jinti) structural rules (tone skeleton / "
                "three-level tail / isolated level / rhyme) are preserved by "
                "conversion"
            )
    rule_description = "; ".join(rule_parts) + "."
    code_body = (
        f"# Copyright (c) 2026 xhdlphzr\n"
        f"{spdx_line}\n"
        "# Auto-generated custom template\n\n"
        f"from . import PoetryTemplate, _make_syl, register\n"
        f"from . import {language} as rules\n"
        f"{rhyme_import}{structural_import}\n"
        f"class {class_name}(PoetryTemplate):\n"
        f"    name = {json.dumps(name, ensure_ascii=False)}\n"
        f'    language = "{language}"\n'
        f"    lines = {lines}\n"
        f"    syllables_per_line = {syllables_per_line}\n"
        f"    rhyme_scheme = {json.dumps(rhyme_scheme, ensure_ascii=False)}\n"
        f"    rhyme_distinct = {rhyme_distinct!r}\n"
        f"    centered = {centered!r}\n"
        f"    custom_code = {json.dumps(custom_code, ensure_ascii=False)}\n"
        f"    structural_rules = {structural_rules!r}\n"
        f"    rule_note = {json.dumps(rule_note, ensure_ascii=False)}\n"
        f"    rule_description = {json.dumps(rule_description, ensure_ascii=False)}\n\n"
        f"    def get_syllable_constraints(self):\n"
        f"        return {rendered_tables[0]}\n\n"
    )
    if len(rendered_tables) > 1:
        alternatives_str = (
            "[\n"
            + ",\n".join("            " + table for table in rendered_tables)
            + "\n        ]"
        )
        code_body += (
            "    def get_syllable_constraint_alternatives(self):\n"
            f"        return {alternatives_str}\n\n"
        )
    code_body += "    def validate_full(self, poem, syllables):\n        errors = []\n"
    if structural_rules:
        code_body += (
            f"        errors.extend(\n"
            f"            check_structural_rules(\n"
            f"                {json.dumps(language, ensure_ascii=False)},\n"
            f"                poem,\n"
            f"                syllables,\n"
            f"                self.structural_rules,\n"
            f"            )\n"
            f"        )\n"
        )
    if rhyme_scheme:
        code_body += (
            f"        errors.extend(\n"
            f"            check_rhyme_scheme(\n"
            f"                {json.dumps(language, ensure_ascii=False)},\n"
            f"                poem,\n"
            f"                {json.dumps(rhyme_scheme, ensure_ascii=False)},\n"
            f"                distinct={rhyme_distinct!r},\n"
            f"                syllables=syllables,\n"
            f"            )\n"
            f"        )\n"
        )
    if custom_code:
        for line in custom_code.split("\n"):
            if line.strip():
                code_body += f"        {line}\n"
    code_body += "        return errors\n\n\n"
    suffix = file_key.removeprefix("custom_")
    code_body += f"def register_custom_{suffix}():\n"
    code_body += f'    register("{file_key}", {class_name}())\n'
    return code_body


def _smoke_validate_custom_template(key: str, syllables_per_line: list[int]) -> None:
    """Exercise a just-registered template's validate_full on a dummy poem."""
    from src.models.syllable import Syllable
    from src.templates import get as get_template

    template = get_template(key)
    poem = ["x"] * len(syllables_per_line)
    syllables = [
        [Syllable(nucleus="?") for _ in range(count)] for count in syllables_per_line
    ]
    try:
        template.validate_full(poem, syllables)
    except Exception as e:  # smoke test reports broken user code
        raise RuntimeError(f"Template validation failed: {e}") from e


def _create_custom_template(
    name: str,
    language: str,
    lines: int,
    syllables_per_line: list[int],
    alternatives: list[Any],
    custom_code: str,
    rhyme_scheme: str = "",
    rhyme_distinct: bool = False,
    structural_rules: dict[str, Any] | None = None,
    rule_note: str = "",
    centered: bool = True,
) -> tuple[int, dict[str, Any]]:
    """Persist a custom template and hot-register it.

    Args:
        name: Template display name.
        language: Language code.
        lines: Number of lines.
        syllables_per_line: Syllables per line.
        alternatives: Multiple per-position constraint tables.
        custom_code: Custom whole-poem validation code.
        rhyme_scheme: Normalized rhyme scheme.
        rhyme_distinct: Whether distinct rhyme groups must all differ.
        structural_rules: Materialized structural rules (optional).
        rule_note: User-written template rule description (optional; prompt
            for the writer AI).
        centered: Whether custom poems are displayed centered by default.

    Returns:
        (HTTP status code, response payload); success includes the key.

    """
    import re

    if "\n" in name or "\r" in name:
        return 400, {
            "status": "error",
            "message": "Template name must be a single line",
        }
    safe_name = re.sub(r"\W+", "_", name).strip("_")
    function_name = f"register_custom_{safe_name}"
    class_name = f"Custom{safe_name.title().replace('_', '')}Template"
    if (
        not safe_name
        or not safe_name.isidentifier()
        or not class_name.isidentifier()
        or not function_name.isidentifier()
        or any(ch.isdigit() and not ch.isascii() for ch in safe_name)
    ):
        return 400, {
            "status": "error",
            "message": (
                "Template name must contain letters or digits and form a "
                "valid identifier"
            ),
        }

    from src.templates.rhyme import normalize_rhyme_scheme
    from src.templates.structural import normalize_structural_rules

    if any(
        count < 1 or count > MAX_CUSTOM_TEMPLATE_SYLLABLES
        for count in syllables_per_line
    ):
        return 400, {
            "status": "error",
            "message": (
                "Syllables per line must be between 1 and "
                f"{MAX_CUSTOM_TEMPLATE_SYLLABLES}"
            ),
        }
    if alternatives and len(alternatives) > MAX_CUSTOM_TEMPLATE_ALTERNATIVES:
        return 400, {
            "status": "error",
            "message": (
                "Invalid constraints: at most "
                f"{MAX_CUSTOM_TEMPLATE_ALTERNATIVES} alternative kinds are allowed"
            ),
        }

    constraint_error = _validate_constraint_tables(
        alternatives,
        lines=lines,
        syllables_per_line=syllables_per_line,
    )
    if constraint_error:
        return 400, {"status": "error", "message": constraint_error}

    rhyme_scheme, rhyme_error = normalize_rhyme_scheme(rhyme_scheme, lines)
    if rhyme_error:
        return 400, {"status": "error", "message": rhyme_error}
    structural, structural_error = normalize_structural_rules(
        structural_rules, language=language
    )
    if structural_error:
        return 400, {"status": "error", "message": structural_error}

    file_key = f"custom_{safe_name}"
    file_path = _custom_templates_dir() / f"{file_key}.py"

    dimension, _value_options = custom_template_schemes().get(language, ("", ()))
    code_body = _build_custom_template_code(
        name=name,
        language=language,
        lines=lines,
        syllables_per_line=syllables_per_line,
        dimension=dimension,
        constraints=list(alternatives[0]) if alternatives else [],
        custom_code=custom_code,
        class_name=class_name,
        file_key=file_key,
        alternatives=list(alternatives),
        rhyme_scheme=rhyme_scheme,
        rhyme_distinct=rhyme_distinct,
        structural_rules=structural,
        rule_note=rule_note,
        centered=centered,
    )

    try:
        compile(code_body, f"{file_key}.py", "exec")
    except (SyntaxError, ValueError) as e:
        return 500, {
            "status": "error",
            "message": f"Invalid template code: {e}",
        }

    with _templates_lock:
        if has_template(file_key, casefold=True):
            return 409, {
                "status": "error",
                "message": f"Template '{file_key}' already exists",
            }
        for directory in (_custom_templates_dir(), _legacy_custom_templates_dir()):
            if directory is None or not directory.exists():
                continue
            target_name = f"{file_key}.py".casefold()
            if any(
                existing.name.casefold() == target_name
                for existing in directory.glob("custom_*.py")
            ):
                return 409, {
                    "status": "error",
                    "message": f"Template '{file_key}' already exists",
                }

        try:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text(code_body, encoding="utf-8")
        except OSError as e:
            with suppress(OSError):
                file_path.unlink(missing_ok=True)
            return 500, {
                "status": "error",
                "message": f"Failed to write template file: {e}",
            }

        try:
            module = _load_custom_template_module(file_path)
            reg_func = getattr(module, function_name, None)
            if not callable(reg_func):
                raise TypeError("Template registration function is missing")
            reg_func()
            if has_template(file_key):
                _smoke_validate_custom_template(file_key, syllables_per_line)
        except Exception as e:  # noqa: BLE001 - template registration error -> 500
            unregister(file_key)
            sys.modules.pop(f"src.templates.{file_key}", None)
            with suppress(OSError):
                file_path.unlink(missing_ok=True)
            return 500, {
                "status": "error",
                "message": f"Template registration failed: {e}",
            }

        count = len(_list_templates())

    socketio.emit("templates_updated", {"count": count})
    logger.info("Custom template created: %s (%s, %d lines)", name, language, lines)
    return 200, {
        "status": "ok",
        "message": f"Template '{name}' created and registered",
        "count": count,
        "key": file_key,
    }


def _create_custom_template_from_draft(
    draft: Any,
) -> tuple[int, dict[str, Any]]:
    """Persist and register the template editor AI's draft.

    Args:
        draft: TemplateDraft instance.

    Returns:
        (HTTP status code, response payload).

    """
    return _create_custom_template(
        name=str(draft.name),
        language=str(draft.language),
        lines=int(draft.lines),
        syllables_per_line=list(draft.syllables_per_line),
        alternatives=[list(table) for table in draft.constraint_tables()],
        custom_code=str(draft.code),
        rhyme_scheme=str(draft.rhyme_scheme),
        rhyme_distinct=bool(draft.rhyme_distinct),
        structural_rules=(
            dict(draft.structural_rules) if draft.structural_rules else None
        ),
        rule_note=str(draft.rule_note),
        centered=bool(getattr(draft, "centered", True)),
    )


@app.route("/api/templates/custom", methods=["POST"])
def api_create_custom_template() -> Any:
    """Create a custom metrical template (persisted and hot-registered).

    The template is written as src/templates/custom_*.py.

    Returns:
        JSON Response (template key on success, or an error message).

    Raises:
        400: Invalid request format or invalid template code.
        403: CSRF token validation failed.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    name = str(data.get("name", "")).strip()
    language = str(data.get("language", "zh"))
    try:
        lines = int(data.get("lines", 4))
    except TypeError, ValueError, OverflowError:
        lines = 4
    lines = max(1, min(lines, 30))
    syllables_per_line = data.get("syllables_per_line", [5] * lines)
    raw_constraints = data.get("constraints", [])
    if not isinstance(raw_constraints, list):
        return jsonify(
            {
                "status": "error",
                "message": "Invalid constraints: constraints must be a list",
            }
        ), 400
    constraints = raw_constraints
    custom_code = str(data.get("code", "")).strip()

    if not name:
        return jsonify(
            {"status": "error", "message": "Template name must not be empty"}
        ), 400
    schemes = custom_template_schemes()
    if language not in schemes:
        return jsonify({"status": "error", "message": "Unsupported language"}), 400
    try:
        syllables_per_line = [max(1, int(s)) for s in syllables_per_line][:lines]
    except TypeError, ValueError, OverflowError:
        return jsonify(
            {"status": "error", "message": "Invalid syllables-per-line format"}
        ), 400
    if any(count > MAX_CUSTOM_TEMPLATE_SYLLABLES for count in syllables_per_line):
        return jsonify(
            {
                "status": "error",
                "message": (
                    "Syllables per line must be between 1 and "
                    f"{MAX_CUSTOM_TEMPLATE_SYLLABLES}"
                ),
            }
        ), 400
    if len(syllables_per_line) != lines:
        return jsonify(
            {
                "status": "error",
                "message": "Syllables list length must equal the number of lines",
            }
        ), 400

    if "alternatives" in data:
        raw_alternatives = data.get("alternatives")
        if not isinstance(raw_alternatives, list):
            return jsonify(
                {
                    "status": "error",
                    "message": "Invalid constraints: alternatives must be a list",
                }
            ), 400
        if raw_alternatives:
            if any(not isinstance(table, list) for table in raw_alternatives):
                return jsonify(
                    {
                        "status": "error",
                        "message": (
                            "Invalid constraints: each alternative must be a list"
                        ),
                    }
                ), 400
            alternatives = raw_alternatives
        else:
            alternatives = [constraints]
    else:
        alternatives = [constraints]

    from src.templates.rhyme import normalize_rhyme_scheme

    rhyme_scheme, rhyme_error = normalize_rhyme_scheme(
        str(data.get("rhyme_scheme", "")), lines
    )
    if rhyme_error:
        return jsonify({"status": "error", "message": rhyme_error}), 400
    rhyme_distinct = bool(data.get("rhyme_distinct", False))
    raw_structural = data.get("structural_rules")
    structural_rules = raw_structural if isinstance(raw_structural, dict) else None
    rule_note = str(data.get("rule_note", "") or "").strip()
    if len(rule_note) > 4000:
        return jsonify(
            {
                "status": "error",
                "message": "Template rule description must not exceed 4000 characters",
            }
        ), 400

    status, payload = _create_custom_template(
        name=name,
        language=language,
        lines=lines,
        syllables_per_line=syllables_per_line,
        alternatives=alternatives,
        custom_code=custom_code,
        rhyme_scheme=rhyme_scheme,
        rhyme_distinct=rhyme_distinct,
        structural_rules=structural_rules,
        rule_note=rule_note,
        centered=bool(data.get("centered", True)),
    )
    return jsonify(payload), status


@socketio.on("edit_template")
def handle_edit_template(data: Any = None) -> None:
    """Template editor AI: configure the template in a background thread.

    Thoughts, answers, and tool calls are streamed to the frontend.

    Args:
        data: Event payload (prompt = description; draft = current draft).

    """
    session_id = request.sid  # type: ignore[attr-defined]  # socketio

    if not isinstance(data, dict):
        socketio.emit(
            "template_ai_done",
            {"status": "error", "message": "Invalid request payload"},
            to=session_id,
        )
        return

    from src.agents.editor_ai import TemplateEditorAI
    from src.config import get_config

    prompt = str(data.get("prompt", "")).strip()
    raw_draft = data.get("draft")
    draft_payload = raw_draft if isinstance(raw_draft, dict) else {}

    if not prompt:
        socketio.emit(
            "template_ai_done",
            {"status": "error", "message": "Describe the template you want first"},
            to=session_id,
        )
        return

    editor_config = get_config().editor
    if not editor_config.get("api_key"):
        socketio.emit(
            "template_ai_done",
            {
                "status": "error",
                "message": (
                    "Template AI is not configured; set a template AI API key "
                    "in Settings first"
                ),
            },
            to=session_id,
        )
        return

    job_key = f"template:{session_id}"
    with _activity_lock:
        if _vocabulary_busy():
            socketio.emit(
                "template_ai_done",
                {
                    "status": "error",
                    "message": "Vocabulary is being updated; please wait and try again",
                },
                to=session_id,
            )
            return
        with _session_lock:
            if job_key in _active_jobs:
                socketio.emit(
                    "template_ai_done",
                    {
                        "status": "error",
                        "message": "Template AI is already in progress",
                    },
                    to=session_id,
                )
                return
            job_token = object()
            _active_jobs[job_key] = job_token

    logger.info("edit_template started session=%s prompt=%r", session_id, prompt)

    def _cleanup_job() -> None:
        """Remove the template-AI job marker if still owned by this thread."""
        with _session_lock:
            if _active_jobs.get(job_key) is job_token:
                _active_jobs.pop(job_key, None)

    def _job_is_current() -> bool:
        """Return whether this thread still owns the template-AI job."""
        with _session_lock:
            return _active_jobs.get(job_key) is job_token

    def run() -> None:
        """Run the template editor AI in a background thread and push events."""
        try:
            agent = TemplateEditorAI(editor_config)

            def on_event(event: dict[str, Any]) -> None:
                """Push one template-AI event to the session.

                Args:
                    event: Event dictionary.

                """
                if _job_is_current():
                    socketio.emit("template_ai", event, to=session_id)

            result = agent.edit(prompt, draft_payload, emit=on_event)
            if not _job_is_current():
                _cleanup_job()
                return
            draft_result = result.draft.to_payload()
            if not result.submitted:
                _cleanup_job()
                socketio.emit(
                    "template_ai_done",
                    {
                        "status": "ok",
                        "draft": draft_result,
                        "created_key": None,
                        "message": result.message,
                    },
                    to=session_id,
                )
                return
            status, body = _create_custom_template_from_draft(result.draft)
        except Exception as e:  # noqa: BLE001 - template-AI thread: emit error
            _cleanup_job()
            logger.error("edit_template failed session=%s: %s", session_id, e)
            socketio.emit(
                "template_ai_done",
                {"status": "error", "message": f"Template AI processing failed: {e}"},
                to=session_id,
            )
            return

        _cleanup_job()
        if status == 200:
            logger.info("Template AI created template: %s", body.get("key"))
            socketio.emit(
                "template_ai_done",
                {
                    "status": "ok",
                    "draft": draft_result,
                    "created_key": body.get("key"),
                    "message": str(body.get("message", "")),
                },
                to=session_id,
            )
        else:
            socketio.emit(
                "template_ai_done",
                {
                    "status": "error",
                    "draft": draft_result,
                    "message": str(body.get("message", "Template creation failed")),
                },
                to=session_id,
            )

    threading.Thread(target=run, daemon=True).start()


@app.route("/api/validate-poem", methods=["POST"])
def api_validate_poem() -> Any:
    """Validate manually edited poem lines against a template.

    Returns:
        JSON Response with pass status, errors and per-line syllable counts.

    Raises:
        400: Invalid request format or unknown template.
        403: CSRF token validation failed.

    """
    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    template_key = str(data.get("template_key", ""))
    lines_raw = data.get("lines")
    if not template_key or not isinstance(lines_raw, list):
        return jsonify({"status": "error", "message": "Invalid poem payload"}), 400
    lines = [str(line) for line in lines_raw]
    from src.prosody.meter_validator import MeterValidator
    from src.prosody.syllable_counter import analyze_line
    from src.templates import get as get_template

    try:
        template_obj = get_template(template_key)
    except KeyError, ValueError:
        return jsonify({"status": "error", "message": "Unknown template"}), 400
    template = template_obj.to_dict()
    try:
        result = MeterValidator().validate(lines, template, template_obj)
        language = str(template.get("language", "zh"))
        syllable_counts = [
            len(analyze_line(line, language)) if line else 0 for line in lines
        ]
    except Exception as e:  # noqa: BLE001 - custom validator runtime error
        return jsonify({"status": "error", "message": str(e)}), 500
    return jsonify(
        {
            "status": "ok",
            "passed": result.passed,
            "errors": result.errors,
            "syllable_counts": syllable_counts,
        }
    )


_HISTORY_DB_PATH: Path | None = None


def set_history_db_path(path: Path) -> None:
    """Override the history database path (mainly for tests).

    Args:
        path: New database file path.

    """
    global _HISTORY_DB_PATH
    _HISTORY_DB_PATH = path


def get_history_db_path() -> Path:
    """Return the history database path (default ~/.stanza_weaver/history.db).

    Returns:
        Database file path.

    """
    global _HISTORY_DB_PATH
    if _HISTORY_DB_PATH is None:
        _HISTORY_DB_PATH = Path.home() / ".stanza_weaver" / "history.db"
    return _HISTORY_DB_PATH


def _init_history_db() -> None:
    """Initialize the history table (idempotent)."""
    import sqlite3

    with _history_db_lock:
        hdb = get_history_db_path()
        hdb.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(hdb))
        try:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT,
                template_name TEXT,
                poem TEXT,
                created_at TEXT DEFAULT (datetime('now','localtime')),
                pinned INTEGER NOT NULL DEFAULT 0,
                centered INTEGER,
                sequence_json TEXT,
                sort_order INTEGER
            )"""
            )
            columns = {row[1] for row in conn.execute("PRAGMA table_info(history)")}
            if "pinned" not in columns:
                try:
                    conn.execute(
                        "ALTER TABLE history ADD COLUMN pinned INTEGER NOT NULL "
                        "DEFAULT 0"
                    )
                except sqlite3.OperationalError as e:
                    if "duplicate column name" not in str(e).lower():
                        raise
            if "centered" not in columns:
                try:
                    conn.execute("ALTER TABLE history ADD COLUMN centered INTEGER")
                except sqlite3.OperationalError as e:
                    if "duplicate column name" not in str(e).lower():
                        raise
            if "sequence_json" not in columns:
                try:
                    conn.execute("ALTER TABLE history ADD COLUMN sequence_json TEXT")
                except sqlite3.OperationalError as e:
                    if "duplicate column name" not in str(e).lower():
                        raise
            if "sort_order" not in columns:
                try:
                    conn.execute("ALTER TABLE history ADD COLUMN sort_order INTEGER")
                except sqlite3.OperationalError as e:
                    if "duplicate column name" not in str(e).lower():
                        raise
                legacy_result = conn.execute(
                    "SELECT id FROM history ORDER BY pinned DESC, id DESC"
                )
                legacy_rows = (
                    legacy_result.fetchall()
                    if hasattr(legacy_result, "fetchall")
                    else list(legacy_result)
                )
                for index, (record_id,) in enumerate(legacy_rows):
                    conn.execute(
                        "UPDATE history SET sort_order = ? WHERE id = ?",
                        (index, record_id),
                    )
            conn.commit()
        finally:
            conn.close()


def _infer_history_centered(template_name: str) -> bool:
    """Infer alignment for legacy history rows saved before centered existed."""
    if not template_name:
        return True
    try:
        import yaml

        from src.templates import list_dicts

        dictionaries = []
        for lang in ("zh", "en"):
            path = _I18N_DIR / f"{lang}.yaml"
            if path.exists():
                with open(path, encoding="utf-8") as handle:
                    dictionaries.append(yaml.safe_load(handle) or {})
        for item in list_dicts():
            key = str(item.get("key", ""))
            names = {str(item.get("name", ""))}
            for data in dictionaries:
                translated = str(
                    (data.get("template_names") or {}).get(key) or item.get("name", "")
                )
                lang_label = str(
                    (data.get("template_modal") or {}).get(
                        "lang_" + str(item.get("language", "")),
                        item.get("language", ""),
                    )
                )
                fmt = str(
                    (data.get("template") or {}).get("name_format", "{name} · {lang}")
                )
                names.update(
                    (
                        translated,
                        fmt.format(name=translated, lang=lang_label),
                        fmt.format(name=item.get("name", ""), lang=lang_label),
                    )
                )
            if template_name in names:
                return bool(item.get("centered", True))
    except Exception:  # noqa: BLE001 - legacy inference must never break history reads
        return True
    return True


@app.route("/api/history", methods=["GET"])
def api_get_history() -> Any:
    """Read history records, optionally filtered by a search query.

    Returns:
        JSON Response, list of history records (pinned first).

    """
    import sqlite3

    try:
        _init_history_db()
        hdb = get_history_db_path()
        query = request.args.get("q", "").strip()
        all_records = request.args.get("all", "") == "1"
        limit_sql = "" if all_records else " LIMIT 50"
        order_sql = (
            "ORDER BY CASE WHEN sort_order IS NULL THEN 1 ELSE 0 END ASC, "
            "sort_order ASC, pinned DESC, id DESC"
        )
        conn = sqlite3.connect(str(hdb))
        try:
            if query:
                escaped = (
                    query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                )
                pattern = f"%{escaped}%"
                rows = conn.execute(
                    "SELECT id, topic, template_name, poem, created_at, pinned, centered, sequence_json "
                    "FROM history WHERE topic LIKE ? ESCAPE '\\' "
                    "OR template_name LIKE ? ESCAPE '\\' "
                    "OR poem LIKE ? ESCAPE '\\' " + order_sql + limit_sql,
                    (pattern, pattern, pattern),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, topic, template_name, poem, created_at, pinned, centered, sequence_json "
                    "FROM history " + order_sql + limit_sql
                ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.error("History read failed: %s", e)
        return jsonify({"status": "error", "message": str(e)}), 500
    return jsonify(
        [
            {
                "id": r[0],
                "topic": r[1],
                "template_name": r[2],
                "poem": r[3],
                "created_at": r[4],
                "pinned": bool(r[5]),
                "centered": (
                    _infer_history_centered(str(r[2] or ""))
                    if r[6] is None
                    else bool(r[6])
                ),
                "sequence": (
                    json.loads(r[7]) if isinstance(r[7], str) and r[7] else None
                ),
            }
            for r in rows
        ]
    )


@app.route("/api/history/pin", methods=["POST"])
def api_pin_history() -> Any:
    """Pin or unpin one history record.

    Returns:
        JSON Response (success or error).

    Raises:
        400: Invalid request format.
        403: CSRF token validation failed.

    """
    import sqlite3

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    try:
        record_id = int(str(data.get("id")))
    except TypeError, ValueError:
        return jsonify({"status": "error", "message": "Invalid record id"}), 400
    pinned_value = data.get("pinned")
    if not isinstance(pinned_value, bool):
        return jsonify({"status": "error", "message": "pinned must be a boolean"}), 400
    pinned = pinned_value
    try:
        _init_history_db()
        conn = sqlite3.connect(str(get_history_db_path()))
        try:
            if pinned:
                row = conn.execute(
                    "SELECT MIN(sort_order) FROM history WHERE sort_order IS NOT NULL"
                ).fetchone()
                minimum = row[0] if row and row[0] is not None else 0
                cursor = conn.execute(
                    "UPDATE history SET pinned = ?, sort_order = ? WHERE id = ?",
                    (1, minimum - 1, record_id),
                )
            else:
                cursor = conn.execute(
                    "UPDATE history SET pinned = ? WHERE id = ?",
                    (0, record_id),
                )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.error("History pin failed: %s", e)
        return jsonify({"status": "error", "message": str(e)}), 500
    if cursor.rowcount == 0:
        return jsonify({"status": "error", "message": "Record not found"}), 404
    return jsonify({"status": "ok", "pinned": pinned})


@app.route("/api/history", methods=["POST"])
def api_save_history() -> Any:
    """Save a history record (called by the frontend after the final draft).

    Returns:
        JSON Response (success or error).

    Raises:
        400: Invalid request format.
        403: CSRF token validation failed.

    """
    import sqlite3

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400

    try:
        _init_history_db()
        hdb = get_history_db_path()
        conn = sqlite3.connect(str(hdb))
        try:
            raw_sequence = data.get("sequence")
            sequence_json = (
                json.dumps(raw_sequence, ensure_ascii=False)
                if isinstance(raw_sequence, list)
                else None
            )
            row = conn.execute(
                "SELECT MIN(sort_order) FROM history WHERE sort_order IS NOT NULL"
            ).fetchone()
            minimum = row[0] if row and row[0] is not None else 0
            cursor = conn.execute(
                "INSERT INTO history (topic, template_name, poem, centered, sequence_json, sort_order) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    str(data.get("topic", "")),
                    str(data.get("template_name", "")),
                    str(data.get("poem", "")),
                    int(bool(data.get("centered", True))),
                    sequence_json,
                    minimum - 1,
                ),
            )
            history_id = int(cursor.lastrowid or 0)
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.error("History save failed: %s", e)
        return jsonify({"status": "error", "message": str(e)}), 500
    logger.info(
        "History record saved: %s (%s)",
        data.get("template_name", ""),
        data.get("topic", ""),
    )
    return jsonify({"status": "ok", "id": history_id})


@app.route("/api/history/update", methods=["POST"])
def api_update_history() -> Any:
    """Update an existing history record after a manual poem edit."""
    import sqlite3

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    try:
        record_id = int(str(data.get("id")))
    except TypeError, ValueError:
        return jsonify({"status": "error", "message": "Invalid record id"}), 400
    try:
        _init_history_db()
        conn = sqlite3.connect(str(get_history_db_path()))
        try:
            cursor = conn.execute(
                "UPDATE history SET poem = ?, centered = ? WHERE id = ?",
                (
                    str(data.get("poem", "")),
                    int(bool(data.get("centered", True))),
                    record_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    if cursor.rowcount == 0:
        return jsonify({"status": "error", "message": "Record not found"}), 404
    return jsonify({"status": "ok", "id": record_id})


@app.route("/api/history/order", methods=["POST"])
def api_reorder_history() -> Any:
    """Persist a new display order for all history records."""
    import sqlite3

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("order"), list):
        return jsonify({"status": "error", "message": "Invalid order format"}), 400
    order: list[int] = []
    for raw in data["order"]:
        if isinstance(raw, bool) or not isinstance(raw, (int, str)):
            return jsonify({"status": "error", "message": "Invalid record id"}), 400
        try:
            order.append(int(raw))
        except TypeError, ValueError:
            return jsonify({"status": "error", "message": "Invalid record id"}), 400
    if len(order) != len(set(order)):
        return jsonify({"status": "error", "message": "Duplicate record id"}), 400
    try:
        _init_history_db()
        conn = sqlite3.connect(str(get_history_db_path()))
        try:
            for index, record_id in enumerate(order):
                cursor = conn.execute(
                    "UPDATE history SET sort_order = ? WHERE id = ?",
                    (index, record_id),
                )
                if cursor.rowcount == 0:
                    conn.rollback()
                    return jsonify(
                        {"status": "error", "message": "Record not found"}
                    ), 404
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    return jsonify({"status": "ok", "order": order})


@app.route("/api/history/delete", methods=["POST"])
def api_delete_history() -> Any:
    """Delete one history record."""
    import sqlite3

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "Invalid request format"}), 400
    try:
        record_id = int(str(data.get("id")))
    except TypeError, ValueError:
        return jsonify({"status": "error", "message": "Invalid record id"}), 400
    try:
        _init_history_db()
        conn = sqlite3.connect(str(get_history_db_path()))
        try:
            cursor = conn.execute("DELETE FROM history WHERE id = ?", (record_id,))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    if cursor.rowcount == 0:
        return jsonify({"status": "error", "message": "Record not found"}), 404
    return jsonify({"status": "ok", "id": record_id})


@app.route("/api/history/clear", methods=["POST"])
def api_clear_history() -> Any:
    """Delete every history record."""
    import sqlite3

    if not _require_csrf():
        return jsonify({"status": "error", "message": "Missing security token"}), 403
    try:
        _init_history_db()
        conn = sqlite3.connect(str(get_history_db_path()))
        try:
            cursor = conn.execute("DELETE FROM history")
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error as e:
        return jsonify({"status": "error", "message": str(e)}), 500
    return jsonify({"status": "ok", "deleted": int(cursor.rowcount or 0)})


def start_server() -> None:
    """Start the SocketIO service.

    The listen address/port can be overridden with the STANZAWEAVER_HOST /
    STANZAWEAVER_PORT environment variables (for Docker deployments set
    STANZAWEAVER_HOST=0.0.0.0 together with port mapping).
    """
    host = os.environ.get("STANZAWEAVER_HOST", "127.0.0.1")
    try:
        port = int(os.environ.get("STANZAWEAVER_PORT", "5000"))
    except ValueError:
        port = 5000
    logger.info("[StanzaWeaver] Server started at http://%s:%s", host, port)
    _start_background_threads()
    socketio.run(app, host=host, port=port, allow_unsafe_werkzeug=True)


def _exit_desktop() -> None:
    """Terminate the desktop process after its window closes.

    Flask-SocketIO and the WebView2 runtime may keep non-daemon threads or
    child processes alive after ``webview.start()`` returns. A desktop app must
    leave no background process behind, so exit the process explicitly.
    """
    os._exit(0)


def _register_close_handler(window: Any) -> None:
    """Register an immediate process exit when the desktop window closes.

    Args:
        window: pywebview window object (or a test fake).
    """
    events = getattr(window, "events", None)
    if events is None:
        return
    events.closed += _exit_desktop


def main() -> None:
    """Entry point: prefer the pywebview window, else a plain HTTP service.

    If desktop-window initialization fails (e.g. no display environment or
    missing GUI libraries), fall back to the HTTP service automatically so
    headless environments such as Docker keep working.

    Returns:
        None.

    """
    try:
        import webview
    except ImportError:
        start_server()
        return

    settings = getattr(webview, "settings", None)
    if settings is not None:
        # pywebview cancels anchor/blob downloads unless this existing setting is enabled.
        settings["ALLOW_DOWNLOADS"] = True

    host = os.environ.get("STANZAWEAVER_HOST", "127.0.0.1").strip()
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    try:
        port = int(os.environ.get("STANZAWEAVER_PORT", "5000"))
    except ValueError:
        port = 5000
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    url = f"http://{url_host}:{port}"
    t = threading.Thread(target=start_server, daemon=True)
    t.start()
    try:
        window = webview.create_window(
            "StanzaWeaver",
            url,
            width=900,
            height=700,
            min_size=(700, 500),
        )
        _register_close_handler(window)
        webview.start()
        _exit_desktop()
    except Exception as e:  # noqa: BLE001 - GUI-init fallback: use HTTP
        logger.warning(
            "GUI initialization failed; opening the web UI in the default browser: %s",
            e,
        )
        with suppress(Exception):
            webbrowser.open(url)
        t.join()


if __name__ == "__main__":
    main()
