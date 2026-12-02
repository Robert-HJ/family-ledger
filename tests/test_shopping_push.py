import json
import os
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from ledger.server import create_app
from ledger.shopping_push import drain_pushes, send_alert
from ledger.storage import open_db


class ShoppingPushTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.sqlite"
        self.app = create_app(self.path)
        self.app.state.shopping_push_enabled = True
        self.first = self.register("first")
        invite = self.first.post("/api/invites", json={}).json()["code"]
        self.second = self.register("second", invite)
        self.token = "ab" * 32

    def register(self, name, invite=None):
        client = TestClient(self.app, base_url="https://testserver")
        self.addCleanup(client.close)
        data = dict(name=name, email=f"{name}@example.test", password="test-password")
        if invite:
            data["invite_code"] = invite
        self.assertEqual(client.post("/api/auth/register", json=data).status_code, 201)
        return client

    def add(self, key):
        response = self.first.post("/api/shopping/items", json=dict(client_id=key,name="우유",list_name="마트"))
        self.assertEqual(response.status_code, 201)
        return response.json()["id"]

    def device(self, client):
        self.assertEqual(client.post("/api/shopping/device", json={"token": self.token}).status_code, 200)

    def test_retry_and_read_do_not_duplicate_or_send_obsolete_push(self):
        self.device(self.second)
        first = self.add("one")
        self.add("one")
        calls = []
        def deliver(token, item):
            calls.append((token, item))
            return "retry" if len(calls) == 1 else "sent"
        drain_pushes(self.path, deliver)
        drain_pushes(self.path, deliver, lambda: time.time() + 100)
        self.assertEqual(calls, [(self.token, first)] * 2)
        second = self.add("two")
        self.second.post("/api/shopping/notifications/read", json={"item_ids": [second]})
        drain_pushes(self.path, deliver)
        self.assertEqual(len(calls), 2)

    def test_rebinding_and_logout_invalidate_queued_deliveries(self):
        self.device(self.second)
        self.add("one")
        self.device(self.register("outside"))
        self.device(self.second)
        self.add("two")
        self.second.post("/api/auth/logout", json={})
        drain_pushes(self.path, lambda *_: self.fail("device of a former session"))
        with closing(open_db(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM shopping_push_deliveries").fetchone()[0], 0)

    def test_personal_scope_cannot_receive_shared_push(self):
        self.device(self.second)
        self.add("one")
        profile = self.second.get("/api/me").json()
        headers = {"X-Ledger-Context": profile["id"] + "/" + profile["household_id"]}
        self.assertEqual(self.second.post("/api/me/ledger", headers=headers, json={"scope": "personal"}).status_code, 200)
        drain_pushes(self.path, lambda *_: self.fail("personal session"))

    def test_apns_request_uses_generic_content_and_collapses_retries(self):
        def accept(request):
            self.assertEqual(request.url.path, "/3/device/" + self.token)
            self.assertEqual(request.headers["apns-topic"], "test.ledger")
            self.assertEqual(request.headers["apns-collapse-id"], "dummy-item-id")
            self.assertEqual(request.headers["apns-push-type"], "alert")
            self.assertEqual(json.loads(request.content)["aps"]["alert"], {
                "title": "가족 장보기", "body": "가족이 살 물건을 추가했어요.",
            })
            return httpx.Response(200)
        with httpx.Client(base_url="https://push.example.test", transport=httpx.MockTransport(accept)) as client:
            self.assertEqual(send_alert(client, "test.ledger", self.token, "dummy-item-id"), "sent")

    def test_unconfigured_server_preserves_in_app_notices(self):
        self.app.state.shopping_push_enabled = False
        self.assertFalse(self.second.get("/api/shopping/device").json()["enabled"])
        self.assertEqual(self.second.post("/api/shopping/device", json={"token": self.token}).status_code, 503)
        item = self.add("one")
        rows = self.second.get("/api/shopping/notifications").json()["notifications"]
        self.assertEqual([row["item_id"] for row in rows], [item])

    def test_bad_certificate_keeps_the_household_api_available(self):
        with patch.dict(os.environ, {"LEDGER_APNS_CERT": str(self.path.parent / "no-such-cert.pem")}):
            with self.assertLogs("ledger.shopping_push", level="ERROR"):
                with TestClient(create_app(self.path)) as client:
                    self.assertEqual(client.get("/").status_code, 200)
                    self.assertFalse(client.app.state.shopping_push_enabled)

    def test_bad_device_token_removes_failed_registration(self):
        self.device(self.second)
        self.add("one")
        def reject(request):
            return httpx.Response(400, json={"reason": "BadDeviceToken"})
        with httpx.Client(base_url="https://push.example.test", transport=httpx.MockTransport(reject)) as client:
            drain_pushes(self.path, lambda token, item: send_alert(client, "test.ledger", token, item))
        with closing(open_db(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM shopping_push_devices").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM shopping_push_deliveries").fetchone()[0], 0)
