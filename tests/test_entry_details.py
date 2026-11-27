import hashlib
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from ledger.schema import SCHEMA_VERSION
from ledger.server import create_app


class EntryDetailsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ledger.db"
        self.app = create_app(self.path)
        self.owner, self.owner_id = self.account("owner")
        invite = self.owner.post("/api/invites", json={}).json()["code"]
        self.member, self.member_id = self.account("member", invite_code=invite)

    def client(self, app=None):
        client = TestClient(app or self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        return client

    def account(self, name, **fields):
        client = self.client()
        response = client.post("/api/auth/register", json={
            "name": name, "email": f"{name}@example.test", "password": "safe test password", **fields,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return client, response.json()["id"]

    def expense(self, **fields):
        return {
            "client_id": "purchase", "transaction_date": "2026-11-30", "kind": "expense",
            "amount_krw": 50000, "category": "식비", "account": "가족카드", **fields,
        }

    def refund(self, original, **fields):
        return {
            "client_id": "refund", "transaction_date": "2026-12-02", "kind": "refund",
            "amount_krw": 10000, "original_entry_id": original, **fields,
        }

    def posted(self, client, data):
        response = client.post("/api/entries", json=data)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_payer_identity_survives_revocation_and_grants_no_edit_access(self):
        entry = self.posted(self.owner, self.expense(
            payer_id=self.member_id, merchant="  동네 시장  ", tags=[" 겨울 ", "가족", "겨울"],
        ))
        self.assertEqual(entry["author_id"], self.owner_id)
        self.assertEqual((entry["payer_id"], entry["payer_name"]), (self.member_id, "member"))
        self.assertEqual((entry["merchant"], entry["tags"]), ("동네 시장", ["겨울", "가족"]))
        url = "/api/entries/" + entry["id"]
        self.assertEqual(self.member.patch(url, json={"merchant": "변경"}).status_code, 403)
        self.assertEqual(self.owner.delete("/api/members/" + self.member_id).status_code, 204)
        updated = self.owner.patch(url, headers={"If-Match": f'"{entry["revision"]}"'}, json={"memo": "가격 확인"})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["payer_id"], self.member_id)
        recorded = self.owner.get("/api/entries?month=2026-11").json()[0]
        self.assertEqual(recorded["payer_name"], "member")
        rejected = self.owner.post("/api/entries", json=self.expense(client_id="new", payer_id=self.member_id))
        self.assertEqual(rejected.status_code, 422)
        reset = self.owner.patch(url, headers={"If-Match": f'"{recorded["revision"]}"'},
                                 json={"payer_id": None, "merchant": None, "tags": None}).json()
        self.assertEqual((reset["payer_id"], reset["merchant"], reset["tags"]), (self.owner_id, "", []))

    def test_foreign_payer_and_original_are_rejected(self):
        outsider, outsider_id = self.account("outsider")
        original = self.posted(self.owner, self.expense())
        bad_payer = self.owner.post("/api/entries", json=self.expense(client_id="new", payer_id=outsider_id))
        self.assertEqual(bad_payer.status_code, 422)
        bad_original = outsider.post("/api/entries", json=self.refund(original["id"]))
        self.assertEqual(bad_original.status_code, 404)
        unknown = outsider.post("/api/entries", json=self.refund("unknown"))
        self.assertEqual(bad_original.json(), unknown.json())
        wrong_kind = self.owner.post("/api/entries", json=self.expense(
            client_id="wrong-kind", original_entry_id=original["id"],
        ))
        self.assertEqual(wrong_kind.status_code, 422)

    def test_refund_reduces_its_own_month_original_category_and_asset(self):
        original = self.posted(self.owner, self.expense())
        self.owner.put("/api/budgets", json={"month": "2026-12", "category": "식비", "amount_krw": 30000}).raise_for_status()
        refund = self.posted(self.member, self.refund(original["id"]))
        self.assertEqual(refund["original_entry_id"], original["id"])
        self.assertEqual((refund["category"], refund["account"]), ("식비", "가족카드"))
        self.assertEqual((refund["payer_id"], refund["author_id"]), (self.owner_id, self.member_id))
        for month, total in (("2026-11", 50000), ("2026-12", -10000)):
            result = self.owner.get("/api/summary", params={"month": month}).json()
            self.assertEqual((result["transaction_count"], result["net_expense_krw"]), (1, total))
        budget = self.owner.get("/api/budgets?month=2026-12").json()[0]
        self.assertEqual((budget["spent_krw"], budget["remaining_krw"]), (-10000, 40000))
        for cutoff, balance in (("2026-11-30", -50000), ("2026-12-02", -40000)):
            assets = self.owner.get("/api/assets", params={"as_of": cutoff}).json()["assets"]
            self.assertEqual([(row["name"], row["balance_krw"]) for row in assets], [("가족카드", balance)])

    def test_original_and_partial_refund_edits_preserve_constraints(self):
        original = self.posted(self.owner, self.expense())
        purchase_url = "/api/entries/" + original["id"]
        first = self.posted(self.member, self.refund(original["id"], amount_krw=20000))
        self.posted(self.owner, self.refund(original["id"], amount_krw=25000))
        refund_url = "/api/entries/" + first["id"]
        purchase_headers = {"If-Match": f'"{original["revision"]}"'}
        refund_headers = {"If-Match": f'"{first["revision"]}"'}
        for change in ({"kind": "income"}, {"account": "현금"}, {"category": "교통"},
                       {"transaction_date": "2026-12-03"}, {"amount_krw": 44999}):
            with self.subTest(change=change):
                self.assertEqual(self.owner.patch(purchase_url, headers=purchase_headers, json=change).status_code, 409)
        self.assertEqual(self.owner.delete(purchase_url, headers=purchase_headers).status_code, 409)
        self.assertEqual(self.member.patch(refund_url, headers=refund_headers, json={"amount_krw": 25001}).status_code, 409)
        invalid = self.member.patch(refund_url, headers=refund_headers, json={"transaction_date": "2026-11-29"})
        self.assertEqual(invalid.status_code, 422)
        edited = self.member.patch(refund_url, headers=refund_headers, json={"amount_krw": 25000})
        self.assertEqual(edited.status_code, 200)
        removed = self.member.delete(refund_url, headers={"If-Match": f'"{edited.json()["revision"]}"'})
        self.assertEqual(removed.status_code, 204)
        released = self.posted(self.member, self.refund(original["id"], client_id="next", amount_krw=25000))
        self.assertEqual(released["amount_krw"], 25000)
        dec = self.owner.get("/api/summary?month=2026-12").json()
        self.assertEqual((dec["transaction_count"], dec["net_expense_krw"]), (2, -50000))

    def test_concurrent_partial_refunds_serialize_and_retry_is_idempotent(self):
        original = self.posted(self.owner, self.expense())
        cookies = dict(self.member.cookies)

        def post(number):
            client = self.client()
            client.cookies.update(cookies)
            data = self.refund(original["id"], client_id=f"refund-{number}", amount_krw=30000)
            return client.post("/api/entries", json=data), data

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(post, (1, 2)))
        self.assertEqual(sorted(response.status_code for response, _ in results), [201, 409])
        saved, data = next((response, data) for response, data in results if response.is_success)
        self.assertEqual(self.posted(self.member, data)["id"], saved.json()["id"])
        changed = self.member.post("/api/entries", json=data | {"amount_krw": 20000})
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(self.owner.get("/api/summary?month=2026-12").json()["net_expense_krw"], -30000)

    def test_relink_releases_the_previous_limit_and_updates_inherited_fields(self):
        first = self.posted(self.owner, self.expense(amount_krw=10000))
        second = self.posted(self.owner, self.expense(
            client_id="purchase-2", amount_krw=10000, account="현금", category="교통",
        ))
        refund = self.posted(self.member, self.refund(first["id"]))
        url = "/api/entries/" + refund["id"]
        relinked = self.member.patch(url, headers={"If-Match": f'"{refund["revision"]}"'},
                                     json={"original_entry_id": second["id"]})
        self.assertEqual(relinked.status_code, 200, relinked.text)
        self.assertEqual((relinked.json()["category"], relinked.json()["account"]), ("교통", "현금"))
        first_url = "/api/entries/" + first["id"]
        second_url = "/api/entries/" + second["id"]
        second_headers = {"If-Match": f'"{second["revision"]}"'}
        self.assertEqual(self.owner.delete(first_url, headers={"If-Match": f'"{first["revision"]}"'}).status_code, 204)
        self.assertEqual(self.owner.delete(second_url, headers=second_headers).status_code, 409)
        detached = self.member.patch(url, headers={"If-Match": f'"{relinked.json()["revision"]}"'},
                                     json={"original_entry_id": None})
        self.assertIsNone(detached.json()["original_entry_id"])
        self.assertEqual(self.owner.delete(second_url, headers=second_headers).status_code, 204)

    def test_additive_schema_preserves_the_v1_request_signature(self):
        previous_entry = self.posted(self.owner, self.expense())
        prior_fields = ["2026-11-30", "expense", 50000, "식비", "가족카드", "", ""]
        legacy_hash = hashlib.sha256(json.dumps(
            prior_fields, ensure_ascii=False, separators=(",", ":"),
        ).encode()).hexdigest()
        for version in (0, 1):
            with self.subTest(version=version):
                with sqlite3.connect(self.path) as db:
                    db.execute("UPDATE entries SET request_hash=? WHERE id=?", (legacy_hash, previous_entry["id"]))
                    db.execute("DROP TRIGGER IF EXISTS protect_refunded_expense")
                    db.execute("DROP TABLE IF EXISTS entry_details")
                    db.execute(f"PRAGMA user_version={version}")
                reopened = self.client(create_app(self.path))
                reopened.cookies.update(self.owner.cookies)
                retried = self.posted(reopened, self.expense(payer_id=self.owner_id, merchant="", tags=[]))
                self.assertEqual(retried["id"], previous_entry["id"])
                self.assertEqual(retried["payer_id"], self.owner_id)
                self.assertEqual(retried["tags"], [])
                with sqlite3.connect(self.path) as db:
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)

    def test_import_undo_respects_links_and_detail_edits(self):
        fields = self.expense(counter_account="", memo="")
        del fields["client_id"]
        canonical = json.dumps({"2": fields}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        source = hashlib.sha256(canonical.encode()).hexdigest()
        preview = self.owner.post("/api/exchange/preview", json={
            "source": source, "rows": [fields | {"row": 2}],
        })
        self.assertEqual(preview.status_code, 200, preview.text)
        commit = self.owner.post("/api/exchange/commit", json={
            "preview_id": preview.json()["preview_id"], "rows": [2],
        })
        self.assertEqual(commit.status_code, 200, commit.text)
        original = self.owner.get("/api/entries?month=2026-11").json()[0]
        undo_url = "/api/exchange/undo/" + commit.json()["batch_id"]
        refund = self.posted(self.member, self.refund(original["id"], amount_krw=1))
        self.assertEqual(self.owner.post(undo_url, json={}).status_code, 409)
        removed = self.member.delete("/api/entries/" + refund["id"], headers={"If-Match": f'"{refund["revision"]}"'})
        self.assertEqual(removed.status_code, 204)
        edited = self.owner.patch("/api/entries/" + original["id"], headers={"If-Match": f'"{original["revision"]}"'},
                                  json={"merchant": "시장"})
        self.assertEqual(edited.status_code, 200)
        self.assertEqual(self.owner.post(undo_url, json={}).status_code, 409)


if __name__ == "__main__":
    unittest.main()
