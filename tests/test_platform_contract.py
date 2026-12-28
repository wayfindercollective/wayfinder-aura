"""Static and native checks for Aura's cross-platform development contract."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import tomllib

REPO = Path(__file__).resolve().parent.parent
PLATFORM_DOC = REPO / "docs" / "PLATFORM-DEVELOPMENT.md"
CI_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"
PYPROJECT = REPO / "pyproject.toml"


def test_platform_contract_declares_one_repo_and_honest_support_levels():
    contract = PLATFORM_DOC.read_text(encoding="utf-8")

    assert "one repository" in contract
    assert "Linux | Production baseline" in contract
    assert "macOS | Public release (Apple Silicon)" in contract
    assert "Windows | Public, unsigned installer" in contract
    assert "Linux suite even for a macOS/Windows-only change" in contract
    assert "Do not advertise Windows as generally available" in contract
    assert "Decision 2026-12-27: macOS is out of preview" in contract
    assert "Decision 2026-10-04: Windows is public" in contract


def test_platform_dependencies_remain_os_scoped():
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    dependencies = project["dependencies"]

    assert "evdev>=1.6.0; sys_platform == 'linux'" in dependencies
    assert "pyautogui>=0.9.54; sys_platform == 'darwin'" in dependencies


def test_ci_runs_native_macos_and_windows_platform_smoke():
    workflow = CI_WORKFLOW.read_text(encoding="utf-8")

    assert "platform-smoke:" in workflow
    assert "runs-on: [self-hosted, macOS, ARM64, aura-macos]" in workflow
    assert "runs-on: [self-hosted, Windows, X64, aura-windows]" in workflow
    assert "python scripts/platform_smoke.py --expected darwin" in workflow
    assert "python scripts/platform_smoke.py --expected windows" in workflow


def test_platform_smoke_passes_on_the_current_native_host():
    expected = "darwin" if sys.platform == "darwin" else "windows" if sys.platform == "win32" else "linux"
    result = subprocess.run(
        [sys.executable, "scripts/platform_smoke.py", "--expected", expected],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert f"PLATFORM_SMOKE_OK {expected}" in result.stdout
