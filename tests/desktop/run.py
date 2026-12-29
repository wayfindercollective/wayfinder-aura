#!/usr/bin/env python3
"""Check Aura's delivery into real windows on real KDE desktops (needs podman).

    python3 tests/desktop/run.py                 # this checkout
    python3 tests/desktop/run.py --rev 4e9acf5   # another commit, same check

Exit 0: everything held.
     1: a delivery failed a check or never returned, whatever else happened.
     2: something could not be checked, and nothing that was checked failed.
     129, 130, 143: stopped by SIGHUP, SIGINT or SIGTERM.
"""
import argparse
import concurrent.futures
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from pathlib import Path

sys.dont_write_bytecode = True
from cases import CASES  # noqa: E402  (beside this file)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
IMAGES = {"fedora43": "43", "fedora45": "45"}   # desktop -> Fedora release
STOP = threading.Event()
SIGNALS = []                                    # what asked for the stop


class DidNotRun(Exception):
    """Nothing could be checked."""


def stop(signum, _frame):
    """Only raise the flag: whoever holds a container removes it, and the
    temporary checkout goes the normal way."""
    SIGNALS.append(signum)
    STOP.set()


def image_for(name, rebuild):
    tag = f"localhost/aura-desktop-check:fc{IMAGES[name]}"
    if not rebuild and subprocess.run(["podman", "image", "exists", tag]).returncode == 0:
        return tag
    print(f"building {tag} (downloads Fedora packages, a few minutes)", flush=True)
    # Host networking: rootless podman without pasta has no other way out.
    build = subprocess.Popen(["podman", "build", "-q", "--network", "host", "-t", tag,
                              "--build-arg", f"FEDORA={IMAGES[name]}",
                              "-f", str(HERE / "Containerfile"), str(HERE)])
    while build.poll() is None:
        if STOP.is_set():
            build.terminate()
        time.sleep(0.25)
    if build.returncode:
        raise DidNotRun(f"building {tag} failed (podman exit {build.returncode})")
    return tag


def export(rev, into):
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", rev], capture_output=True)
    if archive.returncode:
        raise DidNotRun(f"--rev {rev}: {archive.stderr.decode(errors='replace').strip()}")
    if subprocess.run(["tar", "-x", "-C", str(into)], input=archive.stdout).returncode:
        raise DidNotRun(f"--rev {rev}: could not unpack it")
    os.chmod(into, 0o755)


def start(image, case, tree, seconds):
    """Run one container to its end: (stdout, stderr, exit code)."""
    container = f"aura-desktop-{case}-{uuid.uuid4().hex[:8]}"
    command = ["podman", "run", "--rm", "--name", container, "--network", "none",
               "--security-opt", "label=disable",   # or SELinux hides the two mounts
               "--shm-size", "512m", "--memory", "4g",
               "-v", f"{tree}:/aura:ro", "-v", f"{HERE}:/check:ro",
               image, "timeout", "-k", "10", str(seconds), "bash", "/check/session.sh", case]
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        # Its own session: Ctrl-C reaches this script only, which removes it.
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=True)
        give_up = time.monotonic() + seconds + 60
        while process.poll() is None:
            if STOP.is_set():
                give_up = min(give_up, time.monotonic())
            if time.monotonic() >= give_up:
                # Asked again each pass: it may not have existed the first time.
                subprocess.run(["podman", "rm", "--force", "--ignore", "--time", "0", container],
                               capture_output=True)
                if time.monotonic() > give_up + 30:
                    process.kill()
            time.sleep(0.25)
        out.seek(0)
        err.seek(0)
        return (out.read().decode("utf-8", "replace"),
                err.read().decode("utf-8", "replace"), process.returncode)


