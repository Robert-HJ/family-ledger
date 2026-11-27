import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


@contextmanager
def launch(root, revision, *flags):
    record = root / ".local/cloud-preview/launch.json"
    command = [sys.executable, "tools/preview.py", revision, "--port", "0", *flags]
    with tempfile.TemporaryFile(mode="w+") as log, subprocess.Popen(
        command, cwd=root, stdout=log, stderr=subprocess.STDOUT,
        env={**os.environ, "LEDGER_DB": str(root / "alternate.sqlite3")},
    ) as process:
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and process.poll() is None:
                if record.exists():
                    info = json.loads(record.read_text(encoding="utf-8"))
                    if info["pid"] == process.pid:
                        break
                time.sleep(0.05)
            else:
                log.seek(0)
                raise AssertionError(f"No preview launch record for {revision}: {log.read()}")
            with httpx.Client(base_url=f"http://127.0.0.1:{info['port']}", timeout=0.3, trust_env=False) as client:
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        client.get("/").raise_for_status()
                        break
                    except httpx.TransportError:
                        time.sleep(0.05)
                else:
                    log.seek(0)
                    raise AssertionError(f"Preview did not become ready for {revision}: {log.read()}")
                yield client, info
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


class PreviewTests(unittest.TestCase):
    def test_revision_switch_keeps_static_and_api_in_sync_and_preserves_sample(self):
        with tempfile.TemporaryDirectory(prefix="ledger-preview-test-") as temporary:
            root = Path(temporary)
            for name in ("ledger", "web"):
                shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
            (root / "tools").mkdir()
            shutil.copyfile(ROOT / "tools/preview.py", root / "tools/preview.py")
            git(root, "init", "-q")
            server, index = root / "ledger/server.py", root / "web/index.html"
            original_server, original_index = server.read_text(encoding="utf-8"), index.read_text(encoding="utf-8")

            def mark(title):
                server.write_text(original_server + f"\napp.title = {title!r}\n", encoding="utf-8")
                index.write_text(original_index + f"\n<!-- {title} -->\n", encoding="utf-8")

            def commit(title):
                mark(title)
                git(root, "add", ".")
                git(root, "-c", "user.name=Preview Test", "-c", "user.email=preview@example.test", "commit", "-qm", title)
                return git(root, "rev-parse", "HEAD")

            first, second = commit("preview-alpha"), commit("preview-beta")
            mark("uncommitted-worktree")
            credentials = {"email": "preview@example.test", "password": "synthetic-preview-pass"}
            with launch(root, first, "--init-sample") as (client, info):
                self.assert_revision(root, client, info, first, "preview-alpha")
                client.post("/api/auth/register", json=credentials | {"name": "가상 사용자"}).raise_for_status()
                saved = client.post("/api/entries", json={
                    "client_id": "preview-restart", "transaction_date": "2026-11-03", "kind": "expense",
                    "amount_krw": 2700, "category": "식비", "account": "현금",
                }).raise_for_status().json()
            with launch(root, second) as (client, info):
                self.assert_revision(root, client, info, second, "preview-beta")
                client.post("/api/auth/login", json=credentials).raise_for_status()
                restored, = client.get("/api/entries?month=2026-11").raise_for_status().json()
                self.assertEqual((restored["id"], restored["amount_krw"]), (saved["id"], 2700))
            self.assertFalse((root / "alternate.sqlite3").exists())

    def assert_revision(self, root, client, info, revision, title):
        self.assertEqual(info["revision"], revision)
        self.assertEqual(Path(info["database"]), root / ".local/cloud-preview/sample.sqlite3")
        self.assertIn(f"<!-- {title} -->", client.get("/").raise_for_status().text)
        api = client.get("/openapi.json").raise_for_status().json()
        self.assertEqual(api["info"]["title"], title)
