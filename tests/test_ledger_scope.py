"""Exercise personal and shared partitions with the same authenticated identity."""
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest.mock import patch

from fastapi.testclient import TestClient

from ledger.auth import COOKIE, digest, limit_auth_requests
from ledger.server import create_app
from ledger.storage import connection, open_db
from tools.backup import copy_household, copy_ledger

PASSWORD = "virtual-ledger-password"
EXPENSE = {"client_id": "same-id", "kind": "expense", "transaction_date": "2026-11-01",
           "amount_krw": 900, "category": "식비", "account": "카드"}


class LedgerScopeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name, "ledger.db")
        self.app = create_app(self.path)
        self.owner = self.client()
        self.shared = self.register(self.owner, "owner")
        self.member = self.client()
        code = self.owner.post("/api/invites", json={}).raise_for_status().json()["code"]
        self.member_profile = self.register(self.member, "member", invite_code=code)

    def client(self, app=None):
        client = TestClient(app or self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        return client

    def register(self, client, name, **fields):
        return client.post("/api/auth/register", json={
            "name": name, "email": name + "@example.test", "password": PASSWORD, **fields,
        }).raise_for_status().json()

    def login(self, client, name):
        return client.post("/api/auth/login", json={"email": name + "@example.test", "password": PASSWORD})

    @staticmethod
    def header(profile):
        return {"X-Ledger-Context": profile["id"] + "/" + profile["household_id"]}

    def switch(self, client, scope):
        profile = client.get("/api/me").raise_for_status().json()
        response = client.post("/api/me/ledger", json={"scope": scope}, headers=self.header(profile))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["ledger_scope"], scope)
        return response.json()

    def test_same_identity_uses_distinct_partitions_and_sessions(self):
        self.assertEqual(self.shared.get("ledger_scope"), "shared")
        self.assertIs(self.shared.get("shared_available"), True)
        shared_entry = self.owner.post("/api/entries", json=EXPENSE).raise_for_status().json()
        second = self.client()
        self.login(second, "owner").raise_for_status()
        personal = self.switch(self.owner, "personal")
        self.assertEqual(personal["id"], self.shared["id"])
        self.assertNotEqual(personal["household_id"], self.shared["household_id"])
        self.assertEqual(self.switch(self.owner, "personal"), personal)
        self.assertEqual(second.get("/api/me").json(), self.shared)
        self.assertEqual(self.owner.get("/api/entries?month=2026-11").json(), [])
        private_entry = self.owner.post("/api/entries", json=EXPENSE | {"memo": "private-only"}).raise_for_status().json()
        self.assertNotEqual(private_entry["id"], shared_entry["id"])
        self.assertEqual(self.owner.get("/api/entries/" + shared_entry["id"]).status_code, 404)
        self.assertEqual(self.owner.get("/api/members").json(), [{"id": personal["id"], "name": "owner", "role": "owner"}])
        self.assertEqual(self.owner.post("/api/invites", json={}).status_code, 403)
        self.assertEqual(self.owner.delete("/api/members/" + self.member_profile["id"]).status_code, 403)
        self.assertEqual(self.owner.post("/api/me/leave", json={"password": PASSWORD, "confirm": True}).status_code, 403)
        self.assertEqual(self.owner.post("/api/entries", json=EXPENSE | {
            "client_id": "other", "payer_id": self.member_profile["id"]}).status_code, 422)
        self.owner.put("/api/assets", json={"name": "private-bank", "kind": "bank",
                                            "opening_balance_krw": 10}).raise_for_status()
        self.owner.put("/api/budgets", json={"month": "2026-11", "category": "", "amount_krw": 5000}).raise_for_status()
        self.assertIn("private-only", self.owner.get("/api/exchange/export.csv").text)
        for other in (self.member, second):
            self.assertEqual(other.get("/api/entries?month=2026-11").json(), [shared_entry])
            self.assertEqual(other.get("/api/entries/" + private_entry["id"]).status_code, 404)
            self.assertEqual(other.get("/api/budgets?month=2026-11").json(), [])
            self.assertEqual(other.get("/api/assets/options").json(), {})
            self.assertNotIn("private-only", other.get("/api/exchange/export.csv").text)
        self.assertEqual(self.switch(self.owner, "shared"), self.shared)
        self.assertEqual(self.owner.get("/api/entries?month=2026-11").json(), [shared_entry])
        member_private = self.switch(self.member, "personal")
        self.assertNotEqual(member_private["household_id"], personal["household_id"])
        self.assertEqual(member_private["role"], "owner")
        self.assertEqual(self.member.get("/api/entries?month=2026-11").json(), [])

    def test_stale_context_cannot_switch_post_or_commit_workbook_into_shared(self):
        personal = self.switch(self.owner, "personal")
        row = EXPENSE.copy()
        del row["client_id"]
        preview = self.owner.post("/api/exchange/preview", json={
            "source": "a" * 64, "separate": True, "rows": [dict(row=2, **row)],
        }).raise_for_status().json()
        selection = {"preview_id": preview["preview_id"], "rows": [2]}
        self.switch(self.owner, "shared")
        for url, data in (("/api/me/ledger", {"scope": "shared"}), ("/api/entries", EXPENSE),
                          ("/api/exchange/commit", selection)):
            response = self.owner.post(url, headers=self.header(personal), json=data)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.headers.get("X-Ledger-Context-Changed"), "1")
        self.assertEqual(self.owner.post("/api/me/ledger", json={"scope": "personal"}).status_code, 428)
        self.assertEqual(self.owner.post("/api/exchange/commit", json=selection).status_code, 404)
        self.switch(self.owner, "personal")
        self.owner.post("/api/exchange/commit", json=selection).raise_for_status()
        self.assertEqual(len(self.owner.get("/api/exchange/batches").json()["batches"]), 1)
        self.assertEqual(self.member.get("/api/exchange/batches").json()["batches"], [])
        self.assertEqual(self.member.get("/api/exchange/sources").json()["sources"], [])

    def test_shared_revocation_ends_private_sessions_without_exposing_history(self):
        private = self.switch(self.member, "personal")
        entry = self.member.post("/api/entries", json=EXPENSE).raise_for_status().json()
        self.owner.delete("/api/members/" + private["id"]).raise_for_status()
        self.assertEqual(self.member.get("/api/me").status_code, 401)
        self.assertEqual(self.member.post("/api/entries", json=EXPENSE).status_code, 401)
        self.assertEqual(self.owner.get("/api/entries/" + entry["id"]).status_code, 404)
        relogged = self.client()
        login = self.login(relogged, "member")
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(login.json(), private | {"shared_available": False})
        self.assertEqual(relogged.get("/api/entries/" + entry["id"]).json(), entry)
        recovery = relogged.post("/api/auth/recovery-code", json={"password": PASSWORD}).raise_for_status().json()
        shared_entry = self.owner.post("/api/entries", json=EXPENSE | {"memo": "shared-only"}).raise_for_status().json()
        self.assertEqual(relogged.get("/api/entries/" + shared_entry["id"]).status_code, 404)
        self.assertNotIn("shared-only", relogged.get("/api/exchange/export.csv").raise_for_status().text)
        self.assertEqual(relogged.post("/api/invites", json={}).status_code, 403)
        switch = relogged.post("/api/me/ledger", json={"scope": "shared"}, headers=self.header(private))
        self.assertEqual(switch.status_code, 403, switch.text)
        self.assertEqual(relogged.get("/api/me").json()["household_id"], private["household_id"])
        self.assertEqual(self.member.get("/api/me").status_code, 401)
        code = self.owner.post("/api/invites", json={}).raise_for_status().json()["code"]
        rejoined = self.register(self.member, "member", invite_code=code)
        self.assertIs(rejoined["shared_available"], True)
        self.assertEqual(rejoined["ledger_scope"], "shared")
        self.assertEqual(relogged.get("/api/me").status_code, 401)
        obsolete = relogged.post("/api/auth/recover", json={
            "email": "member@example.test", "password": PASSWORD, "code": recovery["code"],
        })
        self.assertEqual(obsolete.status_code, 400, obsolete.text)
        self.assertEqual(self.switch(self.member, "personal"), private)
        self.assertEqual(self.member.get("/api/entries/" + entry["id"]).json(), entry)

    def test_personal_owner_can_recover_their_account_after_voluntary_leave(self):
        self.switch(self.member, "personal")
        self.switch(self.member, "shared")
        self.member.post("/api/me/leave", json={"password": PASSWORD, "confirm": True}).raise_for_status()
        login = self.login(self.member, "member")
        self.assertEqual(login.status_code, 200, login.text)
        self.assertEqual(login.json()["ledger_scope"], "personal")
        recovery = self.member.post("/api/auth/recovery-code", json={"password": PASSWORD}).raise_for_status().json()
        credentials = {"email": "member@example.test", "password": "updated private password"}
        self.member.post("/api/auth/recover", json=credentials | {"code": recovery["code"]}).raise_for_status()
        self.assertEqual(self.member.get("/api/me").status_code, 401)
        recovered = self.member.post("/api/auth/login", json=credentials).raise_for_status().json()
        self.assertEqual(recovered, login.json())

    def test_backup_preserves_private_in_full_copy_and_excludes_it_from_shared_archive(self):
        private = self.switch(self.owner, "personal")
        memo = "test-marker-private-ledger"
        self.owner.post("/api/entries", json=EXPENSE | {"memo": memo}).raise_for_status()
        restored = self.path.with_name("full.db")
        copy_ledger(self.path, restored, restore=True)
        client = self.client(create_app(restored))
        client.cookies.update(self.owner.cookies)
        self.assertEqual(client.get("/api/me").status_code, 401)
        self.login(client, "owner").raise_for_status()
        self.assertEqual(self.switch(client, "personal"), private)
        self.assertIn(memo, client.get("/api/exchange/export.csv").text)
        archive = self.path.with_name("shared.db")
        copy_household(self.path, archive, self.shared["household_id"])
        self.assertNotIn(memo.encode(), archive.read_bytes())
        with self.assertRaisesRegex(ValueError, "개인 장부"):
            copy_household(self.path, self.path.with_name("invalid.db"), private["household_id"])
        recovered = self.path.with_name("recovered.db")
        copy_household(archive, recovered, self.shared["household_id"], restore=True)
        client = self.client(create_app(recovered))
        self.login(client, "owner").raise_for_status()
        self.assertNotEqual(self.switch(client, "personal")["household_id"], private["household_id"])
        self.assertNotIn(memo, client.get("/api/exchange/export.csv").text)

    def test_queued_post_rechecks_scope_under_write_lock_even_for_legacy_requests(self):
        self.switch(self.member, "personal")
        started = Event()

        def trace_connection():
            db = open_db(self.path)
            try:
                db.set_trace_callback(lambda sql: started.set() if sql == "BEGIN IMMEDIATE" else None)
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[connection] = trace_connection
        with ThreadPoolExecutor(max_workers=1) as pool:
            with sqlite3.connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                pending = pool.submit(self.member.post, "/api/entries", json=EXPENSE)
                self.assertTrue(started.wait(timeout=5))
                # Simulate a second tab committing a scope switch before the waiting write.
                db.execute("DELETE FROM personal_sessions WHERE digest=?", (digest(self.member.cookies[COOKIE]),))
            response = pending.result()
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.headers.get("X-Ledger-Context-Changed"), "1")
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM entries").fetchone(), (0,))

    def test_pending_recovery_code_cannot_outlive_its_authenticated_session(self):
        self.switch(self.member, "personal")
        checked, resume = Event(), Event()

        def pause_after_limit(*args):
            limit_auth_requests(*args)
            checked.set()
            self.assertTrue(resume.wait(timeout=5))

        other_tab = self.client()
        other_tab.cookies.update(self.member.cookies)
        with patch("ledger.auth.limit_auth_requests", side_effect=pause_after_limit):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pending = pool.submit(self.member.post, "/api/auth/recovery-code", json={"password": PASSWORD})
                try:
                    self.assertTrue(checked.wait(timeout=5))
                    other_tab.post("/api/auth/logout", json={}).raise_for_status()
                finally:
                    resume.set()
                self.assertEqual(pending.result().status_code, 401)
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recovery_codes").fetchone(), (0,))

    def test_missing_private_mapping_table_blocks_recreation_and_backup(self):
        self.switch(self.owner, "personal")
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE personal_ledgers")
        with self.assertRaisesRegex(ValueError, "personal_ledgers"):
            self.client(create_app(self.path)).get("/api/me")
        with self.assertRaisesRegex(ValueError, "personal_ledgers"):
            copy_ledger(self.path, self.path.with_name("damaged.db"))

    def test_v5_upgrade_keeps_registered_identity_session_and_shared_transactions(self):
        previous = self.member.post("/api/entries", json=EXPENSE).raise_for_status().json()
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE IF EXISTS personal_sessions")
            db.execute("DROP TABLE IF EXISTS personal_ledgers")
            db.execute("PRAGMA user_version=5")
        client = self.client(create_app(self.path))
        client.cookies.update(self.member.cookies)
        self.assertEqual(client.get("/api/me").json().get("ledger_scope"), "shared")
        self.assertEqual(client.get("/api/entries?month=2026-11").json(), [previous])
        self.switch(client, "personal")
        self.assertEqual(client.get("/api/entries?month=2026-11").json(), [])
