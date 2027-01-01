# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression checks for frontend error handling in the inline application script."""

import hashlib
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
HTML = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")


def _section(start: str, end: str) -> str:
    """Return the text between two markers."""
    begin = HTML.index(start)
    finish = HTML.index(end, begin)
    return HTML[begin:finish]


def test_config_save_checks_api_status() -> None:
    """A JSON error from /api/config must not be treated as a successful save."""
    section = _section("function saveConfig()", "function copyPoem()")
    assert 'resp.status !== "ok"' in section
    assert 'showToast(t("toast.error_default"), "error")' in section


def test_config_load_handles_failure() -> None:
    """Opening settings must close and show an error when config loading fails."""
    section = _section("function openConfig()", "function closeConfig()")
    assert ".catch(function (err)" in section
    assert "showToast(" in section
    assert 't("toast.error_default")' in section


def test_manual_edit_waits_for_server_confirmation() -> None:
    """The editor is closed only after manual_edit_saved, not before validation."""
    save = _section("function savePoemEdit()", "function handleManualEditSaved(")
    assert 'socket.emit("manual_edit"' in save
    assert "closePoemEditor()" not in save
    assert "renderPoemContent(" not in save
    saved = _section("function handleManualEditSaved(", "function openHistory()")
    assert "closePoemEditor()" in saved


def test_manual_edit_error_is_visible() -> None:
    """Server-side edit validation errors reopen the editor and show a toast."""
    section = _section('socket.on("manual_edit_error"', 'socket.on("done"')
    assert '.classList.remove("hidden")' in section
    assert 'showToast(t("editor.invalid"), "error")' in section


def test_paused_and_edited_poems_use_template_centering() -> None:
    """Paused/manual-edit rendering must not hardcode centered=true."""
    paused = _section("function handlePaused(", "function openPoemEditor()")
    saved = _section("function handleManualEditSaved(", "function openHistory()")
    assert "data.centered !== false" in paused
    assert "data.centered !== false" in saved


def test_history_pin_reports_api_error() -> None:
    """Pin/unpin failures must not be silently ignored."""
    section = _section("function pinHistory(", "function exportHistoryImage(")
    assert 'resp.status === "ok"' in section
    assert "showToast(" in section


def test_tool_status_renders_model_names_as_plain_text() -> None:
    """Unknown model tool names stay text and known labels remain localized."""
    section = _section("if (data.last_tool) {", "data.current_detail_step === 3 &&")
    assert "innerHTML" not in section
    assert 'document.createElement("span")' in section
    assert 'label.className = "tool-label"' in section
    assert "label.textContent = String(toolLabel)" in section
    assert "result.textContent = String(data.last_tool_result)" in section
    assert "Object.prototype.hasOwnProperty.call(" in section
    for key in ("search_words", "modify", "submit", "_thinking"):
        assert f"{key}: t(" in section


def test_custom_template_syllable_inputs_are_capped() -> None:
    """Frontend syllable inputs share the backend's 100-syllable upper bound."""
    assert "var MAX_TPL_SYLLABLES = 100;" in HTML
    clamp = _section("function clampSylCount(", "function clampKindCount()")
    assert "return Math.min(n, MAX_TPL_SYLLABLES);" in clamp
    raw = _section("function parseSylCountsRaw()", "function currentSylCounts(")
    assert "return clampSylCount(s.trim());" in raw
    converted = _section(
        "function applyConvertedSpec(", "function applyTemplateConversion("
    )
    assert "return clampSylCount(count);" in converted
    draft = _section("function applyDraftToForm(", "function openTemplateModal(")
    assert "return clampSylCount(count);" in draft


def test_export_image_reports_blob_failure() -> None:
    """Canvas toBlob returning null should surface an error toast."""
    section = _section("function exportHistoryImage(", "let manualEditTimer")
    assert "if (!blob)" in section
    assert 'showToast(t("toast.error_default"), "error")' in section
    assert "html2canvas(clone" in section
    assert (
        "renderPoemContent(display, title, poemText, lines, centered, true)" in section
    )
    assert "historyItemCentered(item)" in section
    assert 'typeof item.centered === "boolean"' in HTML
    assert "centered: data.centered !== false," in HTML
    assert "sourceSection.cloneNode(true)" in section
    assert "ctx.fillText" not in section
    assert "clone.remove()" in section
    assert 'clone.classList.add("poem-export-capture")' in section
    styles = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    assert ".poem-export-capture .section-header-row" in styles


