"""Compute KRW household totals from already authorized, posted ledger entries."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Entry:
    household_id: str
    transaction_date: date
    kind: str
    amount_krw: int

    def __post_init__(self):
        if not isinstance(self.household_id, str) or not self.household_id.strip():
            raise ValueError("가구 ID가 필요합니다.")
        if type(self.transaction_date) is not date:
            raise ValueError("가계부에 기록할 현지 거래 날짜가 필요합니다.")
        if type(self.amount_krw) is not int or self.amount_krw <= 0:
            raise ValueError("거래 금액은 양의 정수 원 단위입니다.")
        if self.kind not in ("income", "expense", "refund", "transfer", "card_payment"):
            raise ValueError(f"지원하지 않는 거래 종류: {self.kind}")


@dataclass
class MonthlyTotals:
    transaction_count: int = 0
    income_krw: int = 0
    net_expense_krw: int = 0
    transfers_krw: int = 0


def monthly_totals(entries: Iterable[Entry], *, household_id: str) -> dict[str, MonthlyTotals]:
    """Count one row per economic event, including a single row per internal transfer."""
    result: dict[str, MonthlyTotals] = {}
    for entry in entries:
        if entry.household_id != household_id:
            continue
        month = entry.transaction_date.isoformat()[:7]
        totals = result.setdefault(month, MonthlyTotals())
        totals.transaction_count += 1
        if entry.kind == "income":
            totals.income_krw += entry.amount_krw
        elif entry.kind == "expense":
            totals.net_expense_krw += entry.amount_krw
        elif entry.kind == "refund":
            totals.net_expense_krw -= entry.amount_krw
        else:
            totals.transfers_krw += entry.amount_krw
    return result
