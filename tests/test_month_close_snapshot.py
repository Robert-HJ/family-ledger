"""Exercise monthly close with two authenticated sessions and a real SQLite database."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from ledger import server


MONTH = "2026-11"
CARD = "공동 카드"


class MonthCloseSnapshotTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.app = server.create_app(Path(directory) / "ledger.db")
        self.owner = self.client()
        self.member = self.client()
        self.owner_profile = self.register(self.owner, "owner")
        invite = self.owner.post("/api/invites", json={}).raise_for_status().json()["code"]
        self.register(self.member, "member", invite_code=invite)

    def client(self):
        client = TestClient(self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        return client

    def register(self, client, name, **fields):
        return client.post("/api/auth/register", json={
            "name": name, "email": f"{name}@example.test", "password": "sample-only-password", **fields,
        }).raise_for_status().json()

    def configure_card_and_budget(self, name, category):
        self.owner.put("/api/assets", json={
            "name": name, "kind": "credit_card", "opening_balance_krw": -100,
        }).raise_for_status()
        self.owner.put("/api/budgets", json={
            "month": MONTH, "category": category, "amount_krw": 5000,
        }).raise_for_status()

    def purchase(self, client_id, amount, *, day="10", account=CARD):
        return self.owner.post("/api/entries", json={
            "client_id": client_id, "kind": "expense", "transaction_date": f"{MONTH}-{day}",
            "account": account, "category": "식비", "amount_krw": amount,
        }).raise_for_status().json()

    def close(self, client, cutoff="2026-11-30"):
        return client.get("/api/month-close", params={"month": MONTH, "as_of": cutoff})

    def test_concurrent_purchase_and_rename_do_not_split_snapshot(self):
        self.configure_card_and_budget(CARD, "식비")
        before = self.purchase("before", 1200)
        categories = self.owner.get("/api/categories").raise_for_status().json()
        category = next(row for row in categories if row["kind"] == "expense" and row["path"] == "식비")
        rows_read, writer_finished = Event(), Event()
        month_entries = server.month_entries

        def pause_after_entries(*args):
            entries = month_entries(*args)
            rows_read.set()
            if not writer_finished.wait(10):
                raise TimeoutError("The writer did not commit during the snapshot read.")
            return entries

        with patch.object(server, "month_entries", side_effect=pause_after_entries):
            with ThreadPoolExecutor(max_workers=1) as executor:
                pending = executor.submit(self.close, self.member)
                try:
                    self.assertTrue(rows_read.wait(10), "The reader did not reach the snapshot interleave.")
                    after = self.purchase("after", 19, day="11")
                    self.owner.patch(f"/api/categories/{category['id']}", json={
                        "name": "먹거리",
                    }).raise_for_status()
                finally:
                    writer_finished.set()
                original = pending.result(timeout=10).raise_for_status().json()

        self.assertEqual([(row["id"], row["report_category"]) for row in original["entries"]],
                         [(before["id"], "식비")])
        self.assertEqual(original["assets"]["assets"][0]["unpaid_krw"], 1300)
        budget, = original["budgets"]
        self.assertEqual((budget["category"], budget["spent_krw"], budget["remaining_krw"]),
                         ("식비", 1200, 3800))

        updated = self.close(self.member).raise_for_status().json()
        self.assertEqual([(row["id"], row["report_category"]) for row in updated["entries"]],
                         [(after["id"], "먹거리"), (before["id"], "먹거리")])
        self.assertEqual(updated["assets"]["assets"][0]["unpaid_krw"], 1319)
        budget, = updated["budgets"]
        self.assertEqual((budget["category"], budget["spent_krw"], budget["remaining_krw"]),
                         ("먹거리", 1219, 3781))

    def test_card_cutoff_leaves_later_month_expenses_in_entry_and_budget_totals(self):
        self.configure_card_and_budget(CARD, "식비")
        early = self.purchase("early", 200, day="10")
        late = self.purchase("late", 300, day="20")
        report = self.close(self.member, cutoff="2026-11-15").raise_for_status().json()
        self.assertEqual(report["month"], MONTH)
        self.assertEqual(report["assets"]["as_of"], "2026-11-15")
        self.assertEqual(report["assets"]["assets"][0]["unpaid_krw"], 300)
        self.assertEqual([entry["id"] for entry in report["entries"]], [late["id"], early["id"]])
        self.assertEqual(report["budgets"][0]["spent_krw"], 500)
        self.assertEqual(self.close(self.member, cutoff="2026-12-01").status_code, 422)

    def test_private_close_is_hidden_from_shared_member_and_signed_out_reader(self):
        context = {"X-Ledger-Context": f"{self.owner_profile['id']}/{self.owner_profile['household_id']}"}
        self.owner.post("/api/me/ledger", json={"scope": "personal"}, headers=context).raise_for_status()
        self.configure_card_and_budget("개인 카드", "")
        private = self.purchase("private", 700, account="개인 카드")

        report = self.close(self.owner).raise_for_status().json()
        self.assertEqual([entry["id"] for entry in report["entries"]], [private["id"]])
        self.assertEqual(report["assets"]["assets"][0]["unpaid_krw"], 800)
        self.assertEqual(report["budgets"][0]["spent_krw"], 700)

        shared = self.close(self.member).raise_for_status().json()
        self.assertEqual(shared, {"month": MONTH, "entries": [], "assets": {
            "as_of": "2026-11-30", "assets": [],
        }, "budgets": []})
        self.assertEqual(self.close(self.client()).status_code, 401)
