#!/usr/bin/env python3
"""A release tag is main's commit plus a version stamp. Say whether main just
passed one CI job on that code, so the release build need not run it again.

    python scripts/ci/already-checked.py "Windows tests"

Writes checked=true or checked=false to $GITHUB_OUTPUT. Any doubt, and any
error, is false: the checks then run as before.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

# Linux and Windows builds take library versions as they are on the day, so an
# old pass says nothing about what a release build would bundle now. A beta cut
# right after a merge is inside this; a Stable promotion, days later, never is.
FRESH = timedelta(hours=6)

# Files a version stamp edits. In these, only lines that name the version may
# differ; in the notes files, anything may.
VERSION_FILES = {
    "pyproject.toml",
    "packaging/windows/installer.iss",
    "scripts/build-appimage.sh",
    "src/wayfinder/__init__.py",
}
NOTE_FILES = {"CHANGELOG.md", "flatpak/io.wayfindercollective.WayfinderAura.metainfo.xml"}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, check=True,
                          encoding="utf-8", errors="replace").stdout


def only_a_version_stamp(files: list[str], diff_of) -> bool:
    """Whether the change to ``files`` could not alter what the tests see,
    ``diff_of(file)`` being its unified diff without context."""
    if not files:
        return False
    for name in files:
        if name in NOTE_FILES:
            continue
        if name not in VERSION_FILES:
            return False
        for line in diff_of(name).splitlines():
            changed = line[:1] in "+-" and not line.startswith(("+++", "---"))
            if changed and not re.search("version", line, re.IGNORECASE):
                return False
    return True


def api(path: str) -> dict:
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    request = urllib.request.Request(
        f"{base}/repos/{os.environ['GITHUB_REPOSITORY']}/{path}",
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
                 "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def recent(finished: str | None) -> bool:
    """Whether GitHub's ``completed_at`` time is within FRESH of now."""
    if not finished:
        return False
    when = datetime.fromisoformat(finished.replace("Z", "+00:00"))
    return datetime.now(timezone.utc) - when < FRESH


def passed_on_main(sha: str, job: str, get=api) -> bool:
    """Whether a push to main ran ``job`` on ``sha`` and it succeeded lately."""
    query = urllib.parse.urlencode({"head_sha": sha, "branch": "main", "event": "push"})
    for run in get(f"actions/workflows/ci.yml/runs?{query}").get("workflow_runs", []):
        for done in get(f"actions/runs/{run['id']}/jobs?per_page=100").get("jobs", []):
            if (done.get("name") == job and done.get("conclusion") == "success"
                    and recent(done.get("completed_at"))):
                return True
    return False


def checked(job: str, get=api) -> tuple[bool, str]:
    head, *parents = git("rev-list", "--parents", "-n", "1", "HEAD").split()
    if passed_on_main(head, job, get):
        return True, f"main passed '{job}' on {head[:9]}"
    if len(parents) != 1:
        return False, "not a single-parent commit"
    parent = parents[0]
    files = git("diff", "--name-only", "--no-renames", parent, head).split("\n")
    files = [name for name in files if name]
    if not only_a_version_stamp(
            files, lambda name: git("diff", "--unified=0", parent, head, "--", name)):
        return False, "more than a version stamp changed since the commit before"
    if passed_on_main(parent, job, get):
        return True, f"main passed '{job}' on {parent[:9]}, and only the version changed since"
    return False, f"no passed '{job}' on main for {parent[:9]}"


def main() -> int:
    try:
        answer, why = checked(sys.argv[1])
    except Exception as error:  # a fork, a shallow clone, the API: just run the checks
        answer, why = False, f"could not tell ({type(error).__name__})"
    print(f"{'Already checked' if answer else 'Running the checks'}: {why}")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"checked={'true' if answer else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
