"""SQLite persistence for the household ledger. IDs are opaque strings."""

import hashlib
import json
import os
import sqlite3
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import HTTPException, Request
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS households(
  id TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users(
  id TEXT PRIMARY KEY, household_id TEXT NOT NULL REFERENCES households(id),
  email TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('owner','member')), password_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS users_household ON users(household_id);
CREATE TABLE IF NOT EXISTS revoked_members(
  user_id TEXT PRIMARY KEY REFERENCES users(id), revoked_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS recovery_codes(
  user_id TEXT PRIMARY KEY REFERENCES users(id), digest TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  digest TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS invites(
  digest TEXT PRIMARY KEY, household_id TEXT NOT NULL REFERENCES households(id),
  expires_at INTEGER NOT NULL, accepted_by TEXT REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS auth_attempts(
  source TEXT NOT NULL, action TEXT NOT NULL, recorded_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS auth_attempts_window ON auth_attempts(source,action,recorded_at);
CREATE TABLE IF NOT EXISTS entries(
  id TEXT PRIMARY KEY, household_id TEXT NOT NULL REFERENCES households(id),
  author_id TEXT NOT NULL REFERENCES users(id), client_id TEXT NOT NULL, request_hash TEXT NOT NULL,
  transaction_date TEXT NOT NULL, kind TEXT NOT NULL
    CHECK(kind IN ('income','expense','refund','transfer','card_payment')),
  amount_krw INTEGER NOT NULL CHECK(typeof(amount_krw)='integer' AND amount_krw > 0),
  category TEXT NOT NULL, account TEXT NOT NULL, counter_account TEXT NOT NULL DEFAULT '',
  memo TEXT NOT NULL DEFAULT '', deleted INTEGER NOT NULL DEFAULT 0 CHECK(deleted IN (0,1)),
  UNIQUE(household_id,author_id,client_id)
);
CREATE INDEX IF NOT EXISTS entries_month ON entries(household_id,deleted,transaction_date);
"""
ENTRY_FIELDS = (
    "transaction_date",
    "kind",
    "amount_krw",
    "category",
    "account",
    "counter_account",
    "memo",
)
PUBLIC_ENTRY = """
  SELECT e.id,e.transaction_date,e.kind,e.amount_krw,e.category,e.account,e.counter_account,
         e.memo,e.author_id,u.name AS author_name
  FROM entries AS e JOIN users AS u ON u.id=e.author_id
"""
PUBLIC_USER = """
  SELECT u.id,u.name,u.email,u.household_id,u.role,h.name AS household_name
  FROM users AS u JOIN households AS h ON h.id=u.household_id
"""


def open_db(path):
    db = sqlite3.connect(path, timeout=15, check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize(app):
    state = app.state
    with state.init_lock:
        if state.initialized:
            return
        path = Path(state.db_path)
        path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        db = open_db(path)
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise RuntimeError(f"지원하지 않는 데이터베이스 버전: {version}")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            with db:
                if state.extension_init:
                    state.extension_init(db)
                db.execute("PRAGMA user_version=1")
            state.initialized = True
        finally:
            db.close()


def connection(request: Request):
    initialize(request.app)
    db = open_db(request.app.state.db_path)
    try:
        yield db
    finally:
        db.close()


def public_entry(db, household_id, entry_id):
    row = db.execute(
        PUBLIC_ENTRY + " WHERE e.household_id=? AND e.id=? AND e.deleted=0",
        (household_id, entry_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "거래를 찾을 수 없습니다.")
    return dict(row)


def insert_entry(db, user, client_id, fields):
    """Insert or replay a normalized request within the caller's transaction."""
    values = [fields[key] for key in ENTRY_FIELDS]
    signature = hashlib.sha256(
        json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    entry_id = uuid4().hex
    db.execute(
        """
        INSERT INTO entries(id, household_id, author_id, client_id, request_hash,
                            transaction_date, kind, amount_krw, category, account, counter_account, memo)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(household_id,author_id,client_id) DO NOTHING
    """,
        (entry_id, user["household_id"], user["id"], client_id, signature, *values),
    )
    row = db.execute(
        "SELECT id,request_hash,deleted FROM entries WHERE household_id=? AND author_id=? AND client_id=?",
        (user["household_id"], user["id"], client_id),
    ).fetchone()
    if row["request_hash"] != signature:
        raise HTTPException(409, "같은 저장 요청의 내용이 달라졌습니다.")
    if row["deleted"]:
        raise HTTPException(410, "이미 삭제한 거래입니다.")
    return public_entry(db, user["household_id"], row["id"])


Label = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Kind = Literal["income", "expense", "refund", "transfer", "card_payment"]
Amount = Annotated[int, Field(strict=True, gt=0, le=9_000_000_000_000_000)]


class EntryFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transaction_date: date
    kind: Kind
    amount_krw: Amount
    category: Label = ""
    account: Annotated[Label, Field(min_length=1)]
    counter_account: Label = ""
    memo: Note = ""

    @field_validator("counter_account", "memo", mode="before")
    @classmethod
    def optional_text(cls, value):
        return "" if value is None else value

    @field_validator("transaction_date", mode="before")
    @classmethod
    def accounting_date(cls, value):
        if type(value) is date:
            return value
        if not isinstance(value, str):
            raise ValueError("거래 날짜는 YYYY-MM-DD 형식이어야 합니다.")
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError("거래 날짜는 YYYY-MM-DD 형식이어야 합니다.")
        return parsed

    @model_validator(mode="after")
    def check_accounts(self):
        if self.kind in ("transfer", "card_payment"):
            if not self.counter_account or self.counter_account == self.account:
                raise ValueError("이체 받을 다른 계좌나 카드를 지정하세요.")
            if not self.category:
                self.category = "이체"
        elif not self.category:
            raise ValueError("거래 분류가 필요합니다.")
        elif self.counter_account:
            raise ValueError("상대 자산은 이체 또는 카드대금 납부에서 지정하세요.")
        return self
