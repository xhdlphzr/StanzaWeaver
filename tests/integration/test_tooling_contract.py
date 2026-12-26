# Copyright (c) 2026 xhdlphzr
# SPDX-License-Identifier: MIT

"""Regression checks for CI permissions, scripts and release docs."""

from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_ci_pytest_job_has_read_only_permissions() -> None:
    """CI jobs must not inherit write permissions for untrusted PR code."""
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    top = workflow.split("jobs:", 1)[0]
    assert "permissions:\n  contents: read" in top
    ci_job = workflow.split("  ci:", 1)[1].split("  build:", 1)[0]
    assert "permissions:\n      contents: read" in ci_job
    build_job = workflow.split("  build:", 1)[1]
    assert "contents: write" in build_job
    assert "id-token: write" in build_job
    assert "attestations: write" in build_job


def test_ci_actions_and_runners_are_pinned() -> None:
    """Action uses are pinned to commit SHAs and runners avoid -latest."""
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    uses = [
        line.split("uses:", 1)[1].strip()
        for line in workflow.splitlines()
        if "uses:" in line and "actions/" in line
    ]
    assert uses
    for value in uses:
        ref = value.split("@", 1)[1].split()[0]
        assert len(ref) == 40 and all(c in "0123456789abcdef" for c in ref)
    assert "-latest" not in workflow.split("strategy:", 1)[1].split("steps:", 1)[0]


def test_shell_scripts_are_executable_and_docker_args_are_valid() -> None:
    """Bash scripts start with a shebang and Docker never combines --rm/restart."""
    for name in ("build.sh", "run.sh"):
        path = ROOT / "scripts" / name
        content = path.read_text(encoding="utf-8")
        assert content.startswith("#!/usr/bin/env bash\n")
        if sys.platform != "win32":
            assert path.stat().st_mode & 0o111
    run_sh = (ROOT / "scripts/run.sh").read_text(encoding="utf-8")
    assert 'RUN_ARGS=(run --name "$NAME" -p "${PORT}:5000")' in run_sh
    assert "RUN_ARGS+=(--restart unless-stopped)" in run_sh
    run_ps1 = (ROOT / "scripts/run.ps1").read_text(encoding="utf-8")
    assert '$runArgs = @("run", "--name", $Name, "-p", "${Port}:5000")' in run_ps1
    assert '$runArgs += "--restart", "unless-stopped"' in run_ps1


def test_docs_do_not_reference_removed_scripts_or_notary_zip() -> None:
    """README and release docs match the actual scripts and notarization flow."""
    for name in ("README.md", "docs/README.zh.md"):
        content = (ROOT / name).read_text(encoding="utf-8")
        assert "build.bat" not in content and "run.bat" not in content
        assert "all support `-h`" not in content and "均支持 `-h`" not in content
    for name in ("RELEASING.md", "docs/RELEASING.zh.md"):
        content = (ROOT / name).read_text(encoding="utf-8")
        assert "notarize.zip" not in content
        assert "notarytool" in content


def test_pyinstaller_passes_version_metadata() -> None:
    """Windows EXE and macOS BUNDLE receive generated version metadata."""
    spec = (ROOT / "StanzaWeaver.spec").read_text(encoding="utf-8")
    assert "version=str(_win_version_file) if sys.platform == 'win32' else None" in spec
    assert "version=_version" in spec.split("BUNDLE(", 1)[1]
    assert "StringStruct('FileVersion', '{_version}')" in spec
    assert "StringStruct('ProductVersion', '{_version}')" in spec


