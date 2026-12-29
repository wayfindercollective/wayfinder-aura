#!/usr/bin/env python3
"""Check Aura's delivery into real windows on real KDE desktops (needs podman).

    python3 tests/desktop/run.py                 # this checkout
    python3 tests/desktop/run.py --rev 4e9acf5   # another commit, same check

Exit 0: everything held. 1: a check failed. 2: the check itself did not run.
"""
import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
IMAGES = {"kwin-6.7": "43", "kwin-6.8": "45"}   # name -> Fedora release
CASES = ("kwrite", "x11-kwrite", "konsole", "firefox-textbox", "firefox-button")


def image_for(name, rebuild):
    tag = f"localhost/aura-desktop-check:fc{IMAGES[name]}"
    if rebuild or subprocess.run(["podman", "image", "exists", tag]).returncode:
        print(f"building {tag} (downloads Fedora packages, a few minutes)", flush=True)
        # Host networking: rootless podman without pasta has no other way out.
        subprocess.run(["podman", "build", "-q", "--network", "host", "-t", tag, "--build-arg",
                        f"FEDORA={IMAGES[name]}", "-f", str(HERE / "Containerfile"), str(HERE)],
                       check=True)
    return tag


def one(image, name, case, tree, seconds):
    """One case on one desktop. A desktop that fails before anything was delivered
    is started again: Firefox sometimes opens without giving its page the keyboard.
    A failure after a delivery is never retried."""
    for starts in (1, 2, 3):
        report, output = start(image, case, tree, seconds)
        if report["checks"] or not report.get("error"):
            break
    report["starts"] = starts
    return name, case, report, output


def start(image, case, tree, seconds):
    container = f"aura-desktop-{case}-{uuid.uuid4().hex[:8]}"
    command = ["podman", "run", "--rm", "--name", container, "--network", "none",
               "--shm-size", "512m", "--memory", "4g",
               "-v", f"{tree}:/aura:ro", "-v", f"{HERE}:/check:ro",
               image, "timeout", str(seconds), "bash", "/check/session.sh", case]
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace",
                              timeout=seconds + 60)
        output, code = done.stdout + done.stderr, done.returncode
    except subprocess.TimeoutExpired:
        subprocess.run(["podman", "rm", "-f", container], capture_output=True)
        output, code = "the container did not finish", -1
    for line in reversed(output.splitlines()):
        if line.startswith("RESULT "):
            return json.loads(line[7:]), output
    return {"case": case, "checks": [], "error": f"no result (exit {code})"}, output


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--tree", type=Path, help="a checkout to check (default: this one)")
    source.add_argument("--rev", help="a commit of this repository to check")
    parser.add_argument("--desktop", action="append", choices=list(IMAGES), help="default: all")
    parser.add_argument("--case", action="append", choices=list(CASES), help="default: all")
    parser.add_argument("--jobs", type=int, default=4, help="containers at once")
    parser.add_argument("--timeout", type=int, default=150, help="seconds per container")
    parser.add_argument("--rebuild", action="store_true", help="build the images again")
    args = parser.parse_args()

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="aura-desktop-") as scratch:
        tree = (args.tree or ROOT).resolve()
        if args.rev:
            tree = Path(scratch)
            archive = subprocess.run(["git", "-C", str(ROOT), "archive", args.rev],
                                     capture_output=True, check=True).stdout
            subprocess.run(["tar", "-x", "-C", str(tree)], input=archive, check=True)
            os.chmod(tree, 0o755)
        images = {name: image_for(name, args.rebuild) for name in args.desktop or IMAGES}
        jobs = [(images[name], name, case, tree, args.timeout)
                for name in images for case in args.case or CASES]
        with concurrent.futures.ThreadPoolExecutor(max(1, args.jobs)) as pool:
            results = list(pool.map(lambda job: one(*job), jobs))

    failed = broken = passed = 0
    for name, case, report, output in results:
        if report["starts"] > 1:
            print(f"note  {name}  {case:16} took {report['starts']} starts to get a ready desktop")
        for item in report["checks"]:
            bad = bool(item["faults"])
            failed += bad
            passed += not bad
            print(f"{'FAIL' if bad else 'ok  '}  {name}  {case:16} {item['delivery']:8} {item['outcome']}")
            for fault in item["faults"]:
                print(f"        - {fault}")
        if report.get("error"):
            broken += 1
            print(f"ERROR {name}  {case:16} {report['error']}")
            print("      " + "\n      ".join(output.splitlines()[-25:]))
    print(f"{passed} passed, {failed} failed, {broken} did not run, "
          f"{time.monotonic() - started:.0f} s ({args.rev or tree})")
    return 2 if broken else 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
