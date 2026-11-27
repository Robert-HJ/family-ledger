import csv
import json
import tempfile
import unittest
from io import BytesIO, StringIO
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from ledger.server import create_app


HEADERS = [
    "날짜", "종류", "자산", "상대 자산", "분류", "금액(원)", "메모",
    "작성자", "결제자", "거래처", "태그", "거래 ID", "원거래 ID",
]


class ExportDetailsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = create_app(Path(directory.name) / "export.db")
        self.owner, _ = self.account("owner", "=작성자")
        invite = self.owner.post("/api/invites", json={}).json()["code"]
        self.member, payer = self.account("member", "+결제자", invite_code=invite)
        outsider, _ = self.account("outsider", "다른 가구")
        self.purchase = self.add(self.owner, {
            "client_id": "purchase", "transaction_date": "2026-11-30", "kind": "expense",
            "account": "가족카드", "category": "식비", "amount_krw": 50000, "payer_id": payer,
            "merchant": "＠시장", "tags": ["장보기, 주말", "가족"], "memo": "-원영수증",
        })
        self.refund = self.add(self.member, {
            "client_id": "refund", "transaction_date": "2026-12-02", "kind": "refund",
            "amount_krw": 10000, "original_entry_id": self.purchase["id"],
        })
        expense = {
            "client_id": "misc", "transaction_date": "2026-11-30", "kind": "expense",
            "account": "다른계좌", "category": "식비", "amount_krw": 789,
        }
        self.add(outsider, expense | {"merchant": "다른가구거래처"})
        deleted = self.add(self.owner, expense | {"merchant": "삭제된거래처"})
        self.owner.delete("/api/entries/" + deleted["id"],
                          headers={"If-Match": f'"{deleted["revision"]}"'}).raise_for_status()
        self.owner.delete("/api/members/" + payer).raise_for_status()

    def account(self, email, name, **extra):
        client = TestClient(self.app, base_url="https://ledger.test")
        self.addCleanup(client.close)
        response = client.post("/api/auth/register", json={
            "email": email + "@example.test", "password": "safe test password", "name": name, **extra,
        })
        response.raise_for_status()
        return client, response.json()["id"]

    def add(self, client, data):
        response = client.post("/api/entries", json=data)
        response.raise_for_status()
        return response.json()

    def test_non_xml_text_does_not_prevent_exporting_the_household(self):
        raw = "가상" + chr(1) + "시장"
        self.owner.patch("/api/entries/" + self.purchase["id"], headers={"If-Match": f'"{self.purchase["revision"]}"'},
                         json={"merchant": raw}).raise_for_status()
        csv_response = self.owner.get("/api/exchange/export.csv").raise_for_status()
        row = next(csv.DictReader(StringIO(csv_response.content.decode("utf-8-sig"))))
        self.assertEqual(row["거래처"], "가상�시장")
        xlsx = self.owner.get("/api/exchange/export.xlsx").raise_for_status()
        workbook = load_workbook(BytesIO(xlsx.content), read_only=True)
        self.addCleanup(workbook.close)
        header, purchase, refund = workbook.active.values
        self.assertEqual(purchase[header.index("거래처")], "가상�시장")
        self.assertEqual(refund[header.index("금액(원)")], 10000)

    def test_csv_details_keep_legacy_columns_and_escape_formula_prefixes(self):
        response = self.owner.get("/api/exchange/export.csv")
        response.raise_for_status()
        reader = csv.DictReader(StringIO(response.content.decode("utf-8-sig")))
        self.assertEqual(reader.fieldnames, HEADERS)
        purchase, refund = list(reader)
        self.assertEqual(purchase["날짜"], "2026-11-30")
        self.assertEqual(purchase["금액(원)"], "50000")
        self.assertEqual(purchase["거래 ID"], self.purchase["id"])
        self.assertEqual(purchase["원거래 ID"], "")
        self.assertEqual(
            [purchase[key] for key in ("작성자", "결제자", "거래처", "메모")],
            ["'=작성자", "'+결제자", "'＠시장", "'-원영수증"],
        )
        self.assertEqual(json.loads(purchase["태그"]), ["장보기, 주말", "가족"])
        self.assertEqual(refund["거래 ID"], self.refund["id"])
        self.assertEqual(refund["원거래 ID"], self.purchase["id"])
        self.assertEqual(refund["결제자"], "'+결제자")
        self.assertEqual(int(purchase["금액(원)"]) - int(refund["금액(원)"]), 40000)

    def test_xlsx_details_preserve_text_numbers_and_refund_relationship(self):
        response = self.owner.get("/api/exchange/export.xlsx")
        response.raise_for_status()
        book = load_workbook(BytesIO(response.content))
        self.addCleanup(book.close)
        header, purchase_cells, refund_cells = list(book.active)
        self.assertEqual([cell.value for cell in header], HEADERS)
        purchase = dict(zip(HEADERS, purchase_cells))
        refund = dict(zip(HEADERS, refund_cells))
        for key, expected in (("작성자", "=작성자"), ("결제자", "+결제자"), ("거래처", "＠시장"),
                              ("날짜", "2026-11-30"), ("거래 ID", self.purchase["id"])):
            self.assertEqual((purchase[key].value, purchase[key].data_type), (expected, "s"))
        self.assertEqual((purchase["금액(원)"].value, purchase["금액(원)"].data_type), (50000, "n"))
        self.assertEqual((refund["금액(원)"].value, refund["금액(원)"].data_type), (10000, "n"))
        self.assertEqual(json.loads(purchase["태그"].value), ["장보기, 주말", "가족"])
        self.assertIsNone(purchase["원거래 ID"].value)
        self.assertEqual((refund["원거래 ID"].value, refund["날짜"].value), (self.purchase["id"], "2026-12-02"))
        self.assertEqual((refund["결제자"].value, refund["결제자"].data_type), ("+결제자", "s"))


if __name__ == "__main__":
    unittest.main()
