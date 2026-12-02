"""SQLite persistence for the household ledger. IDs are opaque strings."""

import hashlib
import json
import os
import sqlite3
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from ledger.schema import HOUSEHOLD_ARCHIVE_ID, SCHEMA_VERSION, check_versioned_tables

from fastapi import HTTPException, Request
from pydantic import (
    BaseModel,
    BeforeValidator,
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
CREATE UNIQUE INDEX IF NOT EXISTS users_id_household ON users(id,household_id);
CREATE TABLE IF NOT EXISTS revoked_members(
  user_id TEXT PRIMARY KEY REFERENCES users(id), revoked_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS shopping_items(
  id TEXT PRIMARY KEY NOT NULL, household_id TEXT NOT NULL REFERENCES households(id),
  author_id TEXT NOT NULL, client_id TEXT NOT NULL, name TEXT NOT NULL, list_name TEXT NOT NULL,
  purchased_at INTEGER,
  UNIQUE(id,household_id), UNIQUE(household_id,author_id,client_id),
  FOREIGN KEY(author_id,household_id) REFERENCES users(id,household_id)
);
CREATE INDEX IF NOT EXISTS shopping_active_items ON shopping_items(household_id) WHERE purchased_at IS NULL;
CREATE TABLE IF NOT EXISTS shopping_notifications(
  item_id TEXT NOT NULL, recipient_id TEXT NOT NULL, household_id TEXT NOT NULL, read_at INTEGER,
  PRIMARY KEY(item_id,recipient_id),
  FOREIGN KEY(item_id,household_id) REFERENCES shopping_items(id,household_id),
  FOREIGN KEY(recipient_id,household_id) REFERENCES users(id,household_id)
);
CREATE INDEX IF NOT EXISTS shopping_unread_notifications ON shopping_notifications(household_id,recipient_id)
  WHERE read_at IS NULL;
CREATE TABLE IF NOT EXISTS recovery_codes(
  user_id TEXT PRIMARY KEY REFERENCES users(id), digest TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  digest TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS personal_ledgers(
  user_id TEXT NOT NULL PRIMARY KEY REFERENCES users(id),
  household_id TEXT NOT NULL UNIQUE REFERENCES households(id)
);
-- A new or legacy session starts in the shared household. A personal session
-- resolves its private partition exclusively through its authenticated user.
CREATE TABLE IF NOT EXISTS personal_sessions(
  digest TEXT NOT NULL PRIMARY KEY REFERENCES sessions(digest) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS shopping_push_devices(
  token TEXT PRIMARY KEY NOT NULL, session_digest TEXT NOT NULL REFERENCES sessions(digest) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS shopping_push_devices_session ON shopping_push_devices(session_digest);
CREATE TABLE IF NOT EXISTS shopping_push_deliveries(
  item_id TEXT NOT NULL REFERENCES shopping_items(id) ON DELETE CASCADE,
  token TEXT NOT NULL REFERENCES shopping_push_devices(token) ON DELETE CASCADE,
  retry_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(item_id,token)
);
CREATE INDEX IF NOT EXISTS shopping_push_deliveries_device ON shopping_push_deliveries(token);
CREATE INDEX IF NOT EXISTS shopping_push_deliveries_retry ON shopping_push_deliveries(retry_at);
CREATE TABLE IF NOT EXISTS invites(
  digest TEXT PRIMARY KEY, household_id TEXT NOT NULL REFERENCES households(id),
  expires_at INTEGER NOT NULL, accepted_by TEXT REFERENCES users(id)
);
-- Eligibility belongs to one revocation. Rejoining deletes that revocation and its grants.
CREATE TABLE IF NOT EXISTS invite_rejoin_grants(
  user_id TEXT NOT NULL REFERENCES revoked_members(user_id) ON DELETE CASCADE,
  invite_digest TEXT NOT NULL REFERENCES invites(digest) ON DELETE CASCADE,
  PRIMARY KEY(user_id,invite_digest)
);
CREATE INDEX IF NOT EXISTS invite_rejoin_grants_invite ON invite_rejoin_grants(invite_digest);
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
  recorded_at TEXT, debit_bank_account TEXT,
  UNIQUE(household_id,author_id,client_id)
);
CREATE INDEX IF NOT EXISTS entries_month ON entries(household_id,deleted,transaction_date);
CREATE INDEX IF NOT EXISTS entries_request_hash ON entries(household_id,request_hash);
CREATE TABLE IF NOT EXISTS debit_card_links(
  household_id TEXT NOT NULL REFERENCES households(id),
  name TEXT NOT NULL,
  bank_account TEXT NOT NULL CHECK(name<>bank_account),
  PRIMARY KEY(household_id,name),
  FOREIGN KEY(household_id,bank_account) REFERENCES asset_settings(household_id,name)
);
CREATE TABLE IF NOT EXISTS entry_details(
  entry_id TEXT PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE,
  payer_id TEXT REFERENCES users(id),
  merchant TEXT NOT NULL,
  tags_json TEXT NOT NULL,
  original_entry_id TEXT REFERENCES entries(id)
);
CREATE INDEX IF NOT EXISTS entry_details_original ON entry_details(original_entry_id)
  WHERE original_entry_id IS NOT NULL;
CREATE TRIGGER IF NOT EXISTS protect_refunded_expense
BEFORE UPDATE OF deleted,kind,category,account,transaction_date,amount_krw ON entries
WHEN OLD.kind='expense' AND (
    EXISTS(
        SELECT 1 FROM entry_details d JOIN entries r ON r.id=d.entry_id
        WHERE d.original_entry_id=OLD.id AND r.deleted=0
          AND (NEW.deleted=1 OR NEW.kind!='expense' OR NEW.category!=OLD.category
               OR NEW.account!=OLD.account OR NEW.transaction_date>r.transaction_date)
    ) OR (NEW.amount_krw<OLD.amount_krw AND NEW.amount_krw<(
        SELECT SUM(r.amount_krw) FROM entry_details d JOIN entries r ON r.id=d.entry_id
        WHERE d.original_entry_id=OLD.id AND r.deleted=0
    ))
)
BEGIN SELECT RAISE(ABORT, 'linked_refunds_prevent_entry_change'); END;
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
DETAIL_FIELDS = ("payer_id", "merchant", "tags", "original_entry_id")
ENTRY_REVISION_FIELDS = ("id", *ENTRY_FIELDS, *DETAIL_FIELDS, "debit_bank_account")
LINKED_REFUND_CONFLICT = "linked_refunds_prevent_entry_change"
PUBLIC_ENTRY = """
  SELECT e.id,e.transaction_date,e.recorded_at,e.kind,e.amount_krw,e.category,e.account,e.counter_account,
         e.debit_bank_account,
         e.memo,e.author_id,u.name AS author_name,COALESCE(d.payer_id,e.author_id) AS payer_id,
         COALESCE(p.name,u.name) AS payer_name,COALESCE(d.merchant,'') AS merchant,
         COALESCE(d.tags_json,'[]') AS tags,d.original_entry_id
  FROM entries AS e JOIN users AS u ON u.id=e.author_id
  LEFT JOIN entry_details AS d ON d.entry_id=e.id
  LEFT JOIN users AS p ON p.id=d.payer_id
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
            if db.execute("PRAGMA application_id").fetchone()[0] == HOUSEHOLD_ARCHIVE_ID:
                raise ValueError("가구 백업은 복원 명령으로 새 경로에 복원한 뒤 사용하세요.")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if not 0 <= version <= SCHEMA_VERSION:
                raise RuntimeError(f"지원하지 않는 데이터베이스 버전: {version}")
            check_versioned_tables(db, version)
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            with db:
                if state.extension_init:
                    state.extension_init(db)
            if version < SCHEMA_VERSION:
                with db:
                    # Read the schema under the write lock in case another process upgraded it.
                    db.execute("BEGIN IMMEDIATE")
                    columns = {row[1] for row in db.execute("PRAGMA table_info(entries)")}
                    if "recorded_at" not in columns:
                        db.execute("ALTER TABLE entries ADD COLUMN recorded_at TEXT")
                    if "debit_bank_account" not in columns:
                        db.execute("ALTER TABLE entries ADD COLUMN debit_bank_account TEXT")
                    if state.extension_init:
                        from .exchange import save_batch_receipts

                        save_batch_receipts(db)
                    db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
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


def public_entry(db, household_id, entry_id, *, include_debit_bank=False):
    row = db.execute(
        PUBLIC_ENTRY + " WHERE e.household_id=? AND e.id=? AND e.deleted=0",
        (household_id, entry_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "거래를 찾을 수 없습니다.")
    return entry_json(row, include_debit_bank=include_debit_bank)


def with_exact_won(record):
    """Keep numeric API fields and add decimal text when a JS Number could lose won."""
    exact = {
        f"{key}_exact": str(value) for key, value in record.items()
        if key.endswith("_krw") and value is not None and abs(value) > (1 << 53) - 1
    }
    return {**record, **exact}


def entry_json(row, *, include_debit_bank=False):
    entry = dict(row)
    entry["tags"] = json.loads(entry["tags"])
    # Fingerprint the saved values, including the hidden balance account.
    values = [entry[field] for field in ENTRY_REVISION_FIELDS]
    encoded = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    entry["revision"] = hashlib.sha256(encoded).hexdigest()
    if not include_debit_bank:
        entry.pop("debit_bank_account", None)
    return entry


def resolve_debit_bank(db, household, fields, current):
    """Resolve new uses of a debit card; preserve the bank on edits and legacy rows."""
    debit_kinds = ("expense", "refund")
    same_kind = current and fields["kind"] == current["kind"]
    same_account = current and fields["account"] == current["account"]
    if not same_kind or fields["counter_account"] != current["counter_account"]:
        if fields["counter_account"] and db.execute("""
            SELECT 1 FROM debit_card_links WHERE household_id=? AND name=?
        """, (household, fields["counter_account"])).fetchone():
            raise HTTPException(422, "이체나 카드대금 납부에 체크카드를 지정할 수 없습니다.")
    if same_account and (same_kind or current["kind"] in debit_kinds and fields["kind"] in debit_kinds):
        return current["debit_bank_account"]
    linked_bank = db.execute("""
        SELECT bank_account FROM debit_card_links WHERE household_id=? AND name=?
    """, (household, fields["account"])).fetchone()
    if linked_bank:
        if fields["kind"] not in debit_kinds:
            raise HTTPException(422, "체크카드는 지출과 환불의 결제수단으로 지정하세요.")
        return linked_bank["bank_account"]
    return None


def resolve_entry_details(db, user, fields, current=None):
    """Resolve a refund, debit balance account, and payer in the write transaction."""
    household = user["household_id"]
    author = user["id"]
    original_id = fields.get("original_entry_id")
    payer_id = fields.get("payer_id")
    if original_id:
        entry_id = current["id"] if current else ""
        if original_id == entry_id:
            raise HTTPException(422, "환불을 자기 자신에게 연결할 수 없습니다.")
        original = public_entry(db, household, original_id, include_debit_bank=True)
        if original["kind"] != "expense" or original["transaction_date"] > fields["transaction_date"]:
            raise HTTPException(422, "환불일 이전의 지출을 선택하세요.")
        refunded = db.execute("""
            SELECT COALESCE(SUM(r.amount_krw),0)
            FROM entry_details d JOIN entries r ON r.id=d.entry_id
            WHERE d.original_entry_id=? AND r.household_id=? AND r.id!=? AND r.deleted=0
        """, (original_id, household, entry_id)).fetchone()[0]
        if refunded + fields["amount_krw"] > original["amount_krw"]:
            raise HTTPException(409, "환불 합계는 원래 지출액을 초과할 수 없습니다.")
        fields = fields | {"category": original["category"], "account": original["account"]}
        debit_bank = original["debit_bank_account"]
        default_payer = original["payer_id"]
    else:
        debit_bank = resolve_debit_bank(db, household, fields, current)
        default_payer = author
    if payer_id and payer_id != author and (not current or payer_id != current["payer_id"]):
        if not db.execute("""
            SELECT 1 FROM users AS u WHERE u.id=? AND u.household_id=?
            AND NOT EXISTS (SELECT 1 FROM revoked_members r WHERE r.user_id=u.id)
        """, (payer_id, household)).fetchone():
            raise HTTPException(422, "현재 가구의 결제자를 선택하세요.")
    return fields | {"payer_id": payer_id or default_payer, "debit_bank_account": debit_bank}


def save_entry_details(db, entry_id, author_id, fields):
    payer_id = fields.get("payer_id")
    stored_payer = None if payer_id == author_id else payer_id
    merchant = fields.get("merchant", "")
    tags = fields.get("tags", [])
    original_id = fields.get("original_entry_id")
    if not (stored_payer or merchant or tags or original_id):
        db.execute("DELETE FROM entry_details WHERE entry_id=?", (entry_id,))
        return
    db.execute("""
        INSERT INTO entry_details(entry_id,payer_id,merchant,tags_json,original_entry_id)
        VALUES (?,?,?,?,?) ON CONFLICT(entry_id) DO UPDATE SET
            payer_id=excluded.payer_id,merchant=excluded.merchant,tags_json=excluded.tags_json,
            original_entry_id=excluded.original_entry_id
    """, (entry_id, stored_payer, merchant, json.dumps(tags, ensure_ascii=False), original_id))


def entry_request_hash(fields, author_id=None):
    values = [fields[key] for key in ENTRY_FIELDS]
    details = {key: fields[key] for key in DETAIL_FIELDS if fields.get(key)}
    if author_id is not None and details.get("payer_id") == author_id and not details.get("original_entry_id"):
        details.pop("payer_id")
    # Keep the original fingerprint byte-for-byte for ordinary v1 requests.
    if details:
        values.append(details)
    return hashlib.sha256(
        json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def insert_entry(db, user, client_id, fields):
    """Insert or replay a normalized request within the caller's transaction."""
    signature = entry_request_hash(fields, user["id"])
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        "SELECT id,request_hash,deleted FROM entries WHERE household_id=? AND author_id=? AND client_id=?",
        (user["household_id"], user["id"], client_id),
    ).fetchone()
    if row:
        if row["request_hash"] != signature:
            raise HTTPException(409, "같은 저장 요청의 내용이 달라졌습니다.")
        if row["deleted"]:
            raise HTTPException(410, "이미 삭제한 거래입니다.")
        return public_entry(db, user["household_id"], row["id"])
    fields = resolve_entry_details(db, user, fields)
    entry_id = uuid4().hex
    db.execute("""
        INSERT INTO entries(id,household_id,author_id,client_id,request_hash,
                            transaction_date,kind,amount_krw,category,account,counter_account,memo,
                            debit_bank_account,recorded_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))
    """, (entry_id, user["household_id"], user["id"], client_id, signature,
          *(fields[key] for key in ENTRY_FIELDS), fields["debit_bank_account"]))
    save_entry_details(db, entry_id, user["id"], fields)
    return public_entry(db, user["household_id"], entry_id)


Label = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Kind = Literal["income", "expense", "refund", "transfer", "card_payment"]
Amount = Annotated[int, Field(strict=True, gt=0, le=9_000_000_000_000_000)]
DetailID = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Tags = Annotated[list[Tag], Field(max_length=10)]


def accounting_date(value):
    if type(value) is date:
        return value
    if not isinstance(value, str):
        raise ValueError("거래 날짜는 YYYY-MM-DD 형식이어야 합니다.")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("거래 날짜는 YYYY-MM-DD 형식이어야 합니다.")
    return parsed


AccountingDate = Annotated[date, BeforeValidator(accounting_date)]


class EntryFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transaction_date: AccountingDate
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


class DetailedEntryFields(EntryFields):
    account: Label = ""
    payer_id: DetailID | None = None
    merchant: Label = ""
    tags: Tags = Field(default_factory=list)
    original_entry_id: DetailID | None = None

    @field_validator("merchant", mode="before")
    @classmethod
    def nullable_merchant(cls, value):
        return "" if value is None else value

    @field_validator("tags", mode="before")
    @classmethod
    def nullable_tags(cls, value):
        return [] if value is None else value

    @model_validator(mode="after")
    def check_accounts(self):
        self.tags = list(dict.fromkeys(self.tags))
        if self.original_entry_id:
            if self.kind != "refund" or self.counter_account:
                raise ValueError("환불 거래만 원래 지출에 연결할 수 있습니다.")
            # These are derived from the original, so omitted and explicit input
            # yield the same request fingerprint.
            self.category = self.account = ""
            return self
        if not self.account:
            raise ValueError("거래 자산이 필요합니다.")
        return super().check_accounts()
