"""Publish a source ZIP and a restorable Git bundle from the same committed revision."""

import argparse
import fcntl
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile


def git(*args, cwd=None):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def export(destination):
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    lock_path = Path(git("rev-parse", "--absolute-git-dir")) / "family-ledger-export.lock"
    with lock_path.open("a") as lock, tempfile.TemporaryDirectory(dir=destination) as work:
        fcntl.flock(lock, fcntl.LOCK_EX)
        revision = git("rev-parse", "HEAD")
        branch = git("branch", "--show-current")
        bundle = Path(work) / "family-ledger.bundle"
        refs = ["HEAD", f"refs/heads/{branch}"] if branch else ["HEAD"]
        git("bundle", "create", str(bundle), *refs)

        restored = Path(work) / "restored"
        git("clone", "-q", str(bundle), str(restored))
        if git("rev-parse", "HEAD", cwd=restored) != revision:
            raise RuntimeError("Recovered bundle does not match the source revision")
        archive = Path(work) / "family-ledger.zip"
        git("archive", "--format=zip", "--prefix=family-ledger/", "-o", str(archive), revision, cwd=restored)
        with ZipFile(archive) as source:
            if source.comment.decode() != revision or source.testzip() is not None:
                raise RuntimeError("Invalid source ZIP")
        if git("rev-parse", "HEAD") != revision:
            raise RuntimeError("Source revision changed during export. Run the export again.")
        bundle.replace(destination / bundle.name)
        archive.replace(destination / archive.name)
    return revision


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="Directory for the two family-ledger source files")
    print(export(parser.parse_args().destination))
