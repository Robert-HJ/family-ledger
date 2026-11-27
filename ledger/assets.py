"""Project household asset balances from the posted ledger."""

from dataclasses import asdict, dataclass
from datetime import date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ledger.auth import current_user
from ledger.storage import Label, connection


router = APIRouter(prefix="/api/assets", tags=["assets"])
AssetKind = Literal["cash", "bank", "savings", "credit_card"]
SettingKind = AssetKind | Literal["debit_card"]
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
    kind: SettingKind
    opening_balance_krw: Annotated[int, Field(strict=True, ge=-9_000_000_000_000_000,
                                               le=9_000_000_000_000_000)]
    linked_bank_account: Annotated[Label, Field(min_length=1)] | None = None


@dataclass
class AssetBalance:
    name: str
    kind: AssetKind | None = None
    opening_balance_krw: int = 0
    configured: bool = False
    inflow_krw: int = 0
    outflow_krw: int = 0
    linked_bank_account: str | None = None

    def response(self):
        balance = self.opening_balance_krw + self.inflow_krw - self.outflow_krw
        unpaid = max(0, -balance) if self.kind == "credit_card" else None
        response = {**asdict(self), "balance_krw": balance, "unpaid_krw": unpaid}
        if self.linked_bank_account is None:
            response.pop("linked_bank_account")
        return response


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
        # Keep kind null for debit instruments so clients with a closed asset-kind enum can
        # still read the whole list. The linked bank identifies debit cards for newer clients.
        for name, bank in db.execute("""
            SELECT name,bank_account FROM debit_card_links WHERE household_id=?
        """, (household,)):
            assets[name] = AssetBalance(name, configured=True, linked_bank_account=bank)
        rows = db.execute("""
            SELECT COALESCE(debit_bank_account,account),counter_account,kind,amount_krw FROM entries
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


@router.get("/options")
def asset_options(user: User, db: Database):
    household = user["household_id"]
    return dict(db.execute("""
        SELECT name,kind FROM asset_settings WHERE household_id=?
        UNION ALL
        SELECT name,'debit_card' FROM debit_card_links WHERE household_id=?
    """, (household, household)).fetchall())


def save_debit_link(db, household, setting):
    name = setting.name
    bank = setting.linked_bank_account
    if setting.opening_balance_krw or name == bank or not db.execute("""
        SELECT 1 FROM asset_settings WHERE household_id=? AND name=? AND kind='bank'
    """, (household, bank)).fetchone():
        raise HTTPException(422, "체크카드에는 기초잔액 없이 가구에 설정된 연결 은행 계좌를 지정하세요.")
    if db.execute("""
        SELECT 1 FROM asset_settings WHERE household_id=? AND name=?
        UNION ALL
        SELECT 1 FROM entries WHERE household_id=? AND deleted=0 AND kind='card_payment' AND counter_account=?
        LIMIT 1
    """, (household, name, household, name)).fetchone():
        raise HTTPException(409, "기존 자산이나 카드대금 납부 대상과 다른 이름을 사용하세요.")
    db.execute("""
        INSERT INTO debit_card_links(household_id,name,bank_account) VALUES(?,?,?)
        ON CONFLICT(household_id,name) DO UPDATE SET bank_account=excluded.bank_account
    """, (household, name, bank))


@router.put("")
def save_setting(setting: AssetSetting, user: User, db: Database):
    if user["role"] != "owner":
        raise HTTPException(403, "가구 관리자만 자산을 설정할 수 있습니다.")
    household = user["household_id"]
    with db:
        db.execute("BEGIN IMMEDIATE")
        if setting.kind == "debit_card":
            save_debit_link(db, household, setting)
            return setting
        if setting.linked_bank_account is not None:
            raise HTTPException(422, "연결 은행 계좌는 체크카드에 지정하세요.")
        if db.execute("SELECT 1 FROM debit_card_links WHERE household_id=? AND name=?",
                      (household, setting.name)).fetchone():
            raise HTTPException(409, "체크카드에 연결할 은행 계좌만 변경할 수 있습니다.")
        if setting.kind != "bank" and db.execute("""
            SELECT 1 FROM debit_card_links WHERE household_id=? AND bank_account=?
            UNION ALL
            SELECT 1 FROM entries WHERE household_id=? AND debit_bank_account=?
            LIMIT 1
        """, (household, setting.name, household, setting.name)).fetchone():
            raise HTTPException(409, "체크카드와 연결된 자산은 은행 계좌 종류를 유지해야 합니다.")
        db.execute("""
            INSERT INTO asset_settings(household_id,name,kind,opening_balance_krw)
            VALUES(?,?,?,?)
            ON CONFLICT(household_id,name) DO UPDATE SET
                kind=excluded.kind, opening_balance_krw=excluded.opening_balance_krw
        """, (household, setting.name, setting.kind, setting.opening_balance_krw))
    return setting.model_dump(exclude_none=True)
