"""Serve a committed Linux preview with the existing synthetic ledger."""

import argparse
import fcntl
import io
import json
import os
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREVIEW = ROOT / ".local" / "cloud-preview"
SAMPLE = PREVIEW / "sample.sqlite3"


def sample_path(init_sample):
    if SAMPLE.resolve() != SAMPLE:
        raise ValueError(f"Use the canonical sample path without symbolic links: {SAMPLE}")
    missing = not SAMPLE.exists()
    if missing and not init_sample:
        raise ValueError(f"Preview sample is missing at {SAMPLE}. Restore it or use --init-sample for a new synthetic ledger.")
    for suffix in ("", "-wal", "-shm", "-journal"):
        path = SAMPLE.with_name(SAMPLE.name + suffix)
        try:
            info = path.lstat()
        except FileNotFoundError:
            if suffix or missing:
                continue
            raise
        if missing and suffix:
            raise ValueError(f"Restore the preview sample before using its existing SQLite sidecar: {path}")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
            raise ValueError(f"Preview database files must be private regular files without links: {path}")
    if not missing:
        with SAMPLE.open("rb") as sample:
            if sample.read(16) != b"SQLite format 3\x00":
                raise ValueError(f"Expected an existing SQLite sample: {SAMPLE}")
    return SAMPLE


def prepare_snapshot(revision):
    snapshots = PREVIEW / "snapshots"
    snapshots.mkdir(mode=0o700, exist_ok=True)
    if snapshots.resolve() != snapshots:
        raise ValueError("Preview snapshots directory must not be a symbolic link")
    with tempfile.TemporaryDirectory(dir=snapshots, prefix=".archive-") as temporary:
        stage = Path(temporary) / "tree"
        stage.mkdir()
        archive = subprocess.check_output(["git", "archive", revision], cwd=ROOT)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tree:
            tree.extractall(stage, filter="data")
        if not all((stage / name).is_file() for name in ("ledger/server.py", "web/index.html")):
            raise ValueError(f"Revision {revision} must contain both the API and web files")
        snapshot = snapshots / f"{revision}-{Path(temporary).name.removeprefix('.archive-')}"
        stage.rename(snapshot)
    return snapshot


def record_launch(revision, snapshot, sample, host, port):
    report = {
        "revision": revision, "pid": os.getpid(), "host": host, "port": port,
        "snapshot": str(snapshot), "database": str(sample),
    }
    temp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=PREVIEW, delete=False)
    path = Path(temp.name)
    try:
        with temp:
            json.dump(report, temp, indent=2)
            temp.write("\n")
        os.replace(path, PREVIEW / "launch.json")
    finally:
        path.unlink(missing_ok=True)


def serve(revision, host, port, init_sample):
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((host, port))
        listener.listen()
        port = listener.getsockname()[1]
        sample_path(init_sample)
        PREVIEW.parent.mkdir(mode=0o700, exist_ok=True)
        PREVIEW.mkdir(mode=0o700, exist_ok=True)
        lock_fd = os.open(PREVIEW / "launcher.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(lock_fd, "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError("A preview launcher is already using this sample") from error
            sample = sample_path(init_sample)
            commit = subprocess.check_output(
                ["git", "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"],
                cwd=ROOT, text=True,
            ).strip()
            snapshot = prepare_snapshot(commit)
            record_launch(commit, snapshot, sample, host, port)
            print(f"Launching preview {commit} on {host}:{port}", flush=True)
            # Keep the already reserved socket and the sample lock across exec.
            listener.set_inheritable(True)
            os.set_inheritable(lock.fileno(), True)
            environment = os.environ.copy()
            for key in ("PYTHONPATH", "LEDGER_PUBLIC_ORIGIN"):
                environment.pop(key, None)
            environment.update(LEDGER_DB=str(sample), LEDGER_INSECURE_DEV="1")
            os.chdir(snapshot)
            os.execve(sys.executable, [sys.executable, "-m", "uvicorn", "ledger.server:app",
                                       "--app-dir", str(snapshot), "--fd", str(listener.fileno()), "--workers", "1"],
                      environment)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="Git commit, tag or branch to serve")
    parser.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument("--init-sample", action="store_true", help="allow creating the missing synthetic sample")
    args = parser.parse_args()
    if not 0 <= args.port < 65536:
        parser.error("--port must be from 0 to 65535")
    try:
        serve(args.revision, args.host, args.port, args.init_sample)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"Preview launch failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
