import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from ledger.server import create_app
from test_exchange import fixture_packet


class AssetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = create_app(Path(tmp.name) / "ledger.db")
        self.owner = self.register("owner")

    def register(self, name, **extra):
        client = TestClient(self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        response = client.post("/api/auth/register", json={
            "name": name, "email": f"{name}@example.test", "password": "sample-only-password",
            **extra,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return client

    def setup_asset(self, name, kind, opening_balance_krw=0, *, client=None):
        return (client or self.owner).put("/api/assets", json={
            "name": name, "kind": kind, "opening_balance_krw": opening_balance_krw,
        })

    def assets(self, as_of, *, client=None):
        response = (client or self.owner).get("/api/assets", params={"as_of": as_of})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["as_of"], as_of)
        return {asset["name"]: asset for asset in response.json()["assets"]}

    def record(self, day, kind, account, amount_krw, *, counter="", client=None):
        response = (client or self.owner).post("/api/entries", json={
            "client_id": day + "-" + kind,
            "transaction_date": day,
            "kind": kind,
            "account": account,
            "counter_account": counter,
            "category": "식비",
            "amount_krw": amount_krw,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_saved_statement_preserves_card_kind_until_removed(self):
        self.setup_asset("은행", "bank").raise_for_status()
        self.record("2020-11-15", "card_payment", "은행", 1000, counter="카드")
        bill = {"card": "카드", "statement_date": "2020-11-15", "statement_amount_krw": 0}
        self.owner.put("/api/card-statements", json=bill).raise_for_status()
        # A card inferred from a payment needs the same protection as a configured card.
        self.assertEqual(self.setup_asset("카드", "bank").status_code, 409)
        self.setup_asset("카드", "credit_card").raise_for_status()
        self.assertEqual(self.setup_asset("카드", "cash").status_code, 409)
        self.owner.delete("/api/card-statements", params={
            "card": "카드", "statement_date": "2020-11-15",
        }).raise_for_status()
        self.setup_asset("카드", "bank").raise_for_status()

    def test_month_close_preserves_large_card_and_budget_amounts_for_web_clients(self):
        self.setup_asset("월말 카드", "credit_card").raise_for_status()
        self.owner.put("/api/budgets", json={
            "month": "2026-11", "category": "", "amount_krw": 1,
        }).raise_for_status()
        self.record("2026-11-01", "expense", "월말 카드", 9_000_000_000_000_000)
        self.record("2026-11-02", "expense", "월말 카드", 8_000_000_000_000_003)
        total = 17_000_000_000_000_003
        card = self.assets("2026-11-30")["월말 카드"]
        self.assertEqual(card["unpaid_krw"], total)
        self.assertEqual(card["unpaid_krw_exact"], str(total))
        self.assertEqual(card["balance_krw_exact"], str(-total))
        budget, = self.owner.get("/api/budgets?month=2026-11").raise_for_status().json()
        self.assertEqual(budget["spent_krw_exact"], str(total))
        self.assertEqual(budget["remaining_krw_exact"], str(1 - total))

    def test_card_purchase_and_payment_apply_once_and_respect_cutoff(self):
        self.assertEqual(self.setup_asset("생활비", "bank", 200000).status_code, 200)
        self.assertEqual(self.setup_asset("가족카드", "credit_card", -9000).status_code, 200)
        self.record("2026-11-10", "expense", "가족카드", 63000)
        self.record("2026-11-20", "card_payment", "생활비", 63000, counter="가족카드")
        for cutoff, bank, card, unpaid in (
            ("2026-11-09", 200000, -9000, 9000),
            ("2026-11-10", 200000, -72000, 72000),
            ("2026-11-20", 137000, -9000, 9000),
        ):
            with self.subTest(cutoff=cutoff):
                assets = self.assets(cutoff)
                self.assertEqual(assets["생활비"]["balance_krw"], bank)
                self.assertEqual(assets["가족카드"]["balance_krw"], card)
                self.assertEqual(assets["가족카드"]["unpaid_krw"], unpaid)
        summary = self.owner.get("/api/summary?month=2026-11").json()
        self.assertEqual(summary["net_expense_krw"], 63000)
        self.assertEqual(summary["transfers_krw"], 63000)

    def test_shared_scope_permissions_and_historical_edit_delete(self):
        invited = self.owner.post("/api/invites", json={}).json()["code"]
        member = self.register("member", invite_code=invited)
        other = self.register("other")
        self.assertEqual(self.setup_asset("현금", "cash", 1000).status_code, 200)
        self.assertEqual(self.setup_asset("현금", "cash", 12, client=member).status_code, 403)
        self.assertEqual(self.setup_asset("현금", "cash", 700, client=other).status_code, 200)
        entry = self.record("2026-11-03", "expense", "현금", 500, client=member)
        self.assertEqual(self.assets("2026-11-03")["현금"]["balance_krw"], 500)
        self.assertEqual(self.assets("2026-11-03", client=member)["현금"]["balance_krw"], 500)
        self.assertEqual(self.assets("2026-11-03", client=other)["현금"]["balance_krw"], 700)
        self.assertEqual(self.setup_asset("현금", "cash", 1200).status_code, 200)
        url = f"/api/entries/{entry['id']}"
        changed = member.patch(url, headers={"If-Match": f'"{entry["revision"]}"'}, json={
            "transaction_date": "2026-11-01", "amount_krw": 300, "account": "여비",
        })
        self.assertEqual(changed.status_code, 200, changed.text)
        assets = self.assets("2026-11-01")
        self.assertEqual(assets["현금"]["balance_krw"], 1200)
        self.assertEqual(assets["여비"]["balance_krw"], -300)
        self.assertFalse(assets["여비"]["configured"])
        removed = member.delete(url, headers={"If-Match": f'"{changed.json()["revision"]}"'})
        self.assertEqual(removed.status_code, 204)
        self.assertNotIn("여비", self.assets("2026-11-30"))

    def test_imported_entries_show_both_transfer_legs_and_refund(self):
        preview = self.owner.post("/api/exchange/preview", json=fixture_packet())
        self.assertEqual(preview.status_code, 200, preview.text)
        packet = preview.json()
        committed = self.owner.post("/api/exchange/commit", json={
            "preview_id": packet["preview_id"], "rows": [row["row"] for row in packet["rows"]],
        })
        self.assertEqual(committed.status_code, 200, committed.text)
        assets = self.assets("2026-11-28")
        self.assertEqual({name: item["balance_krw"] for name, item in assets.items()}, {
            "생활비통장": 813000, "저축통장": 100000, "가족카드": 0, "현금": -3000,
        })
        self.assertEqual(assets["가족카드"]["kind"], "credit_card")
        self.assertEqual(assets["가족카드"]["inflow_krw"], 50000)
        self.assertEqual(assets["가족카드"]["outflow_krw"], 50000)
        self.assertEqual(self.assets("2026-12-02")["가족카드"]["balance_krw"], 10000)
        self.assertEqual(self.setup_asset("저축통장", "savings", 50000).status_code, 200)
        self.assertEqual(self.assets("2026-11-28")["저축통장"]["balance_krw"], 150000)

    def test_requires_login_and_validates_calendar_and_integer_krw(self):
        guest = TestClient(self.app, base_url="https://ledger.test")
        self.addCleanup(guest.close)
        self.assertEqual(guest.get("/api/assets").status_code, 401)
        self.assertEqual(self.owner.get("/api/assets?as_of=2026-11-31").status_code, 422)
        self.assertEqual(self.owner.get("/api/assets?as_of=20261130").status_code, 422)
        self.assertEqual(self.setup_asset(" ", "cash").status_code, 422)
        self.assertEqual(self.setup_asset("현금", "unsupported").status_code, 422)
        self.assertEqual(self.setup_asset("현금", "cash", True).status_code, 422)
        self.record("2099-11-01", "expense", "미래", 20000)
        current = self.owner.get("/api/assets").json()
        self.assertEqual(current["as_of"], datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat())
        self.assertEqual(current["assets"], [])
