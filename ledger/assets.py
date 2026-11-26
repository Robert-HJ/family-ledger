"""Project household asset balances from the posted ledger."""

from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ledger.auth import current_user
from ledger.storage import connection


router = APIRouter(prefix="/api/assets", tags=["assets"])
AssetKind = Literal["cash", "bank", "savings", "credit_card"]
User = Annotated[dict, Depends(current_user)]
Database = Annotated[object, Depends(connection)]


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS asset_settings (
            household_id TEXT NOT NULL REFERENCES households(id),
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('cash','bank','savings','credit_card')),
            opening_balance_krw INTEGER NOT NULL,
            PRIMARY KEY(household_id,name)
        )
    """)


class AssetSetting(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    kind: AssetKind
    opening_balance_krw: Annotated[int, Field(strict=True, ge=-9_000_000_000_000_000,
                                               le=9_000_000_000_000_000)]


@dataclass
class AssetBalance:
    name: str
    kind: AssetKind | None = None
    opening_balance_krw: int = 0
    configured: bool = False
    inflow_krw: int = 0
    outflow_krw: int = 0

    def response(self):
        balance = self.opening_balance_krw + self.inflow_krw - self.outflow_krw
        unpaid = max(0, -balance) if self.kind == "credit_card" else None
        return {**asdict(self), "balance_krw": balance, "unpaid_krw": unpaid}


def cutoff_date(as_of):
    if as_of is None:
        return datetime.now(ZoneInfo("Asia/Seoul")).date().isoformat()
    try:
        if date.fromisoformat(as_of).isoformat() == as_of:
            return as_of
    except ValueError:
        pass
    raise HTTPException(422, "기준일은 YYYY-MM-DD 형식의 유효한 날짜로 입력하세요.")


@router.get("")
def balances(user: User, db: Database, as_of: str | None = None):
    cutoff = cutoff_date(as_of)
    household = user["household_id"]
    with db:
        db.execute("BEGIN")
        assets = {
            row["name"]: AssetBalance(
                row["name"], row["kind"], row["opening_balance_krw"], configured=True
            )
            for row in db.execute(
                "SELECT name,kind,opening_balance_krw FROM asset_settings WHERE household_id=?",
                (household,),
            )
        }
        rows = db.execute("""
            SELECT account,counter_account,kind,amount_krw FROM entries
            WHERE household_id=? AND deleted=0 AND transaction_date<=?
        """, (household, cutoff))
        for name, counter, kind, amount in rows:
            asset = assets.setdefault(name, AssetBalance(name))
            if kind in ("income", "refund"):
                asset.inflow_krw += amount
            else:
                asset.outflow_krw += amount
            if kind in ("transfer", "card_payment"):
                recipient = assets.setdefault(counter, AssetBalance(counter))
                recipient.inflow_krw += amount
                if kind == "card_payment" and not recipient.configured:
                    recipient.kind = "credit_card"
    return {"as_of": cutoff, "assets": [assets[name].response() for name in sorted(assets)]}


@router.put("")
def save_setting(setting: AssetSetting, user: User, db: Database):
    if user["role"] != "owner":
        raise HTTPException(403, "가구 관리자만 자산을 설정할 수 있습니다.")
    with db:
        db.execute("""
            INSERT INTO asset_settings(household_id,name,kind,opening_balance_krw)
            VALUES(?,?,?,?)
            ON CONFLICT(household_id,name) DO UPDATE SET
                kind=excluded.kind, opening_balance_krw=excluded.opening_balance_krw
        """, (user["household_id"], setting.name, setting.kind, setting.opening_balance_krw))
    return setting
