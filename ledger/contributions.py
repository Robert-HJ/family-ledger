"""Record a confirmed personal debit and family credit with one accounting amount."""
import hashlib
import json
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from ledger.auth import CONTEXT_HEADER, current_user, write_user
from ledger.planning import Month
from ledger.storage import AccountingDate, Amount, DetailID, Label, connection

router = APIRouter(prefix="/api/contributions", tags=["contributions"])
Bank = Annotated[Label, Field(min_length=1)]
Revision = Annotated[int, Field(strict=True, ge=1)]
Database = Annotated[object, Depends(connection)]

SCHEMA = """
CREATE TABLE IF NOT EXISTS contribution_receipts (
    id TEXT PRIMARY KEY,
    household_id TEXT NOT NULL REFERENCES households(id),
    shared_account TEXT NOT NULL,
    transaction_date TEXT NOT NULL,
    amount_krw INTEGER NOT NULL CHECK(amount_krw > 0),
    cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0,1)),
    FOREIGN KEY(household_id,shared_account) REFERENCES asset_settings(household_id,name)
);
CREATE INDEX IF NOT EXISTS contribution_receipt_dates
    ON contribution_receipts(household_id,transaction_date) WHERE cancelled=0;
CREATE TABLE IF NOT EXISTS personal_contributions (
    id TEXT PRIMARY KEY,
    household_id TEXT NOT NULL REFERENCES personal_ledgers(household_id),
    personal_account TEXT NOT NULL,
    receipt_id TEXT NOT NULL UNIQUE REFERENCES contribution_receipts(id),
    revision INTEGER NOT NULL DEFAULT 1 CHECK(revision >= 1),
    FOREIGN KEY(household_id,personal_account) REFERENCES asset_settings(household_id,name)
);
CREATE INDEX IF NOT EXISTS personal_contribution_scope ON personal_contributions(household_id);
CREATE TABLE IF NOT EXISTS contribution_requests (
    household_id TEXT NOT NULL REFERENCES personal_ledgers(household_id),
    client_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    contribution_id TEXT NOT NULL REFERENCES personal_contributions(id),
    PRIMARY KEY(household_id,client_id)
);
"""


def initialize(db):
    db.executescript(SCHEMA)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: DetailID
    confirmed: StrictBool

    @field_validator("confirmed")
    @classmethod
    def confirmed_disclosure(cls, value):
        if not value:
            raise ValueError("공동 장부에 표시할 내용을 확인해 주세요.")
        return value


class Contribution(Confirmation):
    shared_household_id: DetailID
    transaction_date: AccountingDate
    amount_krw: Amount
    personal_account: Bank
    shared_account: Bank


class Correction(Contribution):
    expected_revision: Revision


class Cancellation(Confirmation):
    expected_revision: Revision


PRIVATE_RECORD = """
    SELECT p.id,r.transaction_date,r.amount_krw,p.personal_account,r.shared_account,
           r.household_id AS shared_household_id,p.revision,r.cancelled
    FROM personal_contributions p JOIN contribution_receipts r ON r.id=p.receipt_id
    WHERE p.household_id=?
"""
SHARED_RECORD = """
    SELECT r.id,r.transaction_date,r.amount_krw,r.shared_account
    FROM contribution_receipts r WHERE r.household_id=?
"""


def active_family(db, user):
    if user["ledger_scope"] != "personal" or not user["shared_available"]:
        raise HTTPException(403, "공동 장부에 참여 중인 본인이 개인 장부에서 분담금을 기록할 수 있습니다.")
    return db.execute("""
        SELECT h.id,h.name FROM users u JOIN households h ON h.id=u.household_id WHERE u.id=?
    """, (user["id"],)).fetchone()


def authorized_writer(request: Request, db: Database, user=Depends(write_user)):
    # write_user holds the SQLite write lock through the call, including the membership check.
    if CONTEXT_HEADER not in request.headers:
        raise HTTPException(428, "분담금을 보낼 개인 장부를 확인해 주세요.")
    return user["household_id"], active_family(db, user)["id"]


Writer = Annotated[tuple[str, str], Depends(authorized_writer)]


def bank_names(db, household):
    return [row[0] for row in db.execute("""
        SELECT name FROM asset_settings WHERE household_id=? AND kind='bank' ORDER BY name
    """, (household,))]


@router.get("/options")
def options(request: Request, db: Database):
    with db:
        db.execute("BEGIN")
        user = current_user(request, db)
        family = active_family(db, user)
        return {"shared_household_id": family["id"], "shared_household_name": family["name"],
                "personal_accounts": bank_names(db, user["household_id"]),
                "shared_accounts": bank_names(db, family["id"])}


def receipt_json(row):
    result = dict(row)
    if "cancelled" in result:
        result["cancelled"] = bool(result["cancelled"])
    return result


