# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Behavior tests for frontend DOM state, export cleanup, and CSS cascade."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "tests" / "js" / "frontend_harness.mjs"
STYLES = ROOT / "static" / "style.css"


@pytest.mark.parametrize(
    "case",
    [
        "export",
        "edit_button",
        "template_selection",
        "lexicon_init",
        "source_update_controls",
        "lexicon_update_waits",
        "history_management",
    ],
)
def test_frontend_behavior_in_minimal_dom_harness(case: str) -> None:
    """Execute the inline scripts and assert real DOM behavior for key flows."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to execute frontend behavior tests")
    result = subprocess.run(
        [node, str(HARNESS), case],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"ok {case}" in result.stdout


def _css_rules(text: str) -> list[tuple[str, dict[str, str]]]:
    """Parse top-level non-at-rule CSS into selector/declaration pairs."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    rules: list[tuple[str, dict[str, str]]] = []
    i = 0
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        if text[i] == "@":
            while i < len(text) and text[i] not in "{;":
                i += 1
            if i < len(text) and text[i] == ";":
                i += 1
                continue
            depth = 0
            while i < len(text):
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                i += 1
            continue
        start = i
        while i < len(text) and text[i] != "{":
            i += 1
        if i >= len(text):
            break
        selectors = [part.strip() for part in text[start:i].split(",")]
        i += 1
        body_start = i
        depth = 1
        while i < len(text) and depth:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        declarations: dict[str, str] = {}
        for declaration in text[body_start : i - 1].split(";"):
            if ":" not in declaration:
                continue
            name, value = declaration.split(":", 1)
            declarations[name.strip().lower()] = value.strip()
        for selector in selectors:
            if selector:
                rules.append((selector, declarations))
    return rules


def _part_matches(part: str, classes: set[str]) -> bool:
    tokens = re.findall(r"[.#]?[A-Za-z0-9_-]+", part)
    if not tokens:
        return False
    for token in tokens:
        if token.startswith(".") and token[1:] not in classes:
            return False
        if not token.startswith("."):
            return False
    return True


def _selector_applies(
    selector: str, classes: set[str], ancestors: set[str] | None
) -> bool:
    parts = selector.split()
    if not parts or any(any(ch in part for ch in "[:>+~#") for part in parts):
        return False
    if not _part_matches(parts[-1], classes):
        return False
    if len(parts) == 1:
        return True
    return (
        len(parts) == 2 and ancestors is not None and _part_matches(parts[0], ancestors)
    )


def _specificity(selector: str) -> tuple[int, int, int]:
    ids = selector.count("#")
    classes = len(re.findall(r"\.[A-Za-z0-9_-]+", selector))
    tags = len(re.findall(r"(?<![.#A-Za-z0-9_-])[A-Za-z][A-Za-z0-9_-]*", selector))
    return ids, classes, tags


def _computed_style(
    rules: list[tuple[str, dict[str, str]]],
    prop: str,
    classes: set[str],
    ancestors: set[str] | None = None,
) -> str | None:
    """Resolve one property by !important, specificity, then source order."""
    winner: tuple[bool, tuple[int, int, int], int, str] | None = None
    for order, (selector, declarations) in enumerate(rules):
        if prop not in declarations or not _selector_applies(
            selector, classes, ancestors
        ):
            continue
        raw = declarations[prop]
        important = "!important" in raw
        value = raw.replace("!important", "").strip()
        candidate = (important, _specificity(selector), order, value)
        if winner is None or candidate[:3] > winner[:3]:
            winner = candidate
    return winner[3] if winner is not None else None


def test_stream_text_left_alignment_wins_css_cascade() -> None:
    """The more specific stream-text.poem-left rule resolves to left."""
    rules = _css_rules(STYLES.read_text(encoding="utf-8"))
    assert _computed_style(rules, "text-align", {"stream-text"}) == "center"
    assert _computed_style(rules, "text-align", {"stream-text", "poem-left"}) == "left"
    assert _computed_style(rules, "text-align", {"poem-formatted"}) == "center"
    assert (
        _computed_style(rules, "text-align", {"poem-formatted", "poem-left"}) == "left"
    )


def test_export_capture_hides_section_header_in_css_cascade() -> None:
    """The export-capture descendant selector overrides the default flex row."""
    rules = _css_rules(STYLES.read_text(encoding="utf-8"))
    assert _computed_style(rules, "display", {"section-header-row"}) == "flex"
    assert (
        _computed_style(
            rules,
            "display",
            {"section-header-row"},
            {"poem-export-capture"},
        )
        == "none"
    )
