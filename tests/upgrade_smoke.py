"""Exercise a legacy ledger, upgrade it, then restore and verify both sides of the upgrade."""

import os
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from contextlib import closing, contextmanager
from io import BytesIO
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
V1_REVISION = "7fca6a7f2a4d976783db82daa37788117c19d106"
PASS = "virtual-family-only"
OWNER = {"email": "owner@example.test", "password": PASS}
MEMBER = {"email": "member@example.test", "password": PASS}
OUTSIDER = {"email": "outsider@example.test", "password": PASS}


@contextmanager
def server(tree, database):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        base = "http://127.0.0.1:" + str(sock.getsockname()[1])
        fd = sock.fileno()
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "ledger.server:app", "--fd", str(fd), "--log-level", "warning"],
            cwd=tree, pass_fds=[fd], env={**os.environ, "LEDGER_DB": str(database),
                                          "LEDGER_INSECURE_DEV": "1", "LEDGER_PUBLIC_ORIGIN": base},
        )
        try:
            with httpx.Client(base_url=base, timeout=2, trust_env=False) as client:
                for _ in range(100):
                    if proc.poll() is not None:
                        raise RuntimeError("The service stopped during startup.")
                    try:
                        if client.get("/api/me", timeout=0.1).status_code == 401:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.05)
                else:
                    raise RuntimeError("The service did not become ready.")
                yield client
        finally:
            proc.terminate()
            proc.wait(timeout=10)


def signup(client, credentials, **fields):
    return client.post("/api/auth/register", json={**credentials, "name": "가상 구성원", **fields}).raise_for_status().json()


def login(client, credentials):
    client.cookies.clear()
    return client.post("/api/auth/login", json=credentials).raise_for_status().json()


def summary(client, month):
    return client.get("/api/summary", params={"month": month}).raise_for_status().json()["net_expense_krw"]


def version(database):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def snapshot(action, source, destination):
    subprocess.run([sys.executable, ROOT / "tools/backup.py", action, source, destination], check=True)


def verify(path):
    old = path / "older"
    old.mkdir()
    archive = subprocess.check_output(["git", "archive", V1_REVISION], cwd=ROOT)
    with tarfile.open(fileobj=BytesIO(archive)) as sources:
        sources.extractall(old, filter="data")
    live, rollback_file, recovered = (path / name for name in ("live.db", "before.db", "after-restore.db"))
    with server(old, live) as c:
        owner = signup(c, OWNER)
        invite = c.post("/api/invites", json={}).raise_for_status().json()["code"]
        c.cookies.clear()
        member = signup(c, MEMBER, invite_code=invite)
        expense = {"client_id": "legacy-purchase", "transaction_date": "2026-11-30", "kind": "expense",
                   "category": "식비", "account": "카드", "amount_krw": 50000}
        purchase = c.post("/api/entries", json=expense).raise_for_status().json()
        c.cookies.clear()
        signup(c, OUTSIDER)
        assert summary(c, "2026-11") == 0
        assert version(live) == 1
        snapshot("create", live, rollback_file)

    with server(ROOT, live) as c:
        login(c, MEMBER)
        replay = c.post("/api/entries", json=expense).raise_for_status().json()
        assert replay["id"] == purchase["id"] and replay["payer_id"] == member["id"]
        assert replay["recorded_at"] is None
        assert summary(c, "2026-11") == 50000 and version(live) == 4
        login(c, OWNER)
        refund = c.post("/api/entries", json={"kind": "refund", "transaction_date": "2026-12-02",
                         "client_id": "new-refund", "amount_krw": 10000, "original_entry_id": purchase["id"]})
        refund.raise_for_status()
        assert refund.json()["author_id"] == owner["id"] and refund.json()["payer_id"] == member["id"]
        recorded_at = refund.json()["recorded_at"]
        assert recorded_at.endswith("Z")
        assert summary(c, "2026-12") == -10000
        snapshot("daily", live, path)
        daily, = path.glob("daily-*.sqlite3")
        snapshot("restore", daily, recovered)

    with server(ROOT, recovered) as c:
        login(c, OWNER)
        assert summary(c, "2026-11") == 50000 and summary(c, "2026-12") == -10000
        row, = c.get("/api/entries?month=2026-12").raise_for_status().json()
        assert row["original_entry_id"] == purchase["id"] and row["payer_id"] == member["id"]
        assert row["recorded_at"] == recorded_at
        login(c, OUTSIDER)
        assert summary(c, "2026-11") == summary(c, "2026-12") == 0
    # Try only startup on the upgraded database. The older build should reject it before any writes.
    attempt = subprocess.run(
        [sys.executable, "-c", "from ledger.server import app; from ledger.storage import initialize; initialize(app)"],
        cwd=old, env={**os.environ, "LEDGER_DB": str(live)}, capture_output=True, text=True,
    )
    assert attempt.returncode != 0 and "지원하지 않는 데이터베이스 버전: 4" in attempt.stderr
    assert version(live) == 4
    rollback_copy = path / "rollback.db"
    snapshot("restore", rollback_file, rollback_copy)
    with server(old, rollback_copy) as c:
        login(c, MEMBER)
        assert version(rollback_copy) == 1 and summary(c, "2026-11") == 50000
        assert summary(c, "2026-12") == 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        verify(Path(temp))
    print("PASS: previous release → current release, daily backup and restore, isolated rollback")
