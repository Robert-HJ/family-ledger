import sqlite3
from datetime import datetime, timezone
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from ledger.storage import SCHEMA
from tools.backup import copy_ledger, daily_backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.live = self.directory / "live.sqlite3"
        self.snapshot = self.directory / "snapshot.sqlite3"
        self.restored = self.directory / "restored.sqlite3"
        self.writer = sqlite3.connect(self.live)
        self.addCleanup(self.writer.close)
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute("PRAGMA wal_autocheckpoint=0")
        self.writer.execute("PRAGMA foreign_keys=ON")
        self.writer.executescript(SCHEMA)
        for number in (1, 2):
            key = str(number)
            self.writer.execute("INSERT INTO households(id,name) VALUES(?,?)", (key, key))
            self.writer.execute(
                "INSERT INTO users(id,household_id,email,name,role,password_hash) VALUES(?,?,?,?,?,?)",
                (key, key, key + "@example.test", "가구원", "owner", "dummy"),
            )
            self.writer.execute(
                """INSERT INTO entries(id,household_id,author_id,client_id,request_hash,
                   transaction_date,kind,amount_krw,category,account)
                   VALUES(?,?,?,?,?,'2026-11-28','expense',?,'식비','현금')""",
                (key, key, key, "demo", "sample", number * 1000),
            )
        self.writer.commit()

    @staticmethod
    def balances(db):
        return db.execute(
            "SELECT household_id, COUNT(*), SUM(amount_krw) FROM entries GROUP BY household_id ORDER BY household_id"
        ).fetchall()

    def test_wal_round_trip_keeps_committed_data_and_household_totals(self):
        self.assertGreater(Path(str(self.live) + "-wal").stat().st_size, 0)
        self.writer.execute("UPDATE entries SET amount_krw=99999 WHERE household_id='1'")
        copy_ledger(self.live, self.snapshot)
        self.writer.commit()
        copy_ledger(self.snapshot, self.restored)
        for output in (self.snapshot, self.restored):
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            with closing(sqlite3.connect(output)) as db:
                self.assertEqual(self.balances(db), [("1", 1, 1000), ("2", 1, 2000)])
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.balances(self.writer)[0], ("1", 1, 99999))

    def test_daily_snapshot_prunes_only_its_expired_backups_after_success(self):
        backups = self.directory / "daily"
        backups.mkdir()
        now = datetime(2026, 11, 26, 18, tzinfo=timezone.utc)
        self.assertFalse(any(backups.iterdir()))
        old = daily_backup(self.live, backups, now=now.replace(month=10))
        fresh = daily_backup(self.live, backups, now=now.replace(day=25))
        manual = backups / "before-release.sqlite3"
        manual.write_bytes(b"independent snapshot")
        source_link = backups / "daily-20260901T010000000000Z.sqlite3"
        source_link.symlink_to(self.live)
        with self.assertRaises(FileNotFoundError):
            daily_backup(self.directory / "missing", backups, now=now)
        self.assertTrue(old.is_file())
        current = daily_backup(self.live, backups, now=now)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.is_file())
        self.assertTrue(source_link.is_symlink())
        self.assertEqual(manual.read_bytes(), b"independent snapshot")
        copy_ledger(current, self.restored, restore=True)
        with closing(sqlite3.connect(self.restored)) as db:
            self.assertEqual(self.balances(db), [("1", 1, 1000), ("2", 1, 2000)])

    def test_existing_destination_and_leftover_journal_are_preserved(self):
        self.snapshot.write_bytes(b"older snapshot")
        with self.assertRaises(FileExistsError):
            copy_ledger(self.live, self.snapshot)
        self.assertEqual(self.snapshot.read_bytes(), b"older snapshot")
        journal = Path(str(self.restored) + "-wal")
        journal.write_bytes(b"unfinished")
        with self.assertRaises(FileExistsError):
            copy_ledger(self.live, self.restored)
        self.assertFalse(self.restored.exists())
        self.assertEqual(journal.read_bytes(), b"unfinished")

    def test_no_new_file_for_foreign_key_violation_or_future_version(self):
        for pragma in ("PRAGMA user_version=100", "PRAGMA user_version=0"):
            with self.subTest(pragma=pragma):
                self.writer.execute(pragma)
                if pragma.endswith("=0"):
                    self.writer.execute("PRAGMA foreign_keys=OFF")
                    self.writer.execute("UPDATE users SET household_id='missing' WHERE id='1'")
                    self.writer.commit()
                with self.assertRaises(ValueError):
                    copy_ledger(self.live, self.snapshot)
                self.assertFalse(self.snapshot.exists())

    def test_v2_with_missing_refund_metadata_cannot_open_or_replace_a_backup(self):
        from ledger.server import create_app
        from ledger.storage import initialize

        initialize(create_app(self.live))
        self.writer.execute("ALTER TABLE entries DROP COLUMN recorded_at")
        self.writer.execute("PRAGMA user_version=2")
        self.writer.execute("DROP TRIGGER protect_refunded_expense")
        for broken in ("trigger", "table"):
            with self.subTest(broken=broken):
                if broken == "table":
                    self.writer.execute("DROP TABLE entry_details")
                for restore in (False, True):
                    with self.assertRaisesRegex(ValueError, "버전 2"):
                        copy_ledger(self.live, self.snapshot, restore=restore)
                    self.assertFalse(self.snapshot.exists())
                with self.assertRaisesRegex(ValueError, "버전 2"):
                    initialize(create_app(self.live))
                self.assertIsNone(self.writer.execute(
                    "SELECT 1 FROM sqlite_schema WHERE name='protect_refunded_expense'"
                ).fetchone())

    def test_missing_revocations_in_v2_block_startup_and_backup(self):
        from ledger.server import create_app
        from ledger.storage import initialize

        initialize(create_app(self.live))
        self.writer.execute("ALTER TABLE entries DROP COLUMN recorded_at")
        self.writer.execute("PRAGMA user_version=2")
        self.writer.execute("DROP TABLE revoked_members")
        self.writer.commit()
        with self.assertRaisesRegex(ValueError, "revoked_members"):
            initialize(create_app(self.live))
        with self.assertRaisesRegex(ValueError, "revoked_members"):
            copy_ledger(self.live, self.snapshot)
        self.assertFalse(self.snapshot.exists())

    def test_missing_v5_import_history_blocks_startup_and_backup(self):
        from ledger.server import create_app
        from ledger.storage import initialize

        initialize(create_app(self.live))
        self.writer.execute("DROP TABLE exchange_batch_receipts")
        self.writer.commit()
        with self.assertRaisesRegex(ValueError, "exchange_batch_receipts"):
            initialize(create_app(self.live))
        with self.assertRaisesRegex(ValueError, "exchange_batch_receipts"):
            copy_ledger(self.live, self.snapshot)
        self.assertFalse(self.snapshot.exists())

    def test_missing_broken_and_unrelated_sources_are_rejected(self):
        unknown = self.directory / "unknown.db"
        with self.assertRaises((FileNotFoundError, sqlite3.Error)):
            copy_ledger(unknown, self.snapshot)
        self.assertFalse(unknown.exists())
        unknown.write_bytes(b"broken SQLite data")
        with self.assertRaises((ValueError, sqlite3.Error)):
            copy_ledger(unknown, self.snapshot)
        unknown.unlink()
        with closing(sqlite3.connect(unknown)) as db:
            db.execute("CREATE TABLE other(value)")
        with self.assertRaises(ValueError):
            copy_ledger(unknown, self.snapshot)
        self.assertFalse(self.snapshot.exists())

    def test_two_simultaneous_snapshots_never_replace_a_completed_file(self):
        def backup(_):
            try:
                copy_ledger(self.live, self.snapshot)
            except FileExistsError:
                return False
            return True
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(backup, range(2))), [False, True])
        self.assertEqual(self.snapshot.stat().st_mode & 0o777, 0o600)

    def test_restored_service_keeps_login_household_and_month_total(self):
        from fastapi.testclient import TestClient
        from ledger.auth import COOKIE
        from ledger.server import create_app

        credentials = {"email": "recovery@example.test", "password": "sample-only-password"}
        backup_tool = Path(__file__).resolve().parents[1] / "tools" / "backup.py"
        with TestClient(create_app(self.live), base_url="https://ledger.test") as client:
            signup = client.post("/api/auth/register", json={**credentials, "name": "복원 테스트"})
            self.assertTrue(signup.is_success, signup.text)
            old_session = client.cookies[COOKIE]
            unused_invite = client.post("/api/invites", json={}).json()["code"]
            accepted_invite = client.post("/api/invites", json={}).json()["code"]
            member_payload = {
                "email": "member@example.test", "password": "sample-only-password", "name": "구성원",
            }
            with TestClient(create_app(self.live), base_url="https://ledger.test") as member:
                joined = member.post("/api/auth/register", json={
                    **member_payload, "invite_code": accepted_invite,
                })
                self.assertEqual(joined.status_code, 201, joined.text)
            created = client.post("/api/entries", json={
                "client_id": "restore-case", "transaction_date": "2026-11-28",
                "kind": "expense", "amount_krw": 13000, "account": "현금", "category": "식비",
            })
            self.assertEqual(created.status_code, 201, created.text)
            subprocess.run([sys.executable, backup_tool, "create", self.live, self.snapshot], check=True)
        subprocess.run([sys.executable, backup_tool, "restore", self.snapshot, self.restored], check=True)
        with closing(sqlite3.connect(self.snapshot)) as snapshot, closing(sqlite3.connect(self.restored)) as restored:
            self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM sessions").fetchone(), (2,))
            self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM invites").fetchone(), (2,))
            self.assertEqual(restored.execute("SELECT COUNT(*) FROM sessions").fetchone(), (0,))
            self.assertEqual(restored.execute("SELECT accepted_by FROM invites").fetchall(), [(joined.json()["id"],)])
        with TestClient(create_app(self.restored), base_url="https://ledger.test") as client:
            client.cookies.set(COOKIE, old_session)
            self.assertEqual(client.get("/api/me").status_code, 401)
            rejected = client.post("/api/auth/register", json={
                **member_payload, "email": "new-member@example.test", "invite_code": unused_invite,
            })
            self.assertEqual(rejected.status_code, 410, rejected.text)
            login = client.post("/api/auth/login", json=credentials)
            self.assertTrue(login.is_success, login.text)
            self.assertEqual(login.json()["household_id"], signup.json()["household_id"])
            self.assertIn(joined.json()["id"], {row["id"] for row in client.get("/api/members").json()})
            entries = client.get("/api/entries?month=2026-11").json()
            self.assertEqual([row["id"] for row in entries], [created.json()["id"]])
            self.assertEqual(client.get("/api/summary?month=2026-11").json()["net_expense_krw"], 13000)
