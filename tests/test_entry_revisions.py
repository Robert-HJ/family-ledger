import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event

from fastapi.testclient import TestClient

from ledger.server import create_app
from ledger.storage import connection, open_db


class EntryRevisionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ledger.db"
        self.app = create_app(self.path)
        self.owner, self.owner_id = self.account("owner")
        invite = self.owner.post("/api/invites", json={}).raise_for_status().json()["code"]
        self.member, self.member_id = self.account("member", invite_code=invite)

    def client(self):
        client = TestClient(self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        return client

    def account(self, name, **fields):
        client = self.client()
        registration = client.post("/api/auth/register", json={
            "name": name, "email": f"{name}@example.test", "password": "safe test password", **fields,
        }).raise_for_status().json()
        return client, registration["id"]

    def purchase(self, **fields):
        return self.owner.post("/api/entries", json={
            "client_id": "purchase", "transaction_date": "2026-11-30", "kind": "expense",
            "amount_krw": 35000, "category": "식비 > 장보기", "account": "가족카드", **fields,
        }).raise_for_status().json()

    @staticmethod
    def match(entry):
        return {"If-Match": f'"{entry["revision"]}"'}

    def test_stale_patch_and_delete_preserve_amount_until_author_reviews_latest(self):
        initial = self.purchase()
        self.assertIn("revision", initial)
        self.assertRegex(initial["revision"], r"\A[0-9a-f]{64}\Z")
        url = f"/api/entries/{initial['id']}"
        corrected = self.owner.patch(url, json={"amount_krw": 30000}, headers=self.match(initial))
        self.assertEqual(corrected.status_code, 200, corrected.text)
        self.assertNotEqual(corrected.json()["revision"], initial["revision"])

        stale_save = self.owner.patch(url, json={"memo": "오래된 화면", "amount_krw": 35000},
                                      headers=self.match(initial))
        identical_retry = self.owner.patch(url, json={"amount_krw": 30000}, headers=self.match(initial))
        stale_delete = self.owner.delete(url, headers=self.match(initial))
        for response in (stale_save, identical_retry, stale_delete):
            self.assertEqual(response.status_code, 412, response.text)
        self.assertEqual(self.member.get("/api/summary?month=2026-11").json()["net_expense_krw"], 30000)

        latest = self.owner.get(url).raise_for_status().json()
        self.assertEqual(latest, corrected.json())
        reviewed = self.owner.patch(url, json={"memo": "영수증 확인"}, headers=self.match(latest))
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertEqual((reviewed.json()["amount_krw"], reviewed.json()["memo"]), (30000, "영수증 확인"))
        self.assertEqual(self.owner.delete(url, headers=self.match(reviewed.json())).status_code, 204)
        self.assertEqual(self.owner.get(url).status_code, 404)

    def test_concurrent_conditional_writes_allow_only_one_snapshot_to_win(self):
        entry = self.purchase()
        self.assertIn("revision", entry)
        url = f"/api/entries/{entry['id']}"
        editors = [self.client(), self.client()]
        for editor in editors:
            editor.cookies.update(self.owner.cookies)
        barrier = Barrier(2)

        def edit(editor, amount):
            barrier.wait(timeout=5)
            return editor.patch(url, json={"amount_krw": amount}, headers=self.match(entry))

        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = [pool.submit(edit, editor, amount) for editor, amount in zip(editors, (30000, 31000))]
            responses = [future.result() for future in pending]
        self.assertEqual(sorted(response.status_code for response in responses), [200, 412])
        winner = next(response.json() for response in responses if response.is_success)
        self.assertEqual(self.owner.get(url).raise_for_status().json(), winner)
        self.assertEqual(self.owner.get("/api/summary?month=2026-11").json()["net_expense_krw"], winner["amount_krw"])

    def test_queued_write_checks_session_after_waiting_for_the_lock(self):
        entry = self.member.post("/api/entries", json={
            "client_id": "member-purchase", "transaction_date": "2026-11-30", "kind": "expense",
            "amount_krw": 35000, "category": "식비", "account": "가족카드",
        }).raise_for_status().json()
        url = f"/api/entries/{entry['id']}"
        writing = Event()

        def trace_write_begin():
            db = open_db(self.path)
            try:
                db.set_trace_callback(lambda sql: writing.set() if sql == "BEGIN IMMEDIATE" else None)
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[connection] = trace_write_begin
        with ThreadPoolExecutor(max_workers=1) as pool:
            with sqlite3.connect(self.path) as db:
                db.execute("BEGIN IMMEDIATE")
                pending = pool.submit(self.member.patch, url, json={"memo": "대기 중"}, headers=self.match(entry))
                self.assertTrue(writing.wait(timeout=5))
                db.execute("INSERT INTO revoked_members VALUES (?,0)", (self.member_id,))
                db.execute("DELETE FROM sessions WHERE user_id=?", (self.member_id,))
            self.assertEqual(pending.result().status_code, 401)
        self.assertEqual(self.owner.get(url).raise_for_status().json(), entry)

    def test_preconditions_are_strict_and_follow_access_checks(self):
        entry = self.purchase()
        url = f"/api/entries/{entry['id']}"
        self.assertEqual(self.owner.patch(url, json={"memo": "missing"}).status_code, 428)
        self.assertEqual(self.owner.delete(url).status_code, 428)
        valid = self.match(entry)["If-Match"]
        for headers in ({"If-Match": "*"}, {"If-Match": "W/" + valid}, {"If-Match": '"' + "0" * 64 + '"'},
                        {"If-Match": entry["revision"]}, {"If-Match": f"{valid}, {valid}"},
                        [("If-Match", valid), ("If-Match", valid)]):
            with self.subTest(headers=headers):
                self.assertEqual(self.owner.patch(url, json={"memo": "invalid"}, headers=headers).status_code, 412)
                self.assertEqual(self.owner.delete(url, headers=headers).status_code, 412)
        outsider, _ = self.account("outsider")
        anonymous = self.client()
        self.assertEqual(self.member.get(url).raise_for_status().json(), entry)
        for client, get_status, write_status in ((self.member, 200, 403), (outsider, 404, 404), (anonymous, 401, 401)):
            with self.subTest(write_status=write_status):
                self.assertEqual(client.get(url).status_code, get_status)
                for headers in ({}, {"If-Match": "*"}, self.match(entry)):
                    self.assertEqual(client.patch(url, json={"memo": "denied"}, headers=headers).status_code,
                                     write_status)
                    self.assertEqual(client.delete(url, headers=headers).status_code, write_status)
        self.assertEqual(self.owner.get(url).raise_for_status().json(), entry)

    def test_revision_tracks_saved_fields_and_month_move(self):
        original = self.purchase()
        self.assertIn("revision", original)
        self.assertEqual(self.purchase(), original)
        other = self.purchase(client_id="other")
        self.assertNotEqual(other["revision"], original["revision"])
        url = f"/api/entries/{original['id']}"
        latest = original
        for changes in ({"tags": ["시장", "가족"]}, {"payer_id": self.member_id}, {"merchant": "우리 시장"},
                        {"transaction_date": "2026-12-01"}):
            updated = self.owner.patch(url, json=changes, headers=self.match(latest)).raise_for_status().json()
            self.assertNotEqual(updated["revision"], latest["revision"])
            latest = updated
        self.assertEqual(self.owner.get(url).raise_for_status().json(), latest)
        self.assertEqual(self.member.get("/api/entries?month=2026-11").json(), [other])
        self.assertEqual(self.member.get("/api/entries?month=2026-12").json(), [latest])
        self.assertEqual(self.purchase(), latest)

    def test_display_changes_preserve_revision_and_hidden_debit_bank_changes_it(self):
        entry = self.purchase(payer_id=self.member_id)
        self.assertIn("revision", entry)
        url = f"/api/entries/{entry['id']}"
        categories = self.owner.get("/api/categories").raise_for_status().json()
        category = next(row for row in categories if row["path"] == "식비")
        self.owner.patch(f"/api/categories/{category['id']}", json={"name": "먹거리"}).raise_for_status()
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE users SET name=? WHERE id=?", ("새 작성자", self.owner_id))
            db.execute("UPDATE users SET name=? WHERE id=?", ("새 결제자", self.member_id))
        projection = self.owner.get("/api/entries?month=2026-11&category_paths=true").json()[0]
        self.assertEqual(projection["report_category"], "먹거리 > 장보기")
        self.assertEqual((projection["author_name"], projection["payer_name"]), ("새 작성자", "새 결제자"))
        self.assertEqual(projection["revision"], entry["revision"])

        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE entries SET debit_bank_account=? WHERE id=?", ("연결 통장", entry["id"]))
        latest = self.owner.get(url).raise_for_status().json()
        self.assertNotEqual(latest["revision"], entry["revision"])
        self.assertNotIn("debit_bank_account", latest)
        self.assertEqual(self.owner.delete(url, headers=self.match(entry)).status_code, 412)

    def test_relinking_between_otherwise_identical_purchases_changes_refund_revision(self):
        first = self.purchase()
        second = self.purchase(client_id="other")
        refund = self.owner.post("/api/entries", json={
            "client_id": "refund", "transaction_date": "2026-12-01", "kind": "refund",
            "amount_krw": 10000, "original_entry_id": first["id"],
        }).raise_for_status().json()
        self.assertIn("revision", refund)
        url = f"/api/entries/{refund['id']}"
        relinked = self.owner.patch(url, json={"original_entry_id": second["id"]}, headers=self.match(refund))
        self.assertEqual(relinked.status_code, 200, relinked.text)
        self.assertNotEqual(relinked.json()["revision"], refund["revision"])


if __name__ == "__main__":
    unittest.main()
