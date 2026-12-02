"""A contribution has one accounting amount and separate private and family receipts."""
import csv
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from ledger.schema import SCHEMA_VERSION
from ledger.server import create_app
from tools.backup import copy_household, copy_ledger


class ContributionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name, "live.db")
        self.app = create_app(self.path)
        self.owner = self.client()
        self.family = self.register(self.owner, "owner")
        code = self.owner.post("/api/invites", json={}).raise_for_status().json()["code"]
        self.member = self.client()
        self.who = self.register(self.member, "member", invite_code=code)
        self.bank(self.owner, "공동통장", 0)
        self.private = self.switch(self.member, "personal")
        self.bank(self.member, "private bank marker", 500000)
        self.payload = dict(client_id="private retry marker", transaction_date="2026-11-30",
                            amount_krw=300000, personal_account="private bank marker",
                            shared_household_id=self.family["household_id"], shared_account="공동통장",
                            confirmed=True)

    def client(self, app=None):
        client = TestClient(app or self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        return client

    def register(self, client, name, **extra):
        return client.post("/api/auth/register", json=dict(name=name, email=name+"@example.test",
                           password="syntheticpassword", **extra)).raise_for_status().json()

    def login(self, client, name):
        return client.post("/api/auth/login", json=dict(email=name+"@example.test",
                           password="syntheticpassword")).raise_for_status().json()

    @staticmethod
    def header(user):
        return {"X-Ledger-Context": f'{user["id"]}/{user["household_id"]}'}

    def switch(self, client, scope):
        profile = client.get("/api/me").raise_for_status().json()
        return client.post("/api/me/ledger", json={"scope": scope},
                           headers=self.header(profile)).raise_for_status().json()

    def bank(self, client, name, opening, kind="bank"):
        client.put("/api/assets", json=dict(name=name, kind=kind, opening_balance_krw=opening)).raise_for_status()

    def post(self, **changes):
        return self.member.post("/api/contributions", json=self.payload | changes,
                                headers=self.header(self.private))

    def balance(self, client, name, day):
        assets = client.get("/api/assets", params={"as_of": day}).raise_for_status().json()["assets"]
        return next(item["balance_krw"] for item in assets if item["name"] == name)

    def history(self, client, month="2026-11"):
        return client.get("/api/contributions", params={"month": month}).raise_for_status().json()

    def test_paired_balances_and_scoped_exports(self):
        self.bank(self.member, "카드", 0, "credit_card")
        options = self.member.get("/api/contributions/options")
        self.assertEqual(options.status_code, 200, options.text)
        self.assertEqual(options.json(), dict(shared_household_id=self.family["household_id"],
                                              shared_household_name=self.family["household_name"],
                                              shared_accounts=["공동통장"], personal_accounts=["private bank marker"]))
        for client in (self.member, self.owner):
            client.put("/api/budgets", json={"month":"2026-11","category":"","amount_krw":100000}).raise_for_status()
        private = self.post().raise_for_status().json()
        self.assertEqual(self.history(self.member), [private])
        self.assertEqual(self.balance(self.member, "private bank marker", "2026-11-30"), 200000)
        self.assertEqual(self.balance(self.owner, "공동통장", "2026-11-30"), 300000)
        self.assertEqual(self.balance(self.owner, "공동통장", "2026-11-29"), 0)
        shared, = self.history(self.owner)
        self.assertEqual(shared, dict(id=shared["id"], amount_krw=300000, transaction_date="2026-11-30",
                                      shared_account="공동통장"))
        self.assertNotEqual(shared["id"], private["id"])
        for client in (self.member, self.owner):
            report = client.get("/api/summary?month=2026-11").raise_for_status().json()
            self.assertEqual((report["income_krw"], report["net_expense_krw"], report["transaction_count"]), (0,0,0))
            close = client.get("/api/month-close?month=2026-11&as_of=2026-11-30").raise_for_status().json()
            self.assertEqual(close["budgets"][0]["spent_krw"], 0)
            self.assertEqual(close["entries"], [])
            self.assertEqual(client.get("/api/entries/"+private["id"]).status_code, 404)
            csv_text = client.get("/api/exchange/export.csv").raise_for_status().content.decode("utf-8-sig")
            csv_rows = list(csv.reader(StringIO(csv_text)))
            book = load_workbook(BytesIO(client.get("/api/exchange/export.xlsx").raise_for_status().content),
                                 read_only=True)
            self.addCleanup(book.close)
            excel_rows = list(book.active.values)
            self.assertEqual(len(csv_rows), 2)
            self.assertEqual(len(excel_rows), 2)
            self.assertEqual(excel_rows[1][5], 300000)
            self.assertIn("공동 분담금", csv_rows[1])
            if client is self.owner:
                for marker in (private["id"], self.private["household_id"], "private bank marker", "private retry marker"):
                    self.assertNotIn(marker, str(excel_rows)+csv_text)
            else:
                self.assertIn("private bank marker", csv_rows[1])

    def test_correct_across_month_cancel_and_replay_without_reposting(self):
        result = self.post()
        self.assertEqual(result.status_code, 201, result.text)
        private = result.json()
        self.assertEqual(self.post().json(), private)
        self.assertEqual(self.post(amount_krw=1).status_code, 409)
        url = "/api/contributions/"+private["id"]
        correction = self.payload | dict(expected_revision=private["revision"], client_id="edit",
                                         amount_krw=200000, transaction_date="2026-12-01")
        headers = self.header(self.private)
        def edit(**overrides):
            return self.member.put(url, json=correction | overrides, headers=headers)
        current = edit().raise_for_status().json()
        self.assertEqual(edit().json(), current)
        self.assertEqual(self.post().json(), current)
        self.assertEqual(edit(client_id="stale").status_code, 409)
        self.assertEqual(self.history(self.owner), [])
        for client, bank, before, after in ((self.member, "private bank marker", 500000, 300000),
                                            (self.owner, "공동통장", 0, 200000)):
            self.assertEqual(self.balance(client, bank, "2026-11-30"), before)
            self.assertEqual(self.balance(client, bank, "2026-12-01"), after)
        cancel = dict(expected_revision=current["revision"], client_id="cancel", confirmed=True)
        self.assertEqual(self.member.post(url+"/cancel", json=cancel|{"expected_revision":1},
                                         headers=headers).status_code, 409)
        cancelled = self.member.post(url+"/cancel", json=cancel, headers=headers).raise_for_status().json()
        self.assertTrue(cancelled["cancelled"])
        self.assertEqual(self.member.post(url+"/cancel", json=cancel, headers=headers).json(), cancelled)
        self.assertEqual(edit().json(), cancelled)
        self.assertEqual(self.history(self.owner,"2026-12"), [])
        self.assertEqual(self.balance(self.member, "private bank marker", "2026-12-31"), 500000)
        self.assertEqual(self.balance(self.owner, "공동통장", "2026-12-31"), 0)

    def test_membership_confirmation_scope_and_banks(self):
        for changes, status in ((dict(confirmed=False),422), (dict(confirmed=1),422), (dict(memo="private"),422),
                                (dict(shared_household_id="another"),409), (dict(shared_account="unknown"),422),
                                (dict(personal_account="unknown"),422)):
            self.assertEqual(self.post(**changes).status_code, status)
        self.assertEqual(self.member.post("/api/contributions", json=self.payload).status_code, 428)
        self.assertEqual(self.owner.post("/api/contributions", headers=self.header(self.family),
                                         json=self.payload).status_code, 403)
        self.assertEqual(self.balance(self.owner, "공동통장", "2026-11-30"), 0)
        item = self.post().raise_for_status().json()
        self.switch(self.owner,"personal")
        forbidden_cancel = dict(expected_revision=1, client_id="cancel", confirmed=True)
        path = "/api/contributions/"+item["id"]+"/cancel"
        self.assertEqual(self.owner.post(path, json=forbidden_cancel, headers=self.header(
            self.owner.get("/api/me").json())).status_code, 404)
        self.switch(self.owner,"shared")
        self.owner.delete("/api/members/"+self.who["id"]).raise_for_status()
        self.assertEqual(self.post().status_code, 401)
        self.login(self.member,"member")
        self.assertEqual(self.history(self.member), [item])
        self.assertEqual(self.member.get("/api/contributions/options").status_code, 403)
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.member.post(path, json=forbidden_cancel, headers=self.header(self.private)).status_code, 403)
        self.assertEqual(self.balance(self.owner, "공동통장", "2026-11-30"), 300000)
        code = self.owner.post("/api/invites", json={}).raise_for_status().json()["code"]
        self.register(self.member, "member", invite_code=code)
        self.assertEqual(self.switch(self.member, "personal")["household_id"], self.private["household_id"])
        self.assertEqual(self.post().raise_for_status().json(), item)
        self.member.post(path, json=forbidden_cancel, headers=self.header(self.private)).raise_for_status()
        self.assertEqual(self.balance(self.owner, "공동통장", "2026-11-30"), 0)

    def test_concurrent_create_and_revision_conflict(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.post(), range(2)))
        self.assertEqual([r.status_code for r in results], [201,201])
        item = results[0].json()
        self.assertEqual(results[1].json(), item)
        def edit(n):
            return self.member.put("/api/contributions/"+item["id"], headers=self.header(self.private),
                                   json=self.payload|dict(expected_revision=item["revision"],client_id=str(n),amount_krw=n))
        with ThreadPoolExecutor(2) as pool:
            corrections = list(pool.map(edit, (200000, 100000)))
        self.assertEqual(sorted(r.status_code for r in corrections), [200,409])
        amount = next(r.json()["amount_krw"] for r in corrections if r.status_code == 200)
        self.assertEqual(self.balance(self.owner,"공동통장","2026-11-30"), amount)
        self.assertEqual(self.balance(self.member,"private bank marker","2026-11-30"), 500000-amount)

    def test_same_named_banks_remain_separate_and_other_household_cannot_see_or_amend(self):
        self.bank(self.member, "공동통장", 90000)
        item = self.post().raise_for_status().json()
        change = self.payload | dict(client_id="change-bank", expected_revision=1,
                                     personal_account="공동통장", amount_krw=10000)
        url = "/api/contributions/"+item["id"]
        self.member.put(url, json=change, headers=self.header(self.private)).raise_for_status()
        self.assertEqual(self.balance(self.member, "공동통장", "2026-11-30"), 80000)
        self.assertEqual(self.balance(self.member, "private bank marker", "2026-11-30"), 500000)
        self.assertEqual(self.balance(self.owner, "공동통장", "2026-11-30"), 10000)
        outsider = self.client()
        self.register(outsider, "other")
        self.assertEqual(self.history(outsider), [])
        other_profile = self.switch(outsider, "personal")
        self.assertEqual(self.history(outsider), [])
        self.assertEqual(outsider.put(url, json=change, headers=self.header(other_profile)).status_code, 404)
        self.switch(self.member, "shared")
        stale = self.member.put(url, json=change, headers=self.header(self.private))
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.headers.get("X-Ledger-Context-Changed"), "1")

    def test_rollback_after_public_receipt_write_and_replay(self):
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TRIGGER simulate_disk_failure BEFORE INSERT ON personal_contributions
                          BEGIN SELECT RAISE(ABORT, 'second posting failed'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "second posting failed"):
            self.post()
        self.assertEqual(self.history(self.owner), [])
        self.assertEqual(self.balance(self.member, "private bank marker", "2026-11-30"), 500000)
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TRIGGER simulate_disk_failure")
        item = self.post().raise_for_status().json()
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TRIGGER simulate_disk_failure BEFORE UPDATE ON personal_contributions
                          BEGIN SELECT RAISE(ABORT, 'second posting failed'); END""")
        change = self.payload | dict(client_id="edit", expected_revision=1, amount_krw=200000)
        def edit():
            return self.member.put("/api/contributions/"+item["id"], json=change, headers=self.header(self.private))
        with self.assertRaisesRegex(sqlite3.IntegrityError, "second posting failed"):
            edit()
        self.assertEqual(self.balance(self.owner, "공동통장", "2026-11-30"), 300000)
        self.assertEqual(self.history(self.member), [item])
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TRIGGER simulate_disk_failure")
        self.assertEqual(edit().raise_for_status().json()["amount_krw"], 200000)

    def test_active_bank_must_remain_a_bank_for_both_receipts(self):
        self.post().raise_for_status()
        for client, bank in ((self.member, "private bank marker"), (self.owner, "공동통장")):
            change = client.put("/api/assets", json=dict(name=bank, kind="credit_card", opening_balance_krw=0))
            self.assertEqual(change.status_code, 409)
            self.assertEqual(client.get("/api/assets/options").json()[bank], "bank")

    def test_migration_from_version_six_and_refusal_to_replace_missing_receipts(self):
        with sqlite3.connect(self.path) as db:
            for table in ("contribution_requests", "personal_contributions", "contribution_receipts", "card_statements"):
                db.execute("DROP TABLE "+table)
            db.execute("PRAGMA user_version=6")
        upgraded = self.client(create_app(self.path))
        upgraded.cookies.update(self.member.cookies)
        updated = upgraded.post("/api/contributions", json=self.payload, headers=self.header(self.private))
        self.assertEqual(updated.status_code, 201, updated.text)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            db.execute("DROP TABLE contribution_requests")
        with self.assertRaisesRegex(ValueError, "contribution_requests"):
            self.client(create_app(self.path)).get("/api/me")

    def test_restore_refuses_active_contribution_reclassified_as_card(self):
        item = self.post().raise_for_status().json()
        directory = self.path.parent
        snapshot = directory / "household"
        copy_household(self.path, snapshot, self.family["household_id"])
        with sqlite3.connect(snapshot) as db:
            db.execute("UPDATE asset_settings SET kind='credit_card' WHERE name='공동통장'")
        with self.assertRaisesRegex(ValueError, "분담금"):
            copy_household(snapshot, directory / "bad-household", self.family["household_id"], restore=True)
        full = directory / "full"
        copy_ledger(self.path, full)
        with sqlite3.connect(full) as db:
            db.execute("UPDATE asset_settings SET kind='credit_card' WHERE name='private bank marker'")
        with self.assertRaisesRegex(ValueError, "분담금"):
            copy_ledger(full, directory / "bad-full", restore=True)
        cancel = dict(client_id="cancel", expected_revision=item["revision"], confirmed=True)
        self.member.post("/api/contributions/"+item["id"]+"/cancel", json=cancel,
                         headers=self.header(self.private)).raise_for_status()
        self.bank(self.member, "private bank marker", 500000, "cash")
        self.bank(self.owner, "공동통장", 0, "cash")
        copy_ledger(self.path, directory / "valid-full")
        copy_household(self.path, directory / "valid-household", self.family["household_id"])

    def test_restore_rejects_receipt_redirected_to_another_valid_family_bank(self):
        other = self.client()
        other_family = self.register(other, "different")
        self.bank(other, "공동통장", 0)
        self.post().raise_for_status()
        backup = self.path.parent / "backup"
        copy_ledger(self.path, backup)
        with sqlite3.connect(backup) as db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("UPDATE contribution_receipts SET household_id=?", (other_family["household_id"],))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        with self.assertRaisesRegex(ValueError, "분담금"):
            copy_ledger(backup, self.path.parent / "recovered", restore=True)

    def test_full_recovery_retains_pair_and_household_recovery_only_shared_side(self):
        result = self.post()
        self.assertEqual(result.status_code, 201, result.text)
        private = result.json()
        shared = self.history(self.owner)
        directory = self.path.parent
        with self.assertRaisesRegex(ValueError, "개인 장부"):
            copy_household(self.path,directory/"not-created",self.private["household_id"])
        for scoped in (True, False):
            archive, recovered = (directory/f"{prefix}-{scoped}" for prefix in ("archive","recover"))
            def snapshot(src, dst, restore=False):
                if scoped:
                    copy_household(src, dst, self.family["household_id"], restore=restore)
                else:
                    copy_ledger(src, dst, restore=restore)
            snapshot(self.path, archive)
            snapshot(archive, recovered, restore=True)
            app = create_app(recovered)
            owner = self.client(app)
            self.login(owner, "owner")
            self.assertEqual(self.history(owner), shared)
            self.assertEqual(self.balance(owner,"공동통장","2026-11-30"), 300000)
            member = self.client(app)
            self.login(member, "member")
            profile = self.switch(member, "personal")
            if scoped:
                self.assertEqual(self.history(member), [])
                for marker in ("private bank marker","private retry marker",private["id"],self.private["household_id"]):
                    self.assertNotIn(marker.encode(),archive.read_bytes())
            else:
                self.assertEqual(self.history(member),[private])
                self.assertEqual(member.post("/api/contributions",headers=self.header(profile),
                                             json=self.payload).raise_for_status().json(),private)
                cancel = dict(expected_revision=private["revision"],client_id="cancel",confirmed=True)
                member.post("/api/contributions/"+private["id"]+"/cancel", headers=self.header(profile),
                            json=cancel).raise_for_status()
                self.assertEqual(self.balance(owner,"공동통장","2026-11-30"),0)