def test_update_modal_uses_one_self_update_button() -> None:
    """The available-update action triggers self-update instead of opening a tab."""
    modal = _section('<div id="update-modal"', '<div id="template-modal"')
    assert 'data-i18n="update.install"' in modal
    assert "update.release_page" not in modal
    assert "update.download" not in modal

    update_js = _section(
        "function renderUpdateInfo(data, keepConfirmation)", "function checkUpdates("
    )
    assert "window.open" not in update_js
    assert "release_page" not in update_js
    assert '"/api/update/install"' in update_js
    assert 'fetch("/api/update/install/status"' in update_js
    assert '"/api/update/install/confirm"' in update_js
    assert '"/api/update/install/cancel"' in HTML
    assert '"/api/update/check?refresh=1"' in HTML
    assert "hydrateUpdateState" in update_js
    assert 'data.status === "needs_confirmation"' in update_js
    assert "fetch(endpoint" in update_js
    assert 'fetch("/api/update/result"' in update_js
    assert "needs_confirmation" in update_js
    assert "update.continue_unsigned" in update_js
    assert "update.unsigned_warning" in update_js
    assert "function startUpdate()" in update_js
    assert "checkUpdateResult();" in HTML
    assert 'data-i18n="update.install"' in HTML


def test_update_translations_include_self_update_states() -> None:
    """Both UI languages provide all self-update status strings."""
    root = Path(__file__).resolve().parents[2]
    for lang in ("en", "zh"):
        data = yaml.safe_load(
            (root / "i18n" / f"{lang}.yaml").read_text(encoding="utf-8")
        )
        for key in (
            "install",
            "updating",
            "downloading",
            "installing",
            "restarting",
            "applied",
            "failed",
            "unavailable",
            "continue_unsigned",
            "unsigned_warning",
        ):
            assert data["update"][key]


def test_source_mode_shows_update_button_with_disabled_update_actions() -> None:
    """Source mode keeps the update entry point but disables software updates."""
    button = re.search(r'id="btn-update"\s+class="([^"]+)"', HTML)
    assert button
    assert "hidden" not in button.group(1)
    assert "var UPDATE_SUPPORTED = false;" in HTML
    init_update = _section("function initUpdateUI()", "function openConfig()")
    assert "UPDATE_SUPPORTED = !!info.update_supported;" in init_update
    assert (
        'document.getElementById("btn-update").classList.remove("hidden");'
        in init_update
    )
    assert "if (UPDATE_SUPPORTED) checkUpdates(true);" in init_update
    assert "checkLexiconUpdates(false);" in init_update

    checks = _section("function checkUpdates(silent)", "function initUpdateUI()")
    assert "if (!UPDATE_SUPPORTED) {" in checks
    start = _section("function startUpdate()", "function checkUpdateResult()")
    assert "if (!UPDATE_SUPPORTED) {" in start
    opening = _section("function openUpdateModal()", "function closeUpdateModal()")
    assert "if (!UPDATE_SUPPORTED) {" in opening
    assert 'setUpdateStatus(t("update.disabled"), false);' in opening
    assert "updateCheck.disabled = !UPDATE_SUPPORTED;" in HTML
    assert "|| !UPDATE_SUPPORTED;" in HTML
    styles = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    assert ".btn-secondary:disabled" in styles
    assert ".btn-primary:disabled" in styles


def test_socket_io_authenticates_with_csrf_token() -> None:
    """The browser Socket.IO handshake includes the page CSRF token."""
    html = (
        Path(__file__)
        .resolve()
        .parents[2]
        .joinpath("templates", "index.html")
        .read_text(encoding="utf-8")
    )
    token_at = html.index('const CSRF_TOKEN = "{{ csrf_token }}";')
    socket_at = html.index("const socket = io({")
    assert token_at < socket_at
    assert "auth: { csrf_token: CSRF_TOKEN }" in html[socket_at:]
    assert 'socket.on("connect_error"' in html
    for lang in ("en", "zh"):
        data = yaml.safe_load(
            Path(__file__)
            .resolve()
            .parents[2]
            .joinpath("i18n", f"{lang}.yaml")
            .read_text(encoding="utf-8")
        )
        assert data["socket_connect_error"]


