"""The release build skips a check only when main just passed it on the same code."""

import importlib.util
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "ci" / "already-checked.py"
_spec = importlib.util.spec_from_file_location("already_checked", SCRIPT)
gate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gate)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """main's commit, then whatever the test stamps on top of it."""
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(files):
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "c")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    commit.main = commit({"pyproject.toml": 'version = "1.0.0"\ndependencies = ["a"]\n',
                          "CHANGELOG.md": "## Unreleased\n", "app.py": "x = 1\n"})
    return commit


def _api(passed_sha, job="Quality", conclusion="success", hours_ago=0.1):
    finished = datetime.now(timezone.utc) - timedelta(hours=hours_ago or 0)
    stamp = None if hours_ago is None else finished.strftime("%Y-%m-%dT%H:%M:%SZ")

    def get(path):
        if path.startswith("actions/workflows/ci.yml/runs?"):
            assert "branch=main" in path and "event=push" in path
            return {"workflow_runs": [{"id": 7}] if f"head_sha={passed_sha}" in path else []}
        return {"jobs": [{"name": job, "conclusion": conclusion, "completed_at": stamp}]}
    return get


def test_a_version_stamp_on_a_passed_commit_is_already_checked(repo):
    repo({"pyproject.toml": 'version = "1.0.1-beta.1"\ndependencies = ["a"]\n',
          "CHANGELOG.md": "## 1.0.1\n- notes\n"})
    assert gate.checked("Quality", _api(repo.main))[0]


@pytest.mark.parametrize("stamp", [
    {"app.py": "x = 2\n"},
    {"pyproject.toml": 'version = "1.0.1"\ndependencies = ["b"]\n'},
    {"pyproject.toml": 'version = "1.0.1"\ndependencies = ["a"]\n', "new.py": "y = 1\n"},
], ids=["code", "dependency beside the version", "a new file"])
def test_anything_more_than_a_stamp_runs_the_checks(repo, stamp):
    repo(stamp)
    assert not gate.checked("Quality", _api(repo.main))[0]


@pytest.mark.parametrize("job, conclusion", [
    ("Quality", "failure"), ("Quality", "skipped"), ("Windows tests", "success")],
    ids=["it failed", "it was skipped", "only another job passed"])
def test_only_this_job_having_passed_counts(repo, job, conclusion):
    repo({"pyproject.toml": 'version = "1.0.1"\ndependencies = ["a"]\n'})
    assert not gate.checked("Quality", _api(repo.main, job, conclusion))[0]


@pytest.mark.parametrize("hours_ago", [7, 120, None], ids=["hours old", "days old", "no time"])
def test_an_old_pass_runs_the_checks(repo, hours_ago):
    """A release build bundles the libraries of its own day."""
    repo({"pyproject.toml": 'version = "1.0.1"\ndependencies = ["a"]\n'})
    assert not gate.checked("Quality", _api(repo.main, hours_ago=hours_ago))[0]


def test_an_error_runs_the_checks(repo, monkeypatch, tmp_path, capsys):
    output = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.setattr(gate.sys, "argv", ["already-checked.py", "Quality"])
    assert gate.main() == 0
    assert output.read_text() == "checked=false\n"
