import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ledger.server import create_app
from tools.backup import copy_household


STATEMENTS = "/api/card-statements"
CARD = "생활비 신용카드"
BANK = "생활비 통장"
CUTOFF = "2025-11-15"
EVALUATION_DATE = "2025-11-30"


class CardStatementTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "ledger.db"
        self.app = create_app(self.path)
        self.owner = self.register("owner")
        self.asset(CARD, "credit_card")
        self.asset(BANK, "bank")

    def expect(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json() if response.content else None

    def register(self, name, **fields):
        client = TestClient(self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        self.expect(client.post("/api/auth/register", json={
            "name": name, "email": f"{name}@example.test", "password": "sample-only-password", **fields,
        }), 201)
        return client

    def asset(self, name, kind, opening=0, *, client=None):
        return self.expect((client or self.owner).put("/api/assets", json={
            "name": name, "kind": kind, "opening_balance_krw": opening,
        }))

    def record(self, client_id, day, amount, *, kind="expense", account=CARD, **fields):
        return self.expect(self.owner.post("/api/entries", json={
            "client_id": client_id, "transaction_date": day, "kind": kind,
            "amount_krw": amount, "category": "식비", "account": account, **fields,
        }), 201)

    def save(self, amount, day=CUTOFF, *, card=CARD, client=None):
        return (client or self.owner).put(STATEMENTS, json={
            "card": card, "statement_date": day, "statement_amount_krw": amount,
        })

    def detail(self, as_of=EVALUATION_DATE, cutoff=CUTOFF, *, card=CARD, client=None, status=200):
        return self.expect((client or self.owner).get(STATEMENTS + "/detail", params={
            "card": card, "statement_date": cutoff, "as_of": as_of,
        }), status)

    def balances(self, detail):
        return tuple(detail[key] for key in ("current_due_krw", "next_due_krw", "total_unpaid_krw"))

    def test_saved_bill_separates_current_and_next_until_payment_then_reopens(self):
        purchase = self.record("statement-purchase", CUTOFF, 70000)
        later = self.record("later-purchase", "2025-11-16", 40000)
        self.expect(self.save(70000))
        before = self.detail()
        self.assertEqual(self.balances(before), (70000, 40000, 110000))
        self.assertEqual(before["difference_krw"], 0)
        self.assertEqual({item["entry"]["id"]: item["cohort"] for item in before["entries"]},
                         {purchase["id"]: "statement", later["id"]: "later"})

        payment = self.record("payment", "2025-11-20", 70000,
                              kind="card_payment", account=BANK, counter_account=CARD)
        self.assertEqual(self.balances(self.detail(as_of="2025-11-19")), (70000, 40000, 110000))
        detail = self.detail()
        self.assertEqual(self.balances(detail), (0, 40000, 40000))
        self.assertEqual(detail["payments_krw"], 70000)
        payment_row = next(item for item in detail["entries"] if item["entry"]["id"] == payment["id"])
        self.assertEqual(payment_row["movement_krw"], -70000)
        summary = self.expect(self.owner.get("/api/summary?month=2025-11"))
        self.assertEqual(summary["net_expense_krw"], 110000)

        reopened = TestClient(create_app(self.path), base_url="https://ledger.test", cookies=self.owner.cookies)
        self.addCleanup(reopened.close)
        history = self.expect(reopened.get(STATEMENTS, params={"as_of": EVALUATION_DATE}))
        self.assertEqual(history["statements"], [{
            "card": CARD, "statement_date": CUTOFF, "statement_amount_krw": 70000,
        }])
        self.assertEqual(self.balances(self.detail(client=reopened)), (0, 40000, 40000))

        self.expect(self.save(65000))
        self.assertEqual(self.detail()["difference_krw"], -5000)
        self.expect(self.owner.delete(STATEMENTS, params={"card": CARD, "statement_date": CUTOFF}), 204)
        self.detail(status=404)
        rows = self.expect(self.owner.get("/api/entries?month=2025-11"))
        self.assertCountEqual([row["id"] for row in rows], [purchase["id"], later["id"], payment["id"]])

    def test_installment_rows_and_later_linked_refunds_are_counted_once(self):
        schedule = self.expect(self.owner.post("/api/schedules", json={
            "name": "할부 가전", "mode": "installment", "count": 3, "start_date": "2025-09-15",
            "kind": "expense", "amount_krw": 100001, "category": "식비", "account": CARD,
        }), 201)
        self.expect(self.owner.post(f"/api/schedules/{schedule['id']}/post-through",
                                    json={"through_count": 3}))
        posted = [self.expect(self.owner.get(f"/api/entries?month=2025-{month}"))[0]
                  for month in ("09", "10", "11")]
        self.assertEqual(sum(row["amount_krw"] for row in posted), 100001)
        latest = posted[-1]
        refund = self.record("later-refund", "2025-11-20", 10001, kind="refund", original_entry_id=latest["id"])
        statement_refund = self.record(
            "billed-refund", "2025-11-21", 5000, kind="refund", original_entry_id=posted[1]["id"],
        )
        self.expect(self.save(66668, day="2025-10-15"))
        detail = self.detail(cutoff="2025-10-15")
        self.assertEqual(self.balances(detail), (61668, 23332, 85000))
        rows = {item["entry"]["id"]: item for item in detail["entries"]}
        self.assertEqual(set(rows), {row["id"] for row in posted} | {refund["id"], statement_refund["id"]})
        self.assertEqual(rows[refund["id"]]["entry"]["original_entry_id"], latest["id"])
        self.assertEqual(rows[refund["id"]]["cohort"], "later")
        self.assertEqual(rows[statement_refund["id"]]["cohort"], "statement")
        self.assertEqual(self.expect(self.owner.get("/api/summary?month=2025-11"))["net_expense_krw"], 18332)

    def test_signed_opening_balance_exact_won_and_overpayment(self):
        self.asset(CARD, "credit_card", -9_000_000_000_000_000)
        self.record("exact-large", CUTOFF, 10_000_000_000_001)
        self.record("exact-later", "2025-11-16", 2000)
        self.expect(self.save(9_000_000_000_000_000))
        detail = self.detail()
        self.assertEqual(detail["ledger_at_statement_krw_exact"], "9010000000000001")
        self.assertEqual(detail["total_unpaid_krw_exact"], "9010000000002001")
        self.assertEqual(self.balances(detail), (9_000_000_000_000_000, 2000, 9_010_000_000_002_001))
        self.record("overpay-1", "2025-11-19", 9_000_000_000_000_000,
                    kind="card_payment", account=BANK, counter_account=CARD)
        self.record("overpay-2", "2025-11-20", 10_000_000_002_002,
                    kind="card_payment", account=BANK, counter_account=CARD)
        detail = self.detail()
        self.assertEqual(self.balances(detail), (0, 0, 0))
        self.assertEqual(detail["credit_krw"], 1)

    def test_manual_mismatch_does_not_move_pre_cutoff_purchases_to_later(self):
        self.record("billed", CUTOFF, 70000)
        self.expect(self.save(50000))
        detail = self.detail()
        self.assertEqual(self.balances(detail), (50000, 0, 70000))
        self.assertEqual(detail["difference_krw"], -20000)

    def test_ceiling_and_access_follow_active_ledger(self):
        self.expect(self.save(70000))
        self.expect(self.save(3, "2025-11-16"))
        invite = self.expect(self.owner.post("/api/invites", json={}), 201)["code"]
        member = self.register("member", invite_code=invite)
        stranger = self.register("stranger")
        self.assertEqual(self.detail(client=member)["statement_amount_krw"], 70000)
        self.expect(self.save(71000, client=member))
        self.assertEqual(self.detail()["statement_amount_krw"], 71000)
        self.detail(client=stranger, status=404)
        self.assertEqual(self.expect(stranger.get(STATEMENTS))["statements"], [])
        self.expect(stranger.delete(STATEMENTS, params={"card": CARD, "statement_date": CUTOFF}), 404)
        with TestClient(self.app) as signed_out:
            self.expect(signed_out.get(STATEMENTS), 401)

        profile = self.expect(member.get("/api/me"))
        headers = {"X-Ledger-Context": f"{profile['id']}/{profile['household_id']}"}
        self.expect(member.post("/api/me/ledger", json={"scope": "personal"}, headers=headers))
        self.expect(member.get(STATEMENTS, headers=headers), 409)
        self.detail(client=member, status=404)

        in_time = self.expect(self.owner.get(STATEMENTS, params={"as_of": CUTOFF}))
        self.assertEqual([row["statement_date"] for row in in_time["statements"]], [CUTOFF])
        self.detail(as_of="2025-11-14", status=422)
        self.expect(self.save(0, "2025-02-29"), 422)
        self.expect(self.save(0, "9999-12-31"), 422)
        self.expect(self.save(-1), 422)
        self.expect(self.save(100, card=BANK), 422)
        self.expect(self.save(100, card=CARD, client=stranger), 422)

    def test_scoped_restore_keeps_statement_and_evidence_without_sibling_bill(self):
        self.record("restored-purchase", CUTOFF, 70000)
        self.expect(self.save(70000))
        original = self.detail()
        sibling = self.register("sibling")
        self.asset("다른 가구 카드", "credit_card", client=sibling)
        self.expect(self.save(50000, card="다른 가구 카드", client=sibling))
        family = self.expect(self.owner.get("/api/me"))["household_id"]
        archive = self.path.with_name("household.archive")
        restored = self.path.with_name("restored.db")
        copy_household(self.path, archive, family)
        copy_household(archive, restored, family, restore=True)
        with TestClient(create_app(restored), base_url="https://ledger.test") as client:
            self.expect(client.post("/api/auth/login", json={
                "email": "owner@example.test", "password": "sample-only-password",
            }))
            self.assertEqual(self.detail(client=client), original)
            self.assertEqual(self.expect(client.get(STATEMENTS, params={"as_of": EVALUATION_DATE}))["cards"], [CARD])