def test_frontend_google_fonts_are_local_and_domestic_cdns_remain() -> None:
    """Blocked Google Fonts are local; other working CDNs stay remote."""
    assert "https://fonts.googleapis.com" not in HTML
    assert "https://fonts.gstatic.com" not in HTML
    assert '<link rel="stylesheet" href="/static/fonts.css" />' in HTML
    assert "https://cdn.socket.io/4.7.5/socket.io.min.js" in HTML
    assert (
        "https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/codemirror.min.js"
        in HTML
    )
    assert (
        "https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/codemirror.min.css"
        in HTML
    )
    assert (
        "https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16/mode/python/python.min.js"
        in HTML
    )
    assert (
        "https://cdnjs.cloudflare.com/ajax/libs/html2canvas/1.4.1/html2canvas.min.js"
        not in HTML
    )
    for name in (
        "socket.io.min.js",
        "codemirror.min.js",
        "codemirror.min.css",
        "python.min.js",
    ):
        assert f"/static/vendor/{name}" not in HTML
        assert not (ROOT / "static" / "vendor" / name).exists()
    # Only the offline-required html2canvas copy is vendored.
    assert sorted(path.name for path in (ROOT / "static" / "vendor").iterdir()) == [
        "html2canvas"
    ]

    fonts_css = (ROOT / "static" / "fonts.css").read_text(encoding="utf-8")
    assert (
        "fonts.googleapis.com" not in fonts_css and "fonts.gstatic.com" not in fonts_css
    )
    for family in ("Alex Brush", "JetBrains Mono", "Noto Serif SC"):
        assert f"font-family: '{family}';" in fonts_css
    urls = re.findall(r"url\('([^']+)'\)", fonts_css)
    assert urls
    for url in urls:
        assert url.startswith("/static/fonts/")
        assert (ROOT / url.lstrip("/")).is_file()
    for slug, holder in (
        ("alex-brush", "Alex Brush Project Authors"),
        ("jetbrains-mono", "JetBrains Mono Project Authors"),
        ("noto-serif-sc", "Google Inc"),
    ):
        license_text = (ROOT / "static" / "fonts" / slug / "OFL.txt").read_text(
            encoding="utf-8"
        )
        assert holder in license_text


def test_html2canvas_is_vendored_with_license() -> None:
    """Image export uses a pinned local html2canvas 1.4.1 with license metadata."""
    assert (
        '<script src="/static/vendor/html2canvas/html2canvas.min.js"></script>' in HTML
    )
    assert "cdnjs.cloudflare.com/ajax/libs/html2canvas" not in HTML
    vendor = ROOT / "static" / "vendor" / "html2canvas"
    script = (vendor / "html2canvas.min.js").read_bytes()
    assert b"html2canvas 1.4.1" in script[:200]
    assert b"Released under MIT License" in script[:200]
    normalized = script.replace(b"\r\n", b"\n")
    assert (
        hashlib.sha256(normalized).hexdigest()
        == "e87e550794322e574a1fda0c1549a3c70dae5a93d9113417a429016838eab8cb"
    )
    license_text = (vendor / "LICENSE").read_text(encoding="utf-8")
    assert "Copyright (c) 2012 Niklas von Hertzen" in license_text
    assert "Permission is hereby granted" in license_text
    reuse = (ROOT / "REUSE.toml").read_text(encoding="utf-8")
    assert 'path = ["static/vendor/html2canvas/**"]' in reuse