@router.get("")
def history(month: Month, request: Request, db: Database):
    with db:
        db.execute("BEGIN")
        user = current_user(request, db)
        query = PRIVATE_RECORD if user["ledger_scope"] == "personal" else SHARED_RECORD
        rows = db.execute(query + """
            AND r.cancelled=0 AND r.transaction_date BETWEEN ? AND ?
            ORDER BY r.transaction_date DESC,r.rowid DESC
        """, (user["household_id"], month+"-01", month+"-31"))
        return [receipt_json(row) for row in rows]


def private_record(db, household, identifier):
    row = db.execute(PRIVATE_RECORD+" AND p.id=?", (household, identifier)).fetchone()
    if not row:
        raise HTTPException(404, "분담금 기록을 찾을 수 없습니다.")
    return receipt_json(row)


def editable_receipt(db, personal, shared, identifier, expected_revision):
    record = db.execute("""
        SELECT p.revision,r.id,r.household_id,r.cancelled
        FROM personal_contributions p JOIN contribution_receipts r ON r.id=p.receipt_id
        WHERE p.household_id=? AND p.id=?
    """, (personal, identifier)).fetchone()
    if not record:
        raise HTTPException(404, "분담금 기록을 찾을 수 없습니다.")
    if record["household_id"] != shared:
        raise HTTPException(403, "현재 참여 중인 공동 장부의 분담금만 변경할 수 있습니다.")
    if record["cancelled"] or record["revision"] != expected_revision:
        raise HTTPException(409, "분담금이 변경되었습니다. 최신 기록을 확인해 주세요.")
    return record["id"]


def write_posting(db, personal, shared, payload, identifier, receipt):
    if shared != payload.shared_household_id:
        raise HTTPException(409, "확인한 공동 장부가 변경되었습니다. 받을 장부를 확인해 주세요.")
    for household, bank in ((personal, payload.personal_account), (shared, payload.shared_account)):
        if not db.execute("""
            SELECT 1 FROM asset_settings WHERE household_id=? AND name=? AND kind='bank'
        """, (household, bank)).fetchone():
            raise HTTPException(422, "각 장부에 등록된 은행 계좌를 선택해 주세요.")

    values = payload.shared_account, payload.transaction_date.isoformat(), payload.amount_krw
    if receipt is None:
        receipt, identifier = uuid4().hex, uuid4().hex
        db.execute("""
            INSERT INTO contribution_receipts(id,household_id,shared_account,transaction_date,amount_krw)
            VALUES(?,?,?,?,?)
        """, (receipt, shared, *values))
        db.execute("""
            INSERT INTO personal_contributions(id,household_id,personal_account,receipt_id) VALUES(?,?,?,?)
        """, (identifier, personal, payload.personal_account, receipt))
    else:
        db.execute("""
            UPDATE contribution_receipts SET shared_account=?,transaction_date=?,amount_krw=? WHERE id=?
        """, (*values, receipt))
        db.execute("UPDATE personal_contributions SET personal_account=? WHERE id=?",
                   (payload.personal_account, identifier))
    return identifier


def record_change(db, scope, payload, identifier=None):
    personal, shared = scope
    encoded = json.dumps([identifier, payload.model_dump(mode="json")], sort_keys=True,
                         ensure_ascii=False, separators=(",", ":")).encode()
    signature = hashlib.sha256(encoded).hexdigest()
    with db:
        prior = db.execute("""
            SELECT request_hash,contribution_id FROM contribution_requests
            WHERE household_id=? AND client_id=?
        """, (personal, payload.client_id)).fetchone()
        if prior:
            if prior["request_hash"] != signature:
                raise HTTPException(409, "같은 분담금 저장 요청의 내용이 달라졌습니다.")
            return private_record(db, personal, prior["contribution_id"])

        receipt = None
        if identifier is not None:
            receipt = editable_receipt(db, personal, shared, identifier, payload.expected_revision)
        if isinstance(payload, Cancellation):
            db.execute("UPDATE contribution_receipts SET cancelled=1 WHERE id=?", (receipt,))
        else:
            identifier = write_posting(db, personal, shared, payload, identifier, receipt)
        if receipt is not None:
            db.execute("UPDATE personal_contributions SET revision=revision+1 WHERE id=?", (identifier,))
        db.execute("""
            INSERT INTO contribution_requests(household_id,client_id,request_hash,contribution_id)
            VALUES(?,?,?,?)
        """, (personal, payload.client_id, signature, identifier))
        return private_record(db, personal, identifier)


@router.post("", status_code=201)
def create(payload: Contribution, db: Database, scope: Writer):
    return record_change(db, scope, payload)


@router.put("/{identifier}")
def correct(identifier: str, payload: Correction, db: Database, scope: Writer):
    return record_change(db, scope, payload, identifier)


@router.post("/{identifier}/cancel")
def cancel(identifier: str, payload: Cancellation, db: Database, scope: Writer):
    return record_change(db, scope, payload, identifier)
