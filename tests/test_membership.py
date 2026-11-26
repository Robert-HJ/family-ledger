import sqlite3
import tempfile
import unittest
from pathlib import Path
from time import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from ledger.server import create_app
from tools.backup import copy_ledger


class MembershipTests(unittest.TestCase):
    password = "safe test password"
    month = "2026-11"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = create_app(Path(tmp.name) / "membership.sqlite3")
        self.owner = self.client()
        self.owner_id = self.register(self.owner, "owner")["id"]
        self.member = self.client()
        self.original_invite = self.invite(self.owner)
        self.member_id = self.register(self.member, "member", self.original_invite)["id"]

    def client(self, app=None):
        client = TestClient(app or self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        return client

    def invite(self, owner):
        response = owner.post("/api/invites", json={})
        self.assertEqual(response.status_code, 201)
        return response.json()["code"]

    def register_response(self, client, label, invite=None):
        return client.post("/api/auth/register", json={
            "email": f"{label}@example.test", "name": label, "password": self.password,
            **({"invite_code": invite} if invite else {}),
        })

    def register(self, client, label, invite=None):
        response = self.register_response(client, label, invite)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def login(self, client, label):
        return client.post("/api/auth/login", json={
            "email": f"{label}@example.test", "password": self.password,
        })

    def leave(self, client, **fields):
        return client.post("/api/me/leave", json={"password": self.password, "confirm": True} | fields)

    def expense(self, client, client_id, **fields):
        response = client.post("/api/entries", json={
            "client_id": client_id, "kind": "expense", "transaction_date": f"{self.month}-01",
            "category": "식비", "account": "공동 카드", "amount_krw": 3000,
        } | fields)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_leave_requires_current_session_password_and_confirmation(self):
        self.assertEqual(self.leave(self.client()).status_code, 401)
        self.assertEqual(self.leave(self.member, password="wrong password").status_code, 403)
        self.assertEqual(self.leave(self.member, confirm=False).status_code, 422)
        self.assertEqual(self.leave(self.member, confirm=1).status_code, 422)
        self.assertEqual(self.member.post("/api/me/leave", json={"password": self.password}).status_code, 422)
        self.assertEqual(self.member.get("/api/me").json()["id"], self.member_id)
        response = self.leave(self.owner)
        self.assertEqual(response.status_code, 409)
        self.assertIn("관리자", response.json()["detail"])
        self.assertEqual(self.owner.get("/api/me").json()["id"], self.owner_id)

    def test_leave_revokes_all_sessions_and_recovery_and_preserves_ledger_identities(self):
        second_session = self.client()
        self.assertEqual(self.login(second_session, "member").status_code, 200)
        recovery = self.member.post("/api/auth/recovery-code", json={"password": self.password})
        self.assertEqual(recovery.status_code, 200)
        written = self.expense(self.member, "member-created")
        paid = self.expense(self.owner, "member-paid", payer_id=self.member_id, amount_krw=2000)
        lost_cookie = dict(self.member.cookies)

        response = self.leave(self.member)
        self.assertEqual(response.status_code, 204, response.text)
        self.assertIn("max-age=0", response.headers["set-cookie"].lower())
        self.member.cookies.update(lost_cookie)
        for client in (self.member, second_session):
            self.assertEqual(client.get("/api/me").status_code, 401)
            self.assertEqual(client.get(f"/api/entries?month={self.month}").status_code, 401)
        self.assertEqual(self.login(self.member, "member").status_code, 401)
        self.assertEqual(self.client().post("/api/auth/recover", json={
            "email": "member@example.test", "password": "changed test password", "code": recovery.json()["code"],
        }).status_code, 400)
        self.assertEqual([member["id"] for member in self.owner.get("/api/members").json()], [self.owner_id])
        history = {entry["id"]: entry for entry in self.owner.get(f"/api/entries?month={self.month}").json()}
        self.assertEqual(history[written["id"]]["author_id"], self.member_id)
        self.assertEqual(history[paid["id"]]["payer_id"], self.member_id)
        self.assertEqual(history[paid["id"]]["payer_name"], "member")
        self.assertEqual(self.owner.get(f"/api/summary?month={self.month}").json()["net_expense_krw"], 5000)
        self.register(self.client(), "member", self.invite(self.owner))
        for client in (self.member, second_session):
            self.assertEqual(client.get("/api/me").status_code, 401)

    def test_rejoins_with_a_new_invite_to_the_same_household(self):
        self.assertEqual(self.leave(self.member).status_code, 204)
        self.assertEqual(self.register_response(self.member, "member").status_code, 409)
        self.assertEqual(self.register_response(self.member, "member", self.original_invite).status_code, 410)
        outsider = self.client()
        self.register(outsider, "outsider")
        self.assertEqual(self.register_response(self.member, "member", self.invite(outsider)).status_code, 409)
        rejoined = self.register(self.member, "member", self.invite(self.owner))
        self.assertEqual(rejoined["id"], self.member_id)
        self.assertEqual(rejoined["role"], "member")
        self.assertEqual(self.member.get("/api/me").json()["id"], self.member_id)

    def test_rejoining_requires_a_code_from_the_current_revocation_even_in_the_same_second(self):
        now = int(time())
        with patch("ledger.auth.time") as clock:
            clock.time.return_value = now
            before_leave = self.invite(self.owner)
            unused_before_leave = self.invite(self.owner)
            self.assertEqual(self.leave(self.member).status_code, 204)
            self.assertEqual(self.register_response(self.member, "member", before_leave).status_code, 409)
            self.register(self.client(), "new-member", before_leave)

            first_return = self.invite(self.owner)
            from_first_revocation = self.invite(self.owner)
            self.assertEqual(self.register(self.member, "member", first_return)["id"], self.member_id)
            self.assertEqual(self.owner.delete(f"/api/members/{self.member_id}").status_code, 204)
            for old_code in (unused_before_leave, from_first_revocation):
                self.assertEqual(self.register_response(self.member, "member", old_code).status_code, 409)
            self.register(self.client(), "another-new-member", from_first_revocation)
            fresh = self.invite(self.owner)
            self.assertEqual(self.register(self.member, "member", fresh)["id"], self.member_id)

    def test_additive_upgrade_preserves_unused_old_codes_for_new_members_only(self):
        self.assertEqual(self.leave(self.member).status_code, 204)
        old_code = self.invite(self.owner)
        source = self.app.state.db_path
        for version in (0, 1, 2):
            with self.subTest(version=version):
                legacy = source.with_name(f"legacy-{version}.sqlite3")
                with sqlite3.connect(source) as src, sqlite3.connect(legacy) as dst:
                    src.backup(dst)
                    dst.execute("DROP TABLE IF EXISTS invite_rejoin_grants")
                    dst.execute(f"PRAGMA user_version={version}")
                app = create_app(legacy)
                owner = self.client(app)
                owner.cookies.update(dict(self.owner.cookies))
                member = self.client(app)
                self.assertEqual(self.register_response(member, "member", old_code).status_code, 409)
                self.register(self.client(app), "new-member", old_code)
                self.assertEqual(self.register(member, "member", self.invite(owner))["id"], self.member_id)

    def test_restore_removes_unconsumed_invites_and_rejoin_grants(self):
        self.assertEqual(self.leave(self.member).status_code, 204)
        before_restore = self.invite(self.owner)
        source = self.app.state.db_path
        restored = source.with_name("restored.sqlite3")
        copy_ledger(source, restored, restore=True)
        with sqlite3.connect(restored) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM invite_rejoin_grants").fetchone(), (0,))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        app = create_app(restored)
        member = self.client(app)
        self.assertEqual(self.register_response(member, "member", before_restore).status_code, 410)
        owner = self.client(app)
        self.assertEqual(self.login(owner, "owner").status_code, 200)
        self.assertEqual(self.register(member, "member", self.invite(owner))["id"], self.member_id)

    def test_consumed_and_expired_invites_do_not_leave_rejoin_grants(self):
        now = int(time())
        with patch("ledger.auth.time") as clock:
            clock.time.return_value = now
            self.assertEqual(self.leave(self.member).status_code, 204)
            expired = self.invite(self.owner)
            consumed = self.invite(self.owner)
            self.register(self.client(), "new-member", consumed)
            self.assertEqual(self.register_response(self.member, "member", consumed).status_code, 410)
            with sqlite3.connect(self.app.state.db_path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM invite_rejoin_grants").fetchone(), (1,))
            clock.time.return_value = now + 3 * 24 * 60 * 60 + 1
            self.assertEqual(self.register_response(self.member, "member", expired).status_code, 410)
            fresh = self.invite(self.owner)
            with sqlite3.connect(self.app.state.db_path) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM invite_rejoin_grants").fetchone(), (1,))
            self.assertEqual(self.register(self.member, "member", fresh)["id"], self.member_id)
