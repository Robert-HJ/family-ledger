"""Exercise household shopping through the authenticated API and SQLite backups."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from ledger.auth import COOKIE, digest
from ledger.server import create_app
from tools.backup import copy_household, copy_ledger

ITEMS = "/api/shopping/items"
NOTICES = "/api/shopping/notifications"
PASSWORD = "virtual-ledger-password"


class ShoppingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name, "ledger.sqlite3")
        self.app = create_app(self.path)
        self.owner = self.client()
        self.owner_profile = self.register(self.owner, "owner")
        self.member, self.member_profile = self.join("member")

    def client(self, app=None):
        client = TestClient(app or self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        return client

    def checked(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json() if response.content else None

    def register(self, client, name, invite=None):
        data = {"name": name, "email": f"{name}@example.test", "password": PASSWORD}
        if invite:
            data["invite_code"] = invite
        return self.checked(client.post("/api/auth/register", json=data), 201)

    def join(self, name, client=None):
        client = client or self.client()
        invite = self.checked(self.owner.post("/api/invites", json={}), 201)["code"]
        return client, self.register(client, name, invite)

    def added(self, client=None, **fields):
        return self.checked((client or self.owner).post(ITEMS, json={
            "name": "  우유  ", "list_name": "  주간 장보기  ", "client_id": "first", **fields,
        }), 201)

    def test_other_members_share_active_items_and_either_can_purchase_idempotently(self):
        item = self.added()
        self.assertEqual(item, {"id": item["id"], "name": "우유", "list_name": "주간 장보기"})
        self.assertEqual(self.checked(self.member.get(ITEMS)), {"items": [item]})
        self.assertEqual(self.checked(self.owner.get(ITEMS)), {"items": [item]})
        self.assertEqual(self.added(), item)
        purchase = f"{ITEMS}/{item['id']}/purchase"
        self.assertEqual(self.checked(self.member.post(purchase, json={})), {"id": item["id"]})
        self.assertEqual(self.checked(self.owner.post(purchase, json={})), {"id": item["id"]})
        self.assertEqual(self.added(), item)
        self.assertEqual(self.checked(self.member.get(ITEMS)), {"items": []})
        self.assertEqual(self.checked(self.owner.get("/api/entries?month=2026-12")), [])

    def test_notices_are_active_at_creation_and_read_by_recipient_only(self):
        reader, _ = self.join("reader")
        revoked, former = self.join("former")
        self.checked(self.owner.delete(f"/api/members/{former['id']}"), 204)
        item = self.added()
        late, _ = self.join("late")
        self.assertEqual(self.join("former", revoked)[1]["id"], former["id"])
        outsider = self.client()
        self.register(outsider, "outsider")
        for client in (self.owner, late, revoked, outsider):
            self.assertEqual(self.checked(client.get(NOTICES)), {"notifications": []})
        notice = {"item_id": item["id"], "name": "우유", "list_name": "주간 장보기", "author_name": "owner"}
        for client in (self.member, reader):
            self.assertEqual(self.checked(client.get(NOTICES)), {"notifications": [notice]})
        read = {"item_ids": [item["id"], item["id"], "missing"]}
        for client in (self.owner, outsider, self.member, self.member):
            self.assertEqual(self.checked(client.post(f"{NOTICES}/read", json=read)), {})
        self.assertEqual(self.checked(self.member.get(NOTICES)), {"notifications": []})
        self.assertEqual(self.added(), item)
        self.assertEqual(self.checked(self.member.get(NOTICES)), {"notifications": []})
        self.assertEqual(self.checked(reader.get(NOTICES)), {"notifications": [notice]})

    def test_scope_cross_household_and_stale_context_protect_all_operations(self):
        outsider = self.client()
        self.register(outsider, "outsider")
        item = self.added()
        self.assertEqual(self.checked(outsider.get(ITEMS)), {"items": []})
        purchase = f"{ITEMS}/{item['id']}/purchase"
        self.checked(outsider.post(purchase, json={}), 404)
        self.assertEqual(self.checked(self.owner.get(ITEMS)), {"items": [item]})
        shared = self.member_profile
        context = {"X-Ledger-Context": f"{shared['id']}/{shared['household_id']}"}
        self.checked(self.member.post("/api/me/ledger", json={"scope": "personal"}, headers=context))
        for method, url, payload in (
            ("GET", ITEMS, None), ("GET", NOTICES, None),
            ("POST", ITEMS, {"name": "bread", "list_name": "grocery", "client_id": "new"}),
            ("POST", purchase, {}), ("POST", f"{NOTICES}/read", {"item_ids": [item["id"]]}),
        ):
            with self.subTest(method=method, url=url):
                self.checked(self.member.request(method, url, json=payload), 403)
                response = self.member.request(method, url, json=payload, headers=context)
                self.checked(response, 409)
                self.assertEqual(response.headers["X-Ledger-Context-Changed"], "1")
        self.checked(self.owner.delete(f"/api/members/{shared['id']}"), 204)
        self.checked(self.member.get(NOTICES), 401)
        self.checked(self.member.post(purchase, json={}), 401)

    def test_validates_item_names_and_dedupes_per_author_in_the_household(self):
        for changes in ({"name": "   "}, {"name": "a" * 101}, {"list_name": " "},
                        {"list_name": "a" * 61}, {"client_id": ""}, {"household_id": "other"}):
            with self.subTest(changes=changes):
                self.checked(self.owner.post(ITEMS, json={
                    "name": "tea", "list_name": "grocery", "client_id": "first", **changes,
                }), 422)
        max_item = self.added(name="x" * 100, list_name="x" * 60)
        same_client_id = self.added(self.member)
        self.assertNotEqual(same_client_id["id"], max_item["id"])
        self.checked(self.owner.post(ITEMS, json={
            "name": "tea", "list_name": "grocery", "client_id": "first",
        }), 409)

    def test_scoped_and_full_restore_preserve_item_and_read_state(self):
        outsider = self.client()
        self.register(outsider, "outsider")
        self.added(outsider, name="outside-secret")
        active = self.added()
        purchased = self.added(self.member)
        self.checked(self.owner.post(f"{ITEMS}/{purchased['id']}/purchase", json={}))
        self.checked(self.owner.post(f"{NOTICES}/read", json={"item_ids": [purchased["id"]]}))
        household = self.owner_profile["household_id"]
        for scoped in (True, False):
            with self.subTest(scoped=scoped):
                archive = self.path.with_name(f"archive-{scoped}.db")
                restored = self.path.with_name(f"restored-{scoped}.db")
                if scoped:
                    copy_household(self.path, archive, household)
                    copy_household(archive, restored, household, restore=True)
                    self.assertNotIn(b"outside-secret", restored.read_bytes())
                else:
                    copy_ledger(self.path, archive)
                    copy_ledger(archive, restored, restore=True)
                app = create_app(restored)
                for name, notice_count in (("owner", 0), ("member", 1)):
                    client = self.client(app)
                    self.checked(client.post("/api/auth/login", json={
                        "email": f"{name}@example.test", "password": PASSWORD,
                    }))
                    self.assertEqual(self.checked(client.get(ITEMS)), {"items": [active]})
                    notices = self.checked(client.get(NOTICES))["notifications"]
                    self.assertEqual([notice["item_id"] for notice in notices], [active["id"]] * notice_count)

    def test_push_queue_targets_live_shared_recipient_devices_and_is_not_archived(self):
        private, private_profile = self.join("private")
        context = {"X-Ledger-Context": f"{private_profile['id']}/{private_profile['household_id']}"}
        self.checked(private.post("/api/me/ledger", json={"scope": "personal"}, headers=context))
        outsider = self.client()
        self.register(outsider, "outsider")
        expired, _ = self.join("expired")
        recipient_token = "b" * 64
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE sessions SET expires_at=0 WHERE digest=?", (digest(expired.cookies[COOKIE]),))
            for token, client in zip(("a", "b", "c", "d", "e"),
                                     (self.owner, self.member, private, outsider, expired)):
                db.execute("INSERT INTO shopping_push_devices(token,session_digest) VALUES(?,?)",
                           (token * 64, digest(client.cookies[COOKIE])))
        item = self.added()
        self.assertEqual(self.added(), item)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT item_id,token FROM shopping_push_deliveries").fetchall(),
                             [(item["id"], recipient_token)])
        for scoped in (True, False):
            archive = self.path.with_name(f"push-{scoped}.db")
            if scoped:
                copy_household(self.path, archive, self.owner_profile["household_id"])
            else:
                copy_ledger(self.path, archive)
            self.assertNotIn(recipient_token.encode(), archive.read_bytes())
            with closing(sqlite3.connect(archive)) as db:
                for table in ("shopping_push_devices", "shopping_push_deliveries"):
                    self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0)

    def test_version_seven_adds_empty_shopping_tables_and_preserves_members(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            for table in ("shopping_push_deliveries", "shopping_push_devices", "shopping_notifications", "shopping_items"):
                db.execute(f"DROP TABLE IF EXISTS {table}")
            db.execute("PRAGMA user_version=7")
        client = self.client(create_app(self.path))
        self.checked(client.post("/api/auth/login", json={
            "email": "owner@example.test", "password": PASSWORD,
        }))
        self.assertEqual(self.checked(client.get(ITEMS)), {"items": []})
        self.assertEqual(self.checked(client.get(NOTICES)), {"notifications": []})
        self.assertEqual(self.checked(client.get("/api/me")), self.owner_profile)


if __name__ == "__main__":
    unittest.main()