def test_context_capacity_is_configurable_in_settings() -> None:
    """The settings modal loads and saves context_capacity."""
    modal = _section('<div id="config-modal"', '<div id="update-modal"')
    assert 'id="cfg-context-capacity"' in modal
    load = _section("function openConfig()", "function closeConfig()")
    assert "cfg-context-capacity" in load
    save = _section("function saveConfig()", "function copyPoem()")
    assert "context_capacity" in save
    assert "cfg-context-capacity" in save
    for lang in ("en", "zh"):
        data = yaml.safe_load(
            Path(__file__)
            .resolve()
            .parents[2]
            .joinpath("i18n", f"{lang}.yaml")
            .read_text(encoding="utf-8")
        )
        assert data["config_modal"]["context_capacity"]
        assert data["config_modal"]["context_capacity_hint"]


def test_pause_controls_are_hidden_for_sequences() -> None:
    """Sequence mode never exposes the single-poem Pause button."""
    assert "isSequenceGenerating = true" in HTML
    assert "isSequenceGenerating = false" in HTML
    assert "!isGenerating || isSequenceGenerating" in HTML


def test_pause_transition_prevents_duplicate_resume_and_pause_submits() -> None:
    """Pause/Resume disables the button until the server confirms the transition."""
    assert "pauseTransitioning" in HTML
    assert (
        "if (!isGenerating || pauseTransitioning || isSequenceGenerating) return;"
        in HTML
    )
    assert "pause.disabled = pauseTransitioning || busy;" in HTML


def test_refine_snapshots_use_template_centering_and_manual_status() -> None:
    """Round rendering uses the active generation template, not a wrong source."""
    assert "function templateCentered(" in HTML
    assert "templateCentered(getSelectedTemplate())" not in HTML
    assert "templateCentered(activeTemplateKey())" in HTML
    assert 'round.status === "manual"\n            ? "success"' in HTML
    assert '? t("steps.manual_edit_label")\n            : round.content' in HTML


def test_unsigned_prompt_keeps_confirmation_state_across_modal_render() -> None:
    """Reopening the update modal cannot clear an active unsigned confirmation."""
    assert "function renderUpdateInfo(data, keepConfirmation)" in HTML
    assert "if (!keepConfirmation) UPDATE_NEEDS_CONFIRM = false;" in HTML
    assert "renderUpdateInfo(UPDATE_INFO, true)" in HTML
    updates = _section("function checkUpdates(silent)", "function initUpdateUI()")
    assert "if (UPDATE_NEEDS_CONFIRM || UPDATE_POLLING) return;" in updates


def test_cancel_before_reinstall_is_serialized() -> None:
    """A new install waits for an in-flight cancellation of the old payload."""
    assert "var UPDATE_CANCEL_PROMISE = null;" in HTML
    start = _section("function startUpdate()", "function checkUpdateResult()")
    assert "if (UPDATE_CANCEL_PROMISE) {" in start
    assert "UPDATE_CANCEL_PROMISE.then(function () {" in start
    close = _section("function closeUpdateModal()", "var UPDATE_POLLING")
    assert "UPDATE_CANCEL_PROMISE = fetch(" in close


def test_update_modal_backdrop_uses_cancel_aware_close() -> None:
    """The generic backdrop handler routes update-modal closes via cancel logic."""
    generic = _section(
        'document.addEventListener("click", function (e) {',
        "function escapeHtml(str)",
    )
    assert (
        'if (e.target.id === "update-modal") {\n            closeUpdateModal();'
        in generic
    )


def test_reopening_update_modal_during_install_preserves_progress() -> None:
    """Opening while polling does not overwrite status or re-enable install."""
    opening = _section("function openUpdateModal()", "function closeUpdateModal()")
    assert "if (UPDATE_POLLING) {" in opening
    assert "setUpdateButtonEnabled(false);" in opening
    assert (
        "if (UPDATE_POLLING) {\n          setUpdateButtonEnabled(false);\n          return;\n        }"
        in opening
    )


def test_early_llm_status_and_socket_errors_wait_for_translations() -> None:
    """Pre-i18n status and socket errors are replayed once translations load."""
    assert "var I18N_READY = false;" in HTML
    assert "var PENDING_CONNECT_ERROR = false;" in HTML
    assert "var PENDING_LLM_STATUS = null;" in HTML
    assert "if (!I18N_READY) {\n          PENDING_CONNECT_ERROR = true;" in HTML
    assert "if (PENDING_LLM_STATUS) {" in HTML
    status = _section("function updateLLMStatus(data)", "function manualPing()")
    assert "if (!I18N_READY) {\n          PENDING_LLM_STATUS = data;" in status


