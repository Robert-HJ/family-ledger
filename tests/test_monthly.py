import unittest
from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from ledger.monthly import Entry, MonthlyTotals, monthly_totals


class MonthlyLedgerTests(unittest.TestCase):
    def test_reconciles_every_month_in_the_synthetic_workbook(self):
        path = Path(__file__).resolve().parents[1] / "fixtures/household-example.xlsx"
        book = load_workbook(path, read_only=True)
        self.addCleanup(book.close)
        kinds = {"수입": "income", "지출": "expense", "이체": "transfer",
                 "카드대금납부": "card_payment", "환불": "refund"}
        entries = [
            Entry("family", day.date(), kinds[kind], amount)
            for day, kind, account, destination, category, amount, note
            in book["가상거래"].iter_rows(min_row=2, values_only=True)
        ]
        expected = {
            month: MonthlyTotals(count, income, expenses, transfers)
            for month, count, income, expenses, transfers
            in book["월별정답"].iter_rows(min_row=2, values_only=True)
        }
        self.assertEqual(monthly_totals(entries, household_id="family"), expected)

    def test_selects_only_requested_household_and_keeps_years_separate(self):
        entries = [
            Entry("aa", date(2025, 1, 2), "expense", 120),
            Entry("aa", date(2026, 1, 2), "income", 350),
            Entry("bb", date(2026, 1, 2), "expense", 999),
        ]
        self.assertEqual(monthly_totals(entries, household_id="aa"), {
            "2025-01": MonthlyTotals(1, 0, 120, 0),
            "2026-01": MonthlyTotals(1, 350, 0, 0),
        })
        self.assertEqual(monthly_totals(entries, household_id="cc"), {})

    def test_rejects_invalid_kinds_and_amounts_before_reporting(self):
        for kind, amount in [("other", 123), ("expense", -55), ("refund", 0),
                             ("income", 12.5), ("transfer", True)]:
            with self.subTest(kind=kind, amount=amount), self.assertRaises(ValueError):
                entry = Entry("aa", date(2026, 11, 26), kind, amount)
                monthly_totals([entry], household_id="aa")
