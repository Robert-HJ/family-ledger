import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ledger.server import create_app
from test_exchange import packet, trade


class DebitCardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = create_app(Path(folder.name) / "ledger.db")
        self.owner = self.register("owner")
        self.card = "생활비 체크카드"
        self.first_bank = "생활비 통장"
        self.second_bank = "공동 통장"
        self.assert_status(self.setting(self.first_bank, "bank", 200000), 200)
        self.assert_status(self.setting(self.second_bank, "bank", 100000), 200)

    def assert_status(self, response, status):
        self.assertEqual(response.status_code, status, response.text)
        return response.json() if response.content else None

    def register(self, name, **fields):
        client = TestClient(self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        self.assert_status(client.post("/api/auth/register", json={
            "name": name, "email": f"{name}@example.test", "password": "sample-only-password",
            **fields,
        }), 201)
        return client

    def setting(self, name, kind, opening=0, *, bank=None, client=None):
        body = {"name": name, "kind": kind, "opening_balance_krw": opening}
        if bank is not None:
            body["linked_bank_account"] = bank
        return (client or self.owner).put("/api/assets", json=body)

    def link(self, bank):
        return self.assert_status(self.setting(self.card, "debit_card", bank=bank), 200)

    def balances(self, day="2026-12-31", *, client=None):
        response = (client or self.owner).get("/api/assets", params={"as_of": day})
        assets = self.assert_status(response, 200)["assets"]
        return {asset["name"]: asset for asset in assets}

    def amounts(self, day="2026-12-31"):
        assets = self.balances(day)
        return tuple(assets[name]["balance_krw"] for name in (self.first_bank, self.second_bank, self.card))

    def record(self, client_id, *, kind="expense", date="2026-11-30", amount=50000, **fields):
        body = {"client_id": client_id, "transaction_date": date, "kind": kind, "amount_krw": amount}
        if "original_entry_id" not in fields:
            body.update(category="식비", account=self.card)
        return self.owner.post("/api/entries", json=body | fields)

    def test_switching_banks_preserves_legacy_labels_purchases_and_refunds(self):
        legacy = self.assert_status(self.record("legacy", amount=7000), 201)
        self.link(self.first_bank)
        purchase = self.assert_status(self.record("purchase"), 201)
        self.assertEqual(purchase["account"], self.card)
        self.assertNotIn("debit_bank_account", purchase)
        self.assertEqual(self.amounts("2026-11-30"), (150000, 100000, -7000))

        self.link(self.second_bank)
        # The original submission is replayed even after the link has changed.
        self.assertEqual(self.assert_status(self.record("purchase"), 201), purchase)
        self.assert_status(self.setting(self.first_bank, "credit_card"), 409)
        purchase_url = f"/api/entries/{purchase['id']}"
        purchase = self.assert_status(self.owner.patch(
            purchase_url, headers={"If-Match": f'"{purchase["revision"]}"'},
            json={"account": self.card, "amount_krw": 40000},
        ), 200)
        self.assert_status(self.owner.patch(
            f"/api/entries/{legacy['id']}", headers={"If-Match": f'"{legacy["revision"]}"'},
            json={"memo": "이전 기록"},
        ), 200)
        self.assert_status(self.record("new-purchase", date="2026-12-01", amount=20000), 201)

        refund = self.assert_status(self.record("linked-refund", kind="refund", date="2026-12-02",
                                                 amount=10000, original_entry_id=purchase["id"]), 201)
        self.assertEqual(refund["account"], self.card)
        self.assertEqual(self.amounts("2026-11-30"), (160000, 100000, -7000))
        self.assertEqual(self.amounts(), (170000, 80000, -7000))
        self.assert_status(self.owner.patch(
            f"/api/entries/{refund['id']}", headers={"If-Match": f'"{refund["revision"]}"'},
            json={"original_entry_id": legacy["id"], "amount_krw": 3000},
        ), 200)
        self.assertEqual(self.amounts(), (160000, 80000, -4000))
        self.assert_status(self.record("standalone-refund", kind="refund", date="2026-12-03", amount=1000), 201)

        debit = self.balances()[self.card]
        self.assertTrue(debit["configured"])
        self.assertEqual(debit["linked_bank_account"], self.second_bank)
        # Earlier iOS decoders use a closed enum. This row carries its type via the additive link field.
        self.assertIsNone(debit["kind"])
        self.assertIsNone(debit["unpaid_krw"])
        self.assertEqual(self.amounts(), (160000, 81000, -4000))
        self.assertEqual(self.assert_status(self.owner.get("/api/summary?month=2026-12"), 200)["net_expense_krw"], 16000)

        purchase = self.assert_status(self.owner.patch(
            purchase_url, headers={"If-Match": f'"{purchase["revision"]}"'},
            json={"account": self.second_bank},
        ), 200)
        self.assertEqual(self.amounts(), (200000, 41000, -4000))
        self.assert_status(self.owner.delete(purchase_url, headers={"If-Match": f'"{purchase["revision"]}"'}), 204)
        self.assertEqual(self.amounts(), (200000, 81000, -4000))
        self.assert_status(self.record("purchase"), 410)

    def test_debit_link_is_owner_only_with_a_local_configured_bank(self):
        invite = self.assert_status(self.owner.post("/api/invites", json={}), 201)["code"]
        member = self.register("member", invite_code=invite)
        outsider = self.register("outsider")
        self.assert_status(self.setting("다른 가구 통장", "bank", 30000, client=outsider), 200)
        self.assert_status(self.setting("저축", "savings"), 200)
        for bank in (self.card, "저축", "다른 가구 통장", None):
            self.assert_status(self.setting(self.card, "debit_card", bank=bank), 422)
        self.assert_status(self.setting(self.card, "debit_card", 100, bank=self.first_bank), 422)
        self.assert_status(self.setting(self.card, "bank", bank=self.first_bank), 422)
        self.assert_status(self.setting(self.card, "debit_card", bank=self.first_bank, client=member), 403)

        self.link(self.first_bank)
        self.assertEqual(self.balances(client=member)[self.card]["linked_bank_account"], self.first_bank)
        self.assertNotIn(self.card, self.balances(client=outsider))
        self.assertEqual(self.assert_status(member.get("/api/assets/options"), 200)[self.card], "debit_card")
        self.assertNotIn(self.card, self.assert_status(outsider.get("/api/assets/options"), 200))
        self.assert_status(self.setting(self.first_bank, "credit_card"), 409)
        self.assert_status(self.setting(self.card, "credit_card"), 409)
        for kind, account, counter in (
            ("income", self.card, ""),
            ("transfer", self.card, self.second_bank),
            ("card_payment", self.second_bank, self.card),
        ):
            self.assert_status(self.record(kind, kind=kind, account=account, counter_account=counter), 422)
        self.assertEqual(self.amounts(), (200000, 100000, 0))

    def test_existing_credit_payment_targets_cannot_be_reclassified(self):
        self.assert_status(self.record("payment", kind="card_payment", amount=10000,
                                       account=self.first_bank, counter_account=self.card), 201)
        self.assert_status(self.setting(self.card, "debit_card", bank=self.first_bank), 409)
        self.assertEqual(self.balances()[self.card]["kind"], "credit_card")

    def test_v3_upgrade_keeps_prior_card_label_and_recording_time(self):
        previous = self.assert_status(self.record("prior-label", amount=7000), 201)
        path = self.app.state.db_path
        with sqlite3.connect(path) as db:
            db.execute("DROP TABLE debit_card_links")
            db.execute("ALTER TABLE entries DROP COLUMN debit_bank_account")
            db.execute("PRAGMA user_version=3")
        cookies = self.owner.cookies
        self.owner = TestClient(create_app(path), base_url="https://ledger.test", cookies=cookies)
        self.addCleanup(self.owner.close)
        self.link(self.first_bank)
        self.assertEqual(self.assert_status(self.record("prior-label", amount=7000), 201), previous)
        self.assertEqual(self.amounts(), (200000, 100000, -7000))

    def test_v4_rejects_missing_debit_link_data(self):
        path = self.app.state.db_path
        with sqlite3.connect(path) as db:
            db.execute("DROP TABLE debit_card_links")
        with self.assertRaisesRegex(ValueError, "체크카드 연결 정보"):
            with TestClient(create_app(path), base_url="https://ledger.test"):
                pass

    def test_import_undo_and_retry_use_the_common_posting_path(self):
        self.link(self.first_bank)
        source = packet(trade(account=self.card))
        before = self.amounts()
        preview = self.assert_status(self.owner.post("/api/exchange/preview", json=source), 200)
        body = {"preview_id": preview["preview_id"], "rows": [source["rows"][0]["row"]]}
        committed = self.assert_status(self.owner.post("/api/exchange/commit", json=body), 200)
        self.link(self.second_bank)
        self.assertEqual(self.assert_status(self.owner.post("/api/exchange/commit", json=body), 200), committed)
        self.assertEqual(self.amounts(), (198800, 100000, 0))
        self.assert_status(self.owner.post(f"/api/exchange/undo/{committed['batch_id']}", json={}), 200)
        self.assertEqual(self.amounts(), before)
