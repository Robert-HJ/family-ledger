"""Run the Linux candidate checks and persist their checkout and exit status."""

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Interrupted(Exception):
    def __init__(self, signum):
        self.signum = signum


def stop(signum, _frame):
    raise Interrupted(signum)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def checkout(pathspec):
    return git("rev-parse", "HEAD"), git("status", "--porcelain=v1", "--untracked-files=all", *pathspec)


def publish(path, report):
    temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp_path = Path(temp.name)
    try:
        with temp:
            json.dump(report, temp, ensure_ascii=False, indent=2)
            temp.write("\n")
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def run_command(command):
    with subprocess.Popen(command, cwd=ROOT, start_new_session=True) as child:
        try:
            return child.wait()
        except Interrupted:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
            raise


def run_checks(path, pathspec, include_swift=False):
    revision, initial_status = checkout(pathspec)
    commands = [
        ("unit", ["-m", "unittest", "discover", "-s", "tests", "-v"]),
        ("upgrade", ["tests/upgrade_smoke.py"]),
        ("queue", ["tools/queue.py"]),
    ]
    not_tested = ["Apple SDK / iPhone simulator", "iPhone installation and update", "production web deployment"]
    if include_swift:
        commands.append(("swift_package", ["tools/verify_swift.py"]))
    else:
        not_tested.insert(0, "standalone Swift package suite")
    browsers = sorted((ROOT / "tests/browser").glob("*_smoke.py"))
    if not browsers:
        raise ValueError("No tests/browser/*_smoke.py checks were found")
    for script in browsers:
        commands.append((f"browser/{script.name}", [str(script.relative_to(ROOT))]))
    checks = [
        {"name": name, "command": [sys.executable, *args], "status": "pending", "exit_code": None}
        for name, args in commands
    ]
    report = {
        "revision": revision,
        "dirty": bool(initial_status),
        "status": "running",
        "started_at": now(),
        "checks": checks,
        "not_tested": not_tested,
    }
    publish(path, report)
    status = "passed"
    exit_code = 0
    for check in checks:
        try:
            check.update(status="running", started_at=now())
            publish(path, report)
            print(f"\n== {check['name']} ==", flush=True)
            result = run_command(check["command"])
            if result < 0:
                raise Interrupted(-result)
            check.update(status="failed" if result else "passed", exit_code=result)
        except Interrupted as interrupted:
            status = "interrupted"
            exit_code = 128 + interrupted.signum
            check.update(status=status, exit_code=exit_code)
        except OSError as error:
            check.update(status="failed", error=str(error))
            print(error, file=sys.stderr)
        check["finished_at"] = now()
        publish(path, report)
        if status == "interrupted":
            break
        if check["status"] == "failed":
            status, exit_code = "failed", 1
    final_revision, final_status = checkout(pathspec)
    changed = (revision, initial_status) != (final_revision, final_status)
    if changed and status == "passed":
        status, exit_code = "checkout_changed", 1
    report.update(status=status, finished_at=now(), final_revision=final_revision,
                  final_dirty=bool(final_status), checkout_changed=changed)
    publish(path, report)
    print(f"Candidate verification: {status}. Report: {path}", flush=True)
    return exit_code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path, help="JSON report destination")
    parser.add_argument("--swift", action="store_true", help="run the full Swift package with a disposable local API")
    args = parser.parse_args()
    path = args.report.resolve()
    pathspec = []
    if path.is_relative_to(ROOT):
        relative = path.relative_to(ROOT).as_posix()
        if relative == ".git" or relative.startswith(".git/") or git("ls-files", "--", f":(literal){relative}"):
            parser.error("--report must not overwrite a tracked file or Git metadata")
        pathspec = ["--", ".", f":(exclude,literal){relative}"]
    path.parent.mkdir(parents=True, exist_ok=True)
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, stop)
    return run_checks(path, pathspec, include_swift=args.swift)


if __name__ == "__main__":
    sys.exit(main())
