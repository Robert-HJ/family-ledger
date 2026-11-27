"""Reconcile a manually entered card statement against posted ledger activity."""

import sqlite3
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ledger.assets import cutoff_date
from ledger.auth import current_user, write_user
from ledger.storage import PUBLIC_ENTRY, connection, entry_json, with_exact_won


router = APIRouter(prefix="/api/card-statements")
WriteUser = Annotated[dict, Depends(write_user)]
Database = Annotated[sqlite3.Connection, Depends(connection)]
CardName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class StatementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    card: CardName
    statement_date: str
    statement_amount_krw: Annotated[int, Field(strict=True, ge=0, le=9_000_000_000_000_000)]


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS card_statements (
            household_id TEXT NOT NULL REFERENCES households(id),
            card TEXT NOT NULL,
            statement_date TEXT NOT NULL,
            statement_amount_krw INTEGER NOT NULL CHECK(statement_amount_krw >= 0),
            PRIMARY KEY(household_id,card,statement_date)
        )
    """)


def credit_cards(db, household, as_of):
    return [row[0] for row in db.execute("""
        SELECT name FROM asset_settings WHERE household_id=:household AND kind='credit_card'
        UNION
        SELECT e.counter_account FROM entries e
        WHERE e.household_id=:household AND e.deleted=0
          AND e.kind='card_payment' AND e.transaction_date<=:as_of
          AND NOT EXISTS (
            SELECT 1 FROM asset_settings a WHERE a.household_id=e.household_id AND a.name=e.counter_account
          )
          AND NOT EXISTS (
            SELECT 1 FROM debit_card_links d WHERE d.household_id=e.household_id AND d.name=e.counter_account
          )
        ORDER BY 1
    """, {"household": household, "as_of": as_of})]


@router.get("")
def statements(request: Request, db: Database, as_of: str | None = None):
    as_of = cutoff_date(as_of)
    with db:
        db.execute("BEGIN")
        household = current_user(request, db)["household_id"]
        cards = credit_cards(db, household, as_of)
        saved = db.execute("""
            SELECT card,statement_date,statement_amount_krw FROM card_statements
            WHERE household_id=? AND statement_date<=?
            ORDER BY statement_date DESC,card
        """, (household, as_of)).fetchall()
    return {"as_of": as_of, "cards": cards, "statements": [dict(row) for row in saved]}


@router.put("")
def save_statement(payload: StatementInput, user: WriteUser, db: Database):
    household = user["household_id"]
    statement_date = cutoff_date(payload.statement_date)
    today = cutoff_date(None)
    if statement_date > today:
        raise HTTPException(422, "오늘까지 마감된 청구서를 입력하세요.")
    with db:
        saved = db.execute("""
            SELECT 1 FROM card_statements WHERE household_id=? AND card=? AND statement_date=?
        """, (household, payload.card, statement_date)).fetchone()
        if not saved and payload.card not in credit_cards(db, household, today):
            raise HTTPException(422, "이 장부의 신용카드를 선택하세요.")
        db.execute("""
            INSERT INTO card_statements(household_id,card,statement_date,statement_amount_krw) VALUES(?,?,?,?)
            ON CONFLICT(household_id,card,statement_date) DO UPDATE SET
                statement_amount_krw=excluded.statement_amount_krw
        """, (household, payload.card, statement_date, payload.statement_amount_krw))
    return payload.model_dump()


@router.delete("", status_code=204)
def delete_statement(card: CardName, statement_date: str, user: WriteUser, db: Database):
    with db:
        deleted = db.execute("""
            DELETE FROM card_statements WHERE household_id=? AND card=? AND statement_date=?
        """, (user["household_id"], card, cutoff_date(statement_date))).rowcount
    if not deleted:
        raise HTTPException(404, "저장한 카드 청구서를 찾을 수 없습니다.")
    return Response(status_code=204)


def card_entries(db, household, card, as_of):
    # This selects the same balance movements as the asset projection, with the original
    # rows and linked refunds attached so clients can open the source material.
    return db.execute(PUBLIC_ENTRY + """
        WHERE e.household_id=:household AND e.deleted=0 AND e.transaction_date<=:as_of
          AND (COALESCE(e.debit_bank_account,e.account)=:card
            OR (e.kind IN ('transfer','card_payment') AND e.counter_account=:card))
        ORDER BY e.transaction_date DESC,e.rowid DESC
    """, {"household": household, "card": card, "as_of": as_of}).fetchall()


def reconcile(db, household, saved, as_of):
    card, cutoff, amount = saved["card"], saved["statement_date"], saved["statement_amount_krw"]
    setting = db.execute("""
        SELECT opening_balance_krw FROM asset_settings WHERE household_id=? AND name=?
    """, (household, card)).fetchone()
    opening_debt = -setting["opening_balance_krw"] if setting else 0
    rows = card_entries(db, household, card, as_of)
    dates = {row["id"]: row["transaction_date"] for row in rows if row["kind"] == "expense"}
    cutoff_debt = total_debt = opening_debt
    applied_credits = payments = 0
    entries = []
    for row in rows:
        day, kind, value = row["transaction_date"], row["kind"], row["amount_krw"]
        incoming_transfer = kind in ("transfer", "card_payment") and row["counter_account"] == card
        outgoing = (row["debit_bank_account"] or row["account"]) == card
        movement = (value if outgoing and kind not in ("income", "refund") else 0)
        if incoming_transfer or (outgoing and kind in ("income", "refund")):
            movement -= value
        total_debt += movement
        cohort = "statement"
        if day <= cutoff:
            cutoff_debt += movement
        else:
            # Refunds tied to a later purchase reduce that later balance. All other
            # credits first settle the billed balance and then reduce the rest.
            linked_day = dates.get(row["original_entry_id"])
            if movement < 0 and (linked_day is None or linked_day <= cutoff):
                applied_credits -= movement
            else:
                cohort = "later"
            if incoming_transfer and kind == "card_payment":
                payments += value
        entries.append(with_exact_won({
            "entry": entry_json(row), "cohort": cohort, "movement_krw": movement,
        }))

    ledger_close = max(0, cutoff_debt)
    total_unpaid = max(0, total_debt)
    # An input mismatch stays in the comparison and does not create later charges.
    remaining_cutoff_debt = max(0, ledger_close - applied_credits)
    return with_exact_won({
        **dict(saved),
        "as_of": as_of,
        "opening_debt_krw": opening_debt,
        "ledger_at_statement_krw": ledger_close,
        "difference_krw": amount - ledger_close,
        "current_due_krw": max(0, amount - applied_credits),
        "next_due_krw": max(0, total_unpaid - remaining_cutoff_debt),
        "total_unpaid_krw": total_unpaid,
        "credit_krw": max(0, -total_debt),
        "payments_krw": payments,
        "entries": entries,
    })


@router.get("/detail")
def statement_detail(card: CardName, statement_date: str, request: Request, db: Database, as_of: str | None = None):
    cutoff = cutoff_date(statement_date)
    as_of = cutoff_date(as_of)
    with db:
        db.execute("BEGIN")
        household = current_user(request, db)["household_id"]
        if as_of < cutoff:
            raise HTTPException(422, "조회 기준일은 청구 마감일 이후를 선택하세요.")
        saved = db.execute("""
            SELECT card,statement_date,statement_amount_krw FROM card_statements
            WHERE household_id=? AND card=? AND statement_date=?
        """, (household, card, cutoff)).fetchone()
        if saved is None:
            raise HTTPException(404, "저장한 카드 청구서를 찾을 수 없습니다.")
        return reconcile(db, household, saved, as_of)
