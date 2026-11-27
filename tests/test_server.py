import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from ledger.server import create_app


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "ledger.db"
        self.app = create_app(self.path)
        self.owner = self.client()
        self.new_user(self.owner, "owner")

    def client(self, app=None):
        client = TestClient(app or self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        return client

    def new_user(self, client, label, **extra):
        response = client.post(
            "/api/auth/register",
            json={
                "email": f"{label}@example.test",
                "password": "safe test password",
                "name": label,
                **extra,
            },
        )
        self.assertIn(response.status_code, (200, 201), response.text)
        return response.json()

    def entry(self, **fields):
        return dict(
            dict(
                client_id="write-1",
                transaction_date="2026-11-10",
                kind="expense",
                amount_krw=12500,
                category="식비",
                account="가족카드",
            ),
            **fields,
        )

    def test_household_roles_and_one_time_invites(self):
        member, third, outsider = self.client(), self.client(), self.client()
        code = self.owner.post("/api/invites", json={}).json()["code"]
        self.assertEqual(self.new_user(member, "family2", invite_code=code)["role"], "member")
        self.assertEqual(member.post("/api/invites", json={}).status_code, 403)
        self.assertIn(
            third.post(
                "/api/auth/register",
                json={
                    "name": "third",
                    "email": "third@example.test",
                    "password": "long enough pass",
                    "invite_code": code,
                },
            ).status_code,
            (400, 409, 410),
        )
        second_code = self.owner.post("/api/invites", json={}).json()["code"]
        self.new_user(third, "third", invite_code=second_code)
        self.new_user(outsider, "outsider", household_name="다른 집")
        self.assertEqual(len(member.get("/api/members").json()), 3)
        self.assertEqual(len(outsider.get("/api/members").json()), 1)

    def test_expired_invitation(self):
        self.owner.post("/api/invites", json={})
        code = self.owner.post("/api/invites", json={}).json()["code"]
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE invites SET expires_at=0")
        response = self.client().post(
            "/api/auth/register",
            json={
                "name": "time",
                "email": "time@example.test",
                "password": "long enough pass",
                "invite_code": code,
            },
        )
        self.assertIn(response.status_code, (400, 409, 410))

    def test_overlapping_retries_create_one_entry_and_reject_changed_payload(self):
        cookies = dict(self.owner.cookies)

        def post(_):
            client = self.client()
            client.cookies.update(cookies)
            return client.post("/api/entries", json=self.entry())

        with ThreadPoolExecutor(max_workers=4) as executor:
            responses = list(executor.map(post, range(4)))
        self.assertTrue(all(r.is_success for r in responses), [r.text for r in responses])
        self.assertEqual(len({r.json()["id"] for r in responses}), 1)
        recorded = {r.json()["recorded_at"] for r in responses}
        self.assertEqual(len(recorded), 1)
        self.assertIsNotNone(recorded.pop())
        self.assertEqual(
            self.owner.post("/api/entries", json=self.entry(amount_krw=999)).status_code, 409
        )
        month = self.owner.get("/api/summary?month=2026-11").json()
        self.assertEqual(
            month, dict(transaction_count=1, income_krw=0, net_expense_krw=12500, transfers_krw=0)
        )

    def test_server_recording_time_is_immutable_and_accounting_uses_transaction_date(self):
        original = self.entry(transaction_date="2000-01-31")
        before = datetime.now(timezone.utc)
        created = self.owner.post("/api/entries", json=original).raise_for_status().json()
        after = datetime.now(timezone.utc)
        timestamp = created["recorded_at"]
        self.assertTrue(timestamp.endswith("Z"))
        self.assertLessEqual(before - timedelta(milliseconds=1), datetime.fromisoformat(timestamp))
        self.assertLessEqual(datetime.fromisoformat(timestamp), after)
        entry_url = "/api/entries/" + created["id"]
        self.assertEqual(self.owner.post("/api/entries", json=original | {"recorded_at": timestamp}).status_code, 422)
        self.assertEqual(self.owner.patch(entry_url, json={"recorded_at": None}).status_code, 422)
        edited = self.owner.patch(entry_url, json={"transaction_date": "2000-02-01"}).raise_for_status().json()
        self.assertEqual(edited["recorded_at"], timestamp)
        replayed = self.owner.post("/api/entries", json=original).raise_for_status().json()
        self.assertEqual(replayed, edited)
        self.assertEqual(self.owner.get("/api/summary?month=2000-01").json()["transaction_count"], 0)
        self.assertEqual(self.owner.get("/api/summary?month=2000-02").json()["net_expense_krw"], 12500)
        self.assertEqual(self.owner.get("/api/entries?month=2000-02").json()[0]["recorded_at"], timestamp)

    def test_v2_upgrade_keeps_legacy_recording_time_unknown_on_replay_and_edit(self):
        original = self.entry(transaction_date="2000-01-31")
        previous = self.owner.post("/api/entries", json=original).raise_for_status().json()
        with sqlite3.connect(self.path) as db:
            if "recorded_at" in {row[1] for row in db.execute("PRAGMA table_info(entries)")}:
                db.execute("ALTER TABLE entries DROP COLUMN recorded_at")
            db.execute("PRAGMA user_version=2")
        reopened = self.client(create_app(self.path))
        reopened.cookies.update(self.owner.cookies)
        replayed = reopened.post("/api/entries", json=original).raise_for_status().json()
        self.assertEqual(replayed["id"], previous["id"])
        self.assertIsNone(replayed["recorded_at"])
        edited = reopened.patch("/api/entries/" + previous["id"], json={"memo": "이전 거래"})
        self.assertIsNone(edited.raise_for_status().json()["recorded_at"])
        new = reopened.post("/api/entries", json=original | {"client_id": "new-after-upgrade"})
        self.assertIsNotNone(new.raise_for_status().json()["recorded_at"])
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_current_version_does_not_recreate_missing_recording_times(self):
        with sqlite3.connect(self.path) as db:
            if "recorded_at" in {row[1] for row in db.execute("PRAGMA table_info(entries)")}:
                db.execute("ALTER TABLE entries DROP COLUMN recorded_at")
            db.execute("PRAGMA user_version=3")
        with self.assertRaisesRegex(ValueError, "기록 시각"):
            self.client(create_app(self.path)).get("/api/me")
        with sqlite3.connect(self.path) as db:
            self.assertNotIn("recorded_at", {row[1] for row in db.execute("PRAGMA table_info(entries)")})

    def test_author_edits_shared_entry_and_other_household_is_isolated(self):
        member, outsider = self.client(), self.client()
        self.new_user(
            member, "member", invite_code=self.owner.post("/api/invites", json={}).json()["code"]
        )
        self.new_user(outsider, "other")
        rec = self.owner.post("/api/entries", json=self.entry()).json()
        url = "/api/entries/" + rec["id"]
        self.assertEqual(member.get("/api/entries?month=2026-11").json()[0]["author_name"], "owner")
        self.assertEqual(member.patch(url, json={"amount_krw": 10}).status_code, 403)
        self.assertEqual(outsider.patch(url, json={"amount_krw": 10}).status_code, 404)
        self.assertEqual(outsider.delete(url).status_code, 404)
        self.assertEqual(outsider.get("/api/entries?month=2026-11").json(), [])
        self.assertEqual(self.owner.patch(url, json={"amount_krw": 10}).json()["amount_krw"], 10)
        self.assertEqual(self.owner.get("/api/summary?month=2026-11").json()["net_expense_krw"], 10)
        self.assertTrue(self.owner.delete(url).is_success)
        self.assertEqual(self.owner.get("/api/entries?month=2026-11").json(), [])
        self.assertEqual(self.owner.post("/api/entries", json=self.entry()).status_code, 410)

    def test_session_persistence_and_logout(self):
        self.owner.post("/api/entries", json=self.entry())
        other = self.client(create_app(self.path))
        wrong = other.post(
            "/api/auth/login", json={"email": "owner@example.test", "password": "invalid password"}
        )
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(other.get("/api/me").status_code, 401)
        login = other.post(
            "/api/auth/login",
            json={"email": "OWNER@example.test", "password": "safe test password"},
        )
        self.assertTrue(login.is_success, login.text)
        self.assertIn("httponly", login.headers["set-cookie"].lower())
        self.assertIn("secure", login.headers["set-cookie"].lower())
        self.assertEqual(other.get("/api/entries?month=2026-11").json()[0]["amount_krw"], 12500)
        old = dict(other.cookies)
        self.assertTrue(other.post("/api/auth/logout", json={}).is_success)
        other.cookies.update(old)
        self.assertEqual(other.get("/api/me").status_code, 401)

    def test_cross_origin_writes_and_invalid_data_are_rejected(self):
        self.assertEqual(
            self.owner.post(
                "/api/invites", json={}, headers={"Origin": "https://elsewhere.test"}
            ).status_code,
            403,
        )
        self.assertEqual(self.owner.post("/api/invites", data={"form": "yes"}).status_code, 415)
        for fields in (
            {"amount_krw": True},
            {"amount_krw": -1},
            {"transaction_date": "2026-02-31"},
            {"kind": "transfer", "counter_account": "가족카드"},
            {"household_id": "foreign"},
        ):
            self.assertEqual(
                self.owner.post("/api/entries", json=self.entry(**fields)).status_code, 422, fields
            )
        self.assertEqual(self.owner.get("/api/entries?month=2026-13").status_code, 422)

    def test_password_recovery_rotates_single_use_code_and_invalidates_every_session(self):
        second = self.client()
        second.post(
            "/api/auth/login",
            json={"email": "owner@example.test", "password": "safe test password"},
        ).raise_for_status()
        self.assertEqual(
            self.owner.post("/api/auth/recovery-code", json={"password": "wrong"}).status_code, 403
        )
        old = self.owner.post(
            "/api/auth/recovery-code", json={"password": "safe test password"}
        ).json()["code"]
        code = self.owner.post(
            "/api/auth/recovery-code", json={"password": "safe test password"}
        ).json()["code"]
        anonymous = self.client()
        payload = {"email": "owner@example.test", "password": "updated password", "code": old}
        self.assertIn(anonymous.post("/api/auth/recover", json=payload).status_code, (400, 401))
        payload["code"] = code
        self.assertEqual(anonymous.post("/api/auth/recover", json=payload).status_code, 204)
        self.assertIn(anonymous.post("/api/auth/recover", json=payload).status_code, (400, 401))
        for client in (self.owner, second, anonymous):
            self.assertEqual(client.get("/api/me").status_code, 401)
        self.assertTrue(
            anonymous.post(
                "/api/auth/login",
                json={"email": "owner@example.test", "password": "updated password"},
            ).is_success
        )

    def test_revocation_excludes_member_immediately_but_preserves_entries(self):
        member = self.client()
        code = self.owner.post("/api/invites", json={}).json()["code"]
        account = self.new_user(member, "member", invite_code=code)
        entry = member.post("/api/entries", json=self.entry()).json()
        own_id = self.owner.get("/api/me").json()["id"]
        self.assertEqual(member.delete("/api/members/" + own_id).status_code, 403)
        self.assertEqual(self.owner.delete("/api/members/" + own_id).status_code, 409)
        self.assertTrue(self.owner.delete("/api/members/" + account["id"]).is_success)
        self.assertEqual(member.get("/api/me").status_code, 401)
        self.assertEqual(
            member.post(
                "/api/auth/login",
                json={"email": "member@example.test", "password": "safe test password"},
            ).status_code,
            401,
        )
        self.assertEqual(self.owner.get("/api/entries?month=2026-11").json()[0]["id"], entry["id"])
        self.assertEqual([r["id"] for r in self.owner.get("/api/members").json()], [own_id])
        fresh_code = self.owner.post("/api/invites", json={}).json()["code"]
        restored = self.new_user(member, "member", invite_code=fresh_code)
        self.assertEqual(restored["id"], account["id"])

    def test_later_database_version_is_not_changed(self):
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
            db.execute("PRAGMA user_version=7")
        with self.assertRaisesRegex(RuntimeError, "버전"):
            self.client(create_app(self.path)).get("/api/me")
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