def read(case, out, code):
    """What a container's output amounts to. Unless every delivery of the case
    was checked and the driver said it finished, the report carries an error."""
    checks, delivering, began, done, error, kwin = [], None, False, False, None, None
    for line in out.splitlines():
        kind, _, rest = line.partition(" ")
        try:
            if kind == "DELIVERY":
                delivering, began = rest, True
            elif kind == "RETURNED":
                delivering = None
            elif kind == "CHECK":
                checks.append(json.loads(rest))
            elif kind == "RESULT":
                error, done = json.loads(rest)["error"], True
            elif kind == "KWIN":
                kwin = rest
        except (ValueError, KeyError):
            error = f"unreadable output: {line[:80]}"
    if delivering:
        checks.append({"delivery": delivering, "outcome": "never returned",
                       "faults": [f"Aura's delivery never returned (hung or crashed; container exit {code})"]})
    if not done:
        error = error or f"the driver did not finish (exit {code})"
    checked = [item["delivery"] for item in checks]
    missing = [delivery for delivery in CASES[case][1] if delivery not in checked]
    if missing:
        error = error or f"not checked: {', '.join(missing)}"
    return {"checks": checks, "began": began, "error": error, "kwin": kwin}


def one(image, name, case, tree, seconds):
    """One case on one desktop. A desktop that fails before Aura's first delivery
    is started again, up to three times. Once a delivery has begun there is no
    second start, whatever happens."""
    report = {"checks": [], "began": False, "error": "stopped before it started", "kwin": None}
    output, failed_starts = "", []
    try:
        for _ in range(3):
            if STOP.is_set():
                break
            out, err, code = start(image, case, tree, seconds)
            report, output = read(case, out, code), out + err
            if report["began"] or not report["error"]:
                break
            failed_starts.append(report["error"])
    except Exception as exc:   # this case did not run; the others still report
        report["error"] = f"{type(exc).__name__}: {exc}"
        output = traceback.format_exc()
    return name, case, report, output, failed_starts


def run_all(args):
    if not shutil.which("podman"):
        raise DidNotRun("podman is not installed")
    with tempfile.TemporaryDirectory(prefix="aura-desktop-") as scratch:
        tree = (args.tree or ROOT).resolve()
        if args.rev:
            tree = Path(scratch)
            export(args.rev, tree)
        if not (tree / "wayfinder_main.py").is_file():
            raise DidNotRun(f"{tree} is not an Aura checkout")
        images = {name: image_for(name, args.rebuild) for name in args.desktop or IMAGES}
        jobs = [(images[name], name, case, tree, args.timeout)
                for name in images for case in args.case or CASES]
        with concurrent.futures.ThreadPoolExecutor(max(1, args.jobs)) as pool:
            return list(pool.map(lambda job: one(*job), jobs))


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

    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(number) != signal.SIG_IGN:   # nohup stays nohup
            signal.signal(number, stop)
    started = time.monotonic()
    try:
        results = run_all(args)
    except (DidNotRun, OSError) as exc:
        print(f"did not run: {exc}", flush=True)
        return 128 + SIGNALS[0] if SIGNALS else 2
    if SIGNALS:
        print(f"stopped by signal {SIGNALS[0]}; no container was left running", flush=True)
        return 128 + SIGNALS[0]

    failed = broken = passed = 0
    versions = {}
    for name, case, report, output, failed_starts in results:
        if report["kwin"]:
            versions[name] = report["kwin"]
        if failed_starts:
            print(f"note  {name}  {case:16} {len(failed_starts)} start(s) failed before any "
                  f"delivery, the first with: {failed_starts[0][:160]}")
        for item in report["checks"]:
            bad = bool(item["faults"])
            failed += bad
            passed += not bad
            print(f"{'FAIL' if bad else 'ok  '}  {name}  {case:16} {item['delivery']:8} {item['outcome']}")
            for fault in item["faults"]:
                print(f"        - {fault}")
        if report["error"]:
            broken += 1
            print(f"ERROR {name}  {case:16} {report['error']}")
            print("      " + "\n      ".join(output.splitlines()[-25:]))
    print("KWin: " + (", ".join(f"{n} {v}" for n, v in versions.items()) or "not reported"))
    print(f"{passed} passed, {failed} failed, {broken} case(s) not fully checked, "
          f"{time.monotonic() - started:.0f} s ({args.rev or args.tree or ROOT})")
    return 1 if failed else 2 if broken else 0


if __name__ == "__main__":
    try:
        status = main()
    except Exception:   # a fault of this script is never "a check failed"
        traceback.print_exc()
        status = 2
    sys.exit(status)