def test_reopening_settings_resets_password_fields_to_hidden() -> None:
    """Previously toggled API keys return to password inputs on each open."""
    opening = _section("function openConfig()", "function closeConfig()")
    assert 'querySelectorAll("#config-modal .password-field input")' in opening
    assert 'input.type = "password";' in opening
    assert "syncPasswordToggle(button, input, true);" in opening


def test_history_uses_topic_and_template_captured_at_generation_start() -> None:
    """Editing inputs mid-run must not change the saved history metadata."""
    assert 'let REQUEST_TOPIC = "";' in HTML
    assert 'let REQUEST_TEMPLATE_NAME = "";' in HTML
    start = _section("function startGenerate()", "function applyMode()")
    assert "REQUEST_TOPIC = topic;" in start
    assert "REQUEST_TEMPLATE_NAME =" in start
    done = _section("function handleDone(data)", "var APP_VERSION")
    assert "const topic = REQUEST_TOPIC;" in done
    assert 'document.getElementById("topic").value' not in done
    sequence_done = _section(
        "function handleSequenceDone(data)", "function handleError"
    )
    assert "const topic = REQUEST_TOPIC;" in sequence_done


def test_context_capacity_is_validated_before_saving() -> None:
    """Settings rejects non-integers/out-of-range capacity instead of defaulting."""
    save = _section("function saveConfig()", "function copyPoem()")
    assert "/^\\d+$/.test(capacityText)" in save
    assert "contextCapacity < 20" in save
    assert "contextCapacity > 5000" in save
    assert "context_capacity: contextCapacity," in save
    assert "parseInt(" not in save.split("context_capacity:", 1)[1]
    for lang in ("en", "zh"):
        data = yaml.safe_load(
            Path(__file__)
            .resolve()
            .parents[2]
            .joinpath("i18n", f"{lang}.yaml")
            .read_text(encoding="utf-8")
        )
        assert data["toast"]["context_capacity_invalid"]


def test_reopening_or_switching_template_editor_keeps_custom_code() -> None:
    """Reopening the editor or loading metadata must not clear typed code."""
    refresh = _section("function refreshTplEditor()", "function createTemplate()")
    assert 'cmEditor.setValue("")' not in refresh
    assert 'cmEditor.setOption("placeholder", templateCodeHint(lang));' in refresh
    create = _section("function createTemplate()", "</script>")
    assert (
        'if (resp.status === "ok") {\n              if (cmEditor) cmEditor.setValue("");'
        in create
    )


def test_conversion_report_only_claims_constraints_when_present() -> None:
    """The source conversion preview detects actual constraint values."""
    report = _section(
        "function renderSourceConvertReport(item)",
        "function handleBaseTemplateChange()",
    )
    assert "var entries = collectSourceValues(item);" in report
    assert 'if (entries.length) carried.push("constraints");' in report
    assert 'var carried = ["constraints"];' not in report


def test_frontend_low_priority_robustness_and_localization() -> None:
    """Guards double submits, bounds sequence count, and localizes labels."""
    create = _section("function createTemplate()", "</script>")
    assert "if (TEMPLATE_CREATE_PENDING) return;" in create
    assert "TEMPLATE_CREATE_PENDING = true;" in create
    assert ".finally(function () {" in create
    ping = _section("function manualPing()", "function startGenerate()")
    assert ".catch(function () {" in ping
    count = _section(
        "function clampSequenceCount()", "function rebuildSequenceMeters()"
    )
    assert "Math.min(20, Math.max(1, count))" in count
    for key in ("base_url", "api_key", "model"):
        assert f'data-i18n="config_modal.{key}"' in HTML
    assert 'data-i18n="config_modal.base_url"' in HTML
    assert 't("template_modal.convert_list_separator")' in HTML
    assert 't("template_modal.convert_dropped_separator")' in HTML
    assert "formatPoemBookTitle(" in HTML
    for lang in ("en", "zh"):
        data = yaml.safe_load(
            Path(__file__)
            .resolve()
            .parents[2]
            .joinpath("i18n", f"{lang}.yaml")
            .read_text(encoding="utf-8")
        )
        assert data["sequence"]["title_format"]
        assert data["template_modal"]["convert_list_separator"]
        for key in ("base_url", "api_key", "model"):
            assert data["config_modal"][key]