def test_msi_product_version_is_monotonic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MSI three-field versions order rcN < final < next patch/minor."""
    spec = importlib.util.spec_from_file_location(
        "build_msi_test_module", ROOT / "scripts" / "build_msi.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cases = {
        "6.6.0.dev1": "6.6.1",
        "6.6.0a1": "6.6.101",
        "6.6.0b2": "6.6.202",
        "6.6.0rc1": "6.6.301",
        "6.6.0rc2": "6.6.302",
        "6.6.0rc3": "6.6.303",
        "6.6.0": "6.6.999",
        "6.6.1rc1": "6.6.1301",
        "6.6.1": "6.6.1999",
        "6.7.0rc1": "6.7.301",
    }
    for raw, expected in cases.items():
        monkeypatch.setattr(module, "version", lambda raw=raw: raw)
        assert module.msi_version() == expected
    monkeypatch.setattr(module, "version", lambda: "6.6.0.post1")
    with pytest.raises(ValueError, match="Post releases"):
        module.msi_version()
    for raw in ("6.6.65", "6.6.0rc100", "6.6.0.dev100", "6.6.0rc1.dev1"):
        monkeypatch.setattr(module, "version", lambda raw=raw: raw)
        with pytest.raises(ValueError):
            module.msi_version()


def test_uninstaller_is_linux_only_in_release_workflow() -> None:
    """Windows/macOS releases do not build, bundle, or sign a custom uninstaller."""
    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    build_step = workflow.split("- name: Build uninstaller\n", 1)[1]
    assert "if: runner.os == 'Linux'" in build_step.split("run:", 1)[0]
    install_step = workflow.split(
        "- name: Install Linux uninstaller and create install marker", 1
    )[1].split("# ---------- Optional", 1)[0]
    assert "StanzaWeaver-Uninstaller.exe" not in install_step
    assert (
        "StanzaWeaver.app/Contents/MacOS/StanzaWeaver-Uninstaller" not in install_step
    )
    assert 'if [ "${RUNNER_OS}" = "Linux" ]' in install_step
    assert (
        "mv dist/StanzaWeaver-Uninstaller dist/StanzaWeaver/StanzaWeaver-Uninstaller"
        in install_step
    )
    assert (
        "StanzaWeaver-Uninstaller.exe"
        not in workflow.split("- name: Sign Windows binaries", 1)[1].split(
            "- name: Sign macOS binaries", 1
        )[0]
    )
    spec = (ROOT / "uninstaller" / "StanzaWeaverUninstaller.spec").read_text(
        encoding="utf-8"
    )
    assert "win32" not in spec and "darwin" not in spec
    for name in ("README.md", "docs/README.zh.md"):
        docs = (ROOT / name).read_text(encoding="utf-8")
        assert "StanzaWeaver-Uninstaller.exe" not in docs


def test_release_workflow_uses_supported_macos_arm64_runner() -> None:
    """Release builds use the macOS 26 arm64 runner with a macOS 14+ target."""
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    matrix = workflow.split("matrix:", 1)[1].split("env:", 1)[0]
    os_line = next(line for line in matrix.splitlines() if "os:" in line)
    assert "windows-2022" in os_line
    assert "macos-26" in os_line
    assert "ubuntu-24.04" in os_line
    assert "macos-15" not in os_line
    assert "macos-14" not in os_line
    assert "macos-26-intel" not in os_line
    assert 'MACOSX_DEPLOYMENT_TARGET: "14.0"' in workflow


def test_macos_build_verifies_minimum_system_version() -> None:
    """The macOS build declares macOS 14 and rejects newer Mach-O targets."""
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    build_at = workflow.index("\n      - name: Build application with PyInstaller\n")
    check_at = workflow.index("\n      - name: Verify macOS minimum system version\n")
    uninstaller_at = workflow.index("\n      - name: Build uninstaller\n")
    assert build_at < check_at < uninstaller_at
    step = workflow[check_at:uninstaller_at]
    assert "if: runner.os == 'macOS'" in step
    assert "PlistBuddy -c 'Print :LSMinimumSystemVersion'" in step
    assert 'MIN_PLIST" != "14.0"' in step
    assert 'MIN_PLIST" != "14.0.0"' in step
    assert 'BIN="$APP/Contents/MacOS/StanzaWeaver"' in step
    assert 'BUILD_INFO="$(xcrun vtool -show-build "$BIN")"' in step
    assert 'MINOS="$(awk \'/minos / {print $2; exit}\' <<<"$BUILD_INFO")"' in step
    assert '[[ "$MINOS" =~ ^[0-9]+(\\.[0-9]+){0,2}$ ]]' in step
    assert '[ "$MINOS_MAJOR" -gt 14 ]' in step
    assert '[ "$MINOS_MAJOR" -eq 14 ]' in step
    assert '[ "$MINOS_MINOR" -gt 0 ]' in step
    assert "exit 1" in step


def test_macos_bundle_declares_minimum_system_version() -> None:
    """The macOS app bundle writes the deployment target into Info.plist."""
    spec = (ROOT / "StanzaWeaver.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec)
    bundle_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "BUNDLE"
    ]
    assert len(bundle_calls) == 1
    info_plist = next(
        (
            keyword.value
            for keyword in bundle_calls[0].keywords
            if keyword.arg == "info_plist"
        ),
        None,
    )
    assert isinstance(info_plist, ast.Dict)
    entries = {
        ast.literal_eval(key): value
        for key, value in zip(info_plist.keys, info_plist.values, strict=True)
        if key is not None
    }
    assert "LSMinimumSystemVersion" in entries
    target = entries["LSMinimumSystemVersion"]
    assert isinstance(target, ast.Name)
    assignments = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for name in node.targets
        if isinstance(name, ast.Name) and name.id == target.id
    ]
    assert len(assignments) == 1
    assert (
        ast.unparse(assignments[0])
        == "os.environ.get('MACOSX_DEPLOYMENT_TARGET') or '14.0'"
    )


def test_linux_zip_split_size_avoids_infozip_merge_bug() -> None:
    """Info-ZIP 3.0 corrupts merges for power-of-two split sizes; use 1000m."""
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "zip -s 1000m -r" in workflow
    assert "zip -s 1g -r" not in workflow


def test_powershell_run_docs_use_correct_switch_name() -> None:
    """PowerShell switches are -NoVolume, not the bash --no-volume spelling."""
    for name in ("README.md", "docs/README.zh.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert ".\\scripts\\run.ps1 [-p port] [-d] [-l] [-NoVolume]" in text


def test_pyinstaller_bundles_lexicon_snapshots() -> None:
    """Desktop packages include bundled_data for offline lexicon imports."""
    spec = (ROOT / "StanzaWeaver.spec").read_text(encoding="utf-8")
    assert "('bundled_data', 'bundled_data')" in spec


def test_per_machine_msi_shortcut_keypath_is_hklm() -> None:
    """Per-machine components must not use an HKCU key path."""
    import xml.etree.ElementTree as ET

    ns = {"wix": "http://wixtoolset.org/schemas/v4/wxs"}
    root = ET.parse(ROOT / "packaging" / "windows" / "Product.wxs").getroot()
    package = root.find("wix:Package", ns)
    assert package is not None and package.get("Scope") == "perMachine"
    values = root.findall(".//wix:RegistryValue", ns)
    assert values and all(value.get("Root") == "HKLM" for value in values)


def test_macos_app_and_dmg_are_both_notarized_and_stapled() -> None:
    """The mounted inner .app carries its own stapled notarization ticket."""
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert 'ditto -c -k --keepParent "dist/StanzaWeaver.app"' in workflow
    assert 'xcrun notarytool submit "$RUNNER_TEMP/StanzaWeaver-app.zip"' in workflow
    assert 'xcrun stapler staple "dist/StanzaWeaver.app"' in workflow
    assert "stapler staple dist/StanzaWeaver-macOS-*.dmg" in workflow


def test_docker_image_installs_runtime_dependencies_only() -> None:
    """The runtime image must not install the dev dependency group."""
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "RUN uv sync --frozen --no-dev" in dockerfile


def test_release_docs_verify_macos_bundle_path() -> None:
    """Local macOS verification points to the real .app bundle, not a missing path."""
    for name in ("RELEASING.md", "docs/RELEASING.zh.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "dist/StanzaWeaver/StanzaWeaver" not in text
        assert (
            "codesign --verify --deep --strict --verbose=2 dist/StanzaWeaver.app"
            in text
        )


def test_docs_describe_onedir_packaging_and_no_linux_launcher() -> None:
    """Docs no longer promise a single executable or a nonexistent desktop file."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    zh = (ROOT / "docs" / "README.zh.md").read_text(encoding="utf-8")
    assert "single executable using PyInstaller" not in readme
    assert "onedir application" in readme
    assert "removes the application files and desktop launcher" not in readme
    assert "单文件 exe" not in zh
    assert "桌面启动器" not in zh
