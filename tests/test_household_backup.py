import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from ledger.auth import COOKIE, digest
from ledger.server import create_app


BACKUP = Path(__file__).resolve().parents[1] / "tools" / "backup.py"
PASSWORD = "synthetic-password-123"
EMPTY_TABLES = (
    "sessions", "invites", "invite_rejoin_grants", "recovery_codes", "auth_attempts",
    "exchange_previews",
)


class HouseholdBackupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        self.live = directory / "live.sqlite3"
        self.archive = directory / "household.sqlite3"
        self.restored = directory / "restored.sqlite3"

    @staticmethod
    def client(path):
        return TestClient(create_app(path), base_url="https://ledger.test")

    def checked(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json() if response.content else None

    def register(self, client, name, invite=None):
        fields = {"email": f"{name}@example.test", "password": PASSWORD, "name": name}
        if invite:
            fields["invite_code"] = invite
        return self.checked(client.post("/api/auth/register", json=fields), 201)

    def invite(self, client):
        return self.checked(client.post("/api/invites", json={}), 201)["code"]

    def entry(self, client, key, **fields):
        return self.checked(client.post("/api/entries", json={
            "client_id": key, "transaction_date": "2026-11-28", "kind": "expense",
            "amount_krw": 30000, "account": "통장", "category": "식비", **fields,
        }), 201)

    def command(self, action, source, destination, household):
        return subprocess.run([
            sys.executable, BACKUP, action, source, destination, "--household-id", household,
        ], capture_output=True, text=True)

    def check_command(self, action, source, destination, household):
        result = self.command(action, source, destination, household)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_scoped_new_path_restore_preserves_financial_data_and_membership(self):
        outside = "sibling-household-synthetic"
        discarded = "sibling-deleted-record-synthetic"
        draft = "uncommitted-preview-synthetic"
        with self.client(self.live) as owner, self.client(self.live) as former, self.client(self.live) as other:
            family = self.register(owner, "owner")
            member = self.register(former, "former", self.invite(owner))
            sibling = self.register(other, outside)
            old_session = owner.cookies[COOKIE]
            recovery = self.checked(owner.post("/api/auth/recovery-code", json={"password": PASSWORD}))["code"]
            self.checked(owner.put("/api/assets", json={
                "name": "통장", "kind": "bank", "opening_balance_krw": 250000,
            }))
            self.checked(owner.put("/api/budgets", json={
                "month": "2026-11", "category": "식비", "amount_krw": 50000,
            }))
            purchase = self.entry(former, "purchase", payer_id=family["id"], merchant="가상 시장")
            self.assertRegex(purchase["recorded_at"], r"^\d{4}-\d\d-\d\dT.*Z$")
            transfer = self.entry(owner, "transfer", kind="transfer", amount_krw=100000, counter_account="저축")
            refund = self.entry(owner, "refund", kind="refund", original_entry_id=purchase["id"],
                                amount_krw=5000, transaction_date="2026-12-02")
            deleted = self.entry(former, "deleted")
            self.checked(former.delete(
                f"/api/entries/{deleted['id']}", headers={"If-Match": f'"{deleted["revision"]}"'},
            ), 204)
            self.checked(owner.delete(f"/api/members/{member['id']}"), 204)
            old_invite = self.invite(owner)
            outside_entry = self.entry(other, "other", memo=outside)
            self.assertEqual(other.patch(f"/api/entries/{purchase['id']}", json={"memo": "changed"}).status_code, 404)
            self.assertEqual(other.get("/api/backups").status_code, 404)
            self.assertEqual([row["id"] for row in self.checked(other.get("/api/entries?month=2026-11"))],
                             [outside_entry["id"]])
            import_rows = [{
                "row": 2, "transaction_date": "2026-12-04", "kind": "income", "account": "통장",
                "category": "급여", "amount_krw": 20000,
            }]
            preview = self.checked(owner.post("/api/exchange/preview", json={
                "source": "a" * 64, "rows": import_rows, "separate": True,
            }))
            selection = {"preview_id": preview["preview_id"], "rows": [2]}
            import_result = self.checked(owner.post("/api/exchange/commit", json=selection))
            self.checked(owner.post("/api/exchange/preview", json={
                "source": "b" * 64, "rows": [import_rows[0] | {"memo": draft}], "separate": True,
            }))
            november = self.checked(owner.get("/api/entries?month=2026-11"))
            december = self.checked(owner.get("/api/entries?month=2026-12"))
            self.assertEqual({row["id"] for row in november}, {purchase["id"], transfer["id"]})
            self.assertEqual(len(december), 2)
            assets = self.checked(owner.get("/api/assets?as_of=2026-12-31"))
            budgets = self.checked(owner.get("/api/budgets?month=2026-11"))
            self.assertEqual(budgets[0]["spent_krw"], 30000)

            household_id = family["household_id"]
            with closing(sqlite3.connect(self.live)) as live, live:
                live.execute("PRAGMA secure_delete=OFF")
                live.execute("CREATE TABLE discarded(label TEXT)")
                live.execute("INSERT INTO discarded VALUES(?)", (discarded,))
                live.execute("DROP TABLE discarded")
                sibling_hash = live.execute("SELECT password_hash FROM users WHERE id=?", (sibling["id"],)).fetchone()[0]
            self.assertIn(discarded.encode(), self.live.read_bytes())
            # The backup reads the committed WAL snapshot while a writer is active.
            with closing(sqlite3.connect(self.live)) as writer, writer:
                writer.execute("UPDATE entries SET amount_krw=999999 WHERE id=?", (purchase["id"],))
                self.check_command("create-household", self.live, self.archive, household_id)
                writer.rollback()
            self.assertEqual(other.get(f"/backups/{self.archive.name}").status_code, 404)

        self.check_command("restore-household", self.archive, self.restored, household_id)
        for path in (self.archive, self.restored):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            for secret in (outside, sibling["id"], sibling["household_id"], sibling_hash, discarded, draft,
                           digest(recovery), digest(old_invite), digest(old_session)):
                self.assertNotIn(secret.encode(), path.read_bytes())
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(db.execute("SELECT id FROM households").fetchall(), [(household_id,)])
                self.assertEqual(db.execute("SELECT user_id FROM revoked_members").fetchall(), [(member["id"],)])
                self.assertEqual(db.execute("SELECT deleted FROM entries WHERE id=?", (deleted["id"],)).fetchone(), (1,))
                for table in EMPTY_TABLES:
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (0,), table)

        with self.client(self.restored) as owner, self.client(self.restored) as former:
            owner.cookies.set(COOKIE, old_session)
            self.assertEqual(owner.get("/api/me").status_code, 401)
            for email in ("former", outside):
                self.assertEqual(former.post("/api/auth/login", json={
                    "email": f"{email}@example.test", "password": PASSWORD,
                }).status_code, 401)
            self.checked(owner.post("/api/auth/login", json={"email": "owner@example.test", "password": PASSWORD}))
            self.assertEqual(self.checked(owner.get("/api/members")), [
                {"id": family["id"], "name": "owner", "role": "owner"},
            ])
            self.assertEqual(self.checked(owner.get("/api/entries?month=2026-11")), november)
            self.assertEqual(self.checked(owner.get("/api/entries?month=2026-12")), december)
            self.assertEqual(next(row for row in december if row["id"] == refund["id"])["original_entry_id"], purchase["id"])
            self.assertEqual(self.checked(owner.get("/api/summary?month=2026-11"))["net_expense_krw"], 30000)
            self.assertEqual(self.checked(owner.get("/api/summary?month=2026-11"))["transfers_krw"], 100000)
            self.assertEqual(self.checked(owner.get("/api/summary?month=2026-12"))["net_expense_krw"], -5000)
            self.assertEqual(self.checked(owner.get("/api/assets?as_of=2026-12-31")), assets)
            self.assertEqual(self.checked(owner.get("/api/budgets?month=2026-11")), budgets)
            self.assertEqual(self.checked(owner.post("/api/exchange/commit", json=selection)), import_result)
            self.assertEqual(former.post("/api/auth/register", json={
                "name": "former", "email": "former@example.test", "password": PASSWORD, "invite_code": old_invite,
            }).status_code, 410)
            rejoined = self.register(former, "former", self.invite(owner))
            self.assertEqual(rejoined["id"], member["id"])
            purchase_url = f"/api/entries/{purchase['id']}"
            restored_purchase = self.checked(former.get(purchase_url))
            edited = former.patch(
                purchase_url, headers={"If-Match": f'"{restored_purchase["revision"]}"'},
                json={"memo": "still authored"},
            )
            self.assertEqual(edited.status_code, 200, edited.text)

    def test_refuses_existing_targets_wrong_household_and_whole_database(self):
        with self.client(self.live) as owner:
            household = self.register(owner, "owner")["household_id"]
        result = self.command("create-household", self.live, self.archive, "missing")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(self.archive.exists())
        result = self.command("restore-household", self.live, self.restored, household)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(self.restored.exists())
        self.check_command("create-household", self.live, self.archive, household)
        for action in ("create", "restore"):
            result = subprocess.run([
                sys.executable, BACKUP, action, self.archive, self.restored,
            ], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(self.restored.exists())
        result = self.command("restore-household", self.archive, self.restored, "missing")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(self.restored.exists())
        journal = Path(str(self.restored) + "-wal")
        journal.write_bytes(b"unfinished")
        result = self.command("restore-household", self.archive, self.restored, household)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(self.restored.exists())
        self.assertEqual(journal.read_bytes(), b"unfinished")
        journal.unlink()
        self.restored.write_bytes(b"existing")
        result = self.command("restore-household", self.archive, self.restored, household)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.restored.read_bytes(), b"existing")

    def test_refuses_cross_household_reference_even_when_source_foreign_keys_pass(self):
        with self.client(self.live) as owner, self.client(self.live) as other:
            household = self.register(owner, "owner")["household_id"]
            sibling = self.register(other, "sibling")
            entry = self.entry(owner, "purchase")
        with closing(sqlite3.connect(self.live)) as db, db:
            db.execute("INSERT INTO entry_details VALUES(?,?,?,'[]',NULL)", (entry["id"], sibling["id"], ""))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        result = self.command("create-household", self.live, self.archive, household)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(self.archive.exists())

    def test_refuses_archive_with_rows_outside_selected_household(self):
        with self.client(self.live) as owner:
            household = self.register(owner, "owner")["household_id"]
            category = self.checked(owner.get("/api/categories"))[0]
        self.check_command("create-household", self.live, self.archive, household)
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("INSERT INTO planning_category_paths VALUES(?,?,?,?)", (
                "elsewhere", category["kind"], category["path"], category["id"],
            ))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        result = self.command("restore-household", self.archive, self.restored, household)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertFalse(self.restored.exists())

    def test_server_rejects_archive_before_changing_it(self):
        with self.client(self.live) as owner:
            household = self.register(owner, "owner")["household_id"]
        self.check_command("create-household", self.live, self.archive, household)
        original = self.archive.read_bytes()
        with self.assertRaisesRegex(ValueError, "가구 백업"):
            with self.client(self.archive):
                self.fail("The archive was started as a live database")
        self.assertEqual(self.archive.read_bytes(), original)
        for suffix in ("-wal", "-shm", "-journal"):
            self.assertFalse(Path(str(self.archive) + suffix).exists())

    def test_scoped_restore_keeps_import_batches_in_commit_order(self):
        batches = []
        with self.client(self.live) as owner:
            household = self.register(owner, "owner")["household_id"]
            for size in (1, 2, 3):
                rows = [{
                    "row": number, "transaction_date": "2026-11-28", "kind": "expense",
                    "account": "통장", "category": "식비", "amount_krw": size * 1000 + number,
                } for number in range(2, 2 + size)]
                preview = self.checked(owner.post("/api/exchange/preview", json={
                    "source": str(size) * 64, "rows": rows, "separate": True,
                }))
                result = self.checked(owner.post("/api/exchange/commit", json={
                    "preview_id": preview["preview_id"], "rows": [row["row"] for row in rows],
                }))
                batches.append(result["batch_id"])
            first = self.checked(owner.get("/api/exchange/batches"))["batches"][-1]
            self.checked(owner.post("/api/exchange/undo/" + batches[0], json={}))

        # A usable household index can return rows in a different order than commit time.
        with closing(sqlite3.connect(self.live)) as db, db:
            db.execute("CREATE INDEX by_batch_size ON exchange_batches(household_id, added DESC)")
        self.check_command("create-household", self.live, self.archive, household)
        self.check_command("restore-household", self.archive, self.restored, household)
        for path in (self.archive, self.restored):
            with closing(sqlite3.connect(path)) as db:
                ids = [row[0] for row in db.execute("SELECT id FROM exchange_batches ORDER BY rowid")]
                self.assertEqual(ids, batches)
        with self.client(self.restored) as owner:
            self.checked(owner.post("/api/auth/login", json={"email": "owner@example.test", "password": PASSWORD}))
            history = self.checked(owner.get("/api/exchange/batches"))["batches"]
            self.assertEqual([batch["batch_id"] for batch in history], list(reversed(batches)))
            self.assertEqual(history[-1], first | {"undone": True})
            undo = owner.post("/api/exchange/undo/" + history[0]["batch_id"], json={})
            self.assertEqual(self.checked(undo), {"removed": 3})
            summary = self.checked(owner.get("/api/summary?month=2026-11"))
            self.assertEqual((summary["transaction_count"], summary["net_expense_krw"]), (2, 4005))

    def test_restores_a_legacy_entry_with_unknown_recording_time(self):
        with self.client(self.live) as owner:
            household = self.register(owner, "owner")["household_id"]
            entry = self.entry(owner, "old-entry")
        with closing(sqlite3.connect(self.live)) as db, db:
            db.execute("DROP TABLE debit_card_links")
            db.execute("ALTER TABLE entries DROP COLUMN debit_bank_account")
            db.execute("ALTER TABLE entries DROP COLUMN recorded_at")
            db.execute("PRAGMA user_version=2")

        self.check_command("create-household", self.live, self.archive, household)
        self.check_command("restore-household", self.archive, self.restored, household)
        with closing(sqlite3.connect(self.live)) as original, closing(sqlite3.connect(self.restored)) as restored:
            self.assertEqual(original.execute("PRAGMA user_version").fetchone(), (2,))
            self.assertEqual(restored.execute("SELECT id,recorded_at FROM entries").fetchall(), [(entry["id"], None)])

    def test_restores_version_three_household_archive(self):
        with self.client(self.live) as owner:
            household = self.register(owner, "owner")["household_id"]
            entry = self.entry(owner, "old-entry")
        self.check_command("create-household", self.live, self.archive, household)
        with closing(sqlite3.connect(self.archive)) as db, db:
            db.execute("DROP TABLE debit_card_links")
            db.execute("ALTER TABLE entries DROP COLUMN debit_bank_account")
            db.execute("PRAGMA user_version=3")

        self.check_command("restore-household", self.archive, self.restored, household)
        with closing(sqlite3.connect(self.restored)) as db:
            self.assertEqual(db.execute(
                "SELECT id,recorded_at,debit_bank_account FROM entries"
            ).fetchall(), [(entry["id"], entry["recorded_at"], None)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM debit_card_links").fetchone(), (0,))

    def test_restores_debit_links_without_rebinding_old_purchases_and_refunds(self):
        with self.client(self.live) as owner, self.client(self.live) as other:
            household = self.register(owner, "owner")["household_id"]
            self.register(other, "other")
            for client, bank in ((owner, "기존 통장"), (owner, "새 통장"), (other, "sibling-bank-marker")):
                self.checked(client.put("/api/assets", json={
                    "name": bank, "kind": "bank", "opening_balance_krw": 100000,
                }))
            card = {"name": "체크카드", "kind": "debit_card", "opening_balance_krw": 0}
            self.checked(owner.put("/api/assets", json=card | {"linked_bank_account": "기존 통장"}))
            self.checked(other.put("/api/assets", json=card | {"linked_bank_account": "sibling-bank-marker"}))
            purchase = self.entry(owner, "debit-purchase", account="체크카드")
            self.checked(owner.put("/api/assets", json=card | {"linked_bank_account": "새 통장"}))
            refund = self.entry(owner, "debit-refund", kind="refund", original_entry_id=purchase["id"],
                                amount_krw=5000, transaction_date="2026-12-02")
            expected = self.checked(owner.get("/api/assets?as_of=2026-12-31"))
        self.check_command("create-household", self.live, self.archive, household)
        self.check_command("restore-household", self.archive, self.restored, household)
        for path in (self.archive, self.restored):
            self.assertNotIn(b"sibling-bank-marker", path.read_bytes())
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT household_id,name,bank_account FROM debit_card_links").fetchall(),
                                 [(household, "체크카드", "새 통장")])
                targets = dict(db.execute("SELECT id,debit_bank_account FROM entries"))
                self.assertEqual(targets, {purchase["id"]: "기존 통장", refund["id"]: "기존 통장"})
        with self.client(self.restored) as owner:
            self.checked(owner.post("/api/auth/login", json={"email": "owner@example.test", "password": PASSWORD}))
            self.assertEqual(self.checked(owner.get("/api/assets?as_of=2026-12-31")), expected)
            self.entry(owner, "debit-next", account="체크카드", amount_krw=10000, transaction_date="2026-12-03")
            balances = self.checked(owner.get("/api/assets?as_of=2026-12-31"))["assets"]
            self.assertEqual({row["name"]: row["balance_krw"] for row in balances if row["kind"] == "bank"},
                             {"기존 통장": 75000, "새 통장": 90000})

    def test_refuses_debit_posting_to_another_households_bank(self):
        with self.client(self.live) as owner, self.client(self.live) as other:
            household = self.register(owner, "owner")["household_id"]
            self.register(other, "other")
            self.checked(other.put("/api/assets", json={
                "name": "다른 가구 통장", "kind": "bank", "opening_balance_krw": 100000,
            }))
            purchase = self.entry(owner, "purchase")
        with closing(sqlite3.connect(self.live)) as db, db:
            db.execute("UPDATE entries SET debit_bank_account=? WHERE id=?", ("다른 가구 통장", purchase["id"]))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        result = self.command("create-household", self.live, self.archive, household)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("체크카드", result.stderr)
        self.assertFalse(self.archive.exists())