def test_lexicon_update_prompt_is_wired_below_update_button_and_modal() -> None:
    """Bundled lexicon checks render a header badge and modal update panel."""
    assert 'id="lexicon-update-badge"' in HTML
    assert 'id="update-lexicon-panel"' in HTML
    assert 'id="btn-update-lexicon"' in HTML
    assert 'addEventListener("click", startLexiconUpdate)' in HTML
    assert 'fetch("/api/lexicon/update", {' in HTML
    assert '"/api/lexicon/update/status"' in HTML
    assert '"?refresh=1"' in HTML
    assert "checkLexiconUpdates(false);" in HTML
    assert "checkLexiconUpdates(true);" in HTML
    init_update = _section("function initUpdateUI()", "function openConfig()")
    assert (
        "              if (UPDATE_SUPPORTED) checkUpdates(true);\n"
        "              checkLexiconUpdates(false);" in init_update
    )
    assert 'id="import-overlay"' not in HTML
    assert "pollImportStatus" in HTML
    assert "VOCAB_BUSY = true" in HTML
    assert "LEXICON_UPDATING = false" in HTML
    assert "gen.disabled = llmDisabled || isGenerating || busy;" in HTML
    assert (
        'document.getElementById("btn-feedback").disabled = llmDisabled || busy;'
        in HTML
    )
    assert 'document.getElementById("btn-accept").disabled = busy;' in HTML
    assert 'document.getElementById("btn-reject").disabled = busy;' in HTML
    assert "data.updating || data.checking" in HTML
    assert "scheduleLexiconPoll(100)" in HTML
    assert "UPDATE_POLLING || VOCAB_BUSY || LEXICON_UPDATING || !UPDATE_SUPPORTED;" in (
        HTML
    )
    assert "!enabled || !UPDATE_SUPPORTED || VOCAB_BUSY || LEXICON_UPDATING;" in HTML
    assert "if (VOCAB_BUSY || LEXICON_UPDATING) {" in HTML
    assert "UPDATE_POLLING || UPDATE_NEEDS_CONFIRM" in HTML
    styles = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    assert ".lexicon-update-badge" in styles
    assert "top: calc(100% + 4px);" in styles
    assert ".update-lexicon-panel" in styles
    assert ".import-overlay" not in styles
    assert ".btn-accept:disabled" in styles
    for lang in ("en", "zh"):
        data = yaml.safe_load(
            (ROOT / "i18n" / f"{lang}.yaml").read_text(encoding="utf-8")
        )
        for key in (
            "lexicon_badge",
            "lexicon_available",
            "lexicon_updating",
            "lexicon_update",
            "lexicon_done",
            "lexicon_failed",
            "lexicon_update_blocked",
        ):
            assert data["update"][key]


def test_history_management_modal_and_drag_handlers_are_wired() -> None:
    """History management reuses drag rows and exposes delete/clear actions."""
    assert 'id="btn-history-manage"' in HTML
    assert 'id="history-manage-modal"' in HTML
    assert 'id="history-manage-list"' in HTML
    assert 'id="btn-clear-history"' in HTML
    assert "function openHistoryManage()" in HTML
    assert "function persistHistoryOrder()" in HTML
    assert "function deleteHistoryRecord(item)" in HTML
    assert "function clearHistory()" in HTML
    assert '"/api/history?all=1"' in HTML
    assert '"/api/history/order"' in HTML
    assert '"/api/history/delete"' in HTML
    assert '"/api/history/clear"' in HTML
    assert "historyManageDraggingId" in HTML
    for lang in ("en", "zh"):
        data = yaml.safe_load(
            (ROOT / "i18n" / f"{lang}.yaml").read_text(encoding="utf-8")
        )
        assert data["history_modal"]["manage"]
        for key in (
            "title",
            "clear",
            "clear_confirm",
            "delete_confirm",
            "order_saved",
            "order_failed",
        ):
            assert data["history_manage"][key]
