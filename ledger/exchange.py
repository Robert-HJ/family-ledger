"""Household-scoped selected rows, import reconciliation, and XLSX export."""
import csv
from dataclasses import asdict
from datetime import date
from hashlib import sha256
from heapq import merge
from io import BytesIO, StringIO
import json
import re
import time
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, ValidationError
from starlette.concurrency import run_in_threadpool

from .auth import current_user, write_user
from .contributions import PRIVATE_RECORD, SHARED_RECORD
from .monthly import Entry, monthly_totals
from .storage import PUBLIC_ENTRY, EntryFields, connection, entry_request_hash, insert_entry


router = APIRouter(prefix='/api/exchange')
MAX_REQUEST = 16 * 1024 * 1024
MAX_ROWS = 3000
SOURCE_PAGE_SIZE = 256
BATCH_PAGE_SIZE = 20
PREVIEW_TTL = 20 * 60
# Use the same whitespace as String.trim() in the workbook mapper.
CATEGORY_WHITESPACE = (' \t\n\v\f\r\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005'
                       '\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff')
XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
LABELS = {
    'transaction_date': ('날짜', '거래일', '거래일자', 'date'),
    'kind': ('종류', '구분', '거래구분', 'type'),
    'account': ('자산', '결제수단', '계좌', '출금자산'),
    'counter_account': ('상대 자산', '입금자산', '상대계좌'),
    'category': ('분류', '카테고리', '대분류'),
    'amount_krw': ('금액(원)', '금액', '원화금액', 'amount'),
    'memo': ('메모', '내용', '비고', 'note'),
}
KIND_LABELS = {'income':'수입', 'expense':'지출', 'refund':'환불', 'transfer':'이체',
               'card_payment':'카드대금납부'}


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS exchange_previews (
        id TEXT PRIMARY KEY, household_id TEXT NOT NULL, user_id TEXT NOT NULL,
        source TEXT NOT NULL, rows_json TEXT NOT NULL, expires_at INTEGER NOT NULL
    );
    CREATE INDEX IF NOT EXISTS exchange_expires ON exchange_previews(expires_at);
    CREATE TABLE IF NOT EXISTS exchange_batches (
        id TEXT PRIMARY KEY, household_id TEXT NOT NULL, user_id TEXT NOT NULL,
        preview_id TEXT UNIQUE NOT NULL, selection TEXT NOT NULL,
        added INTEGER NOT NULL, skipped INTEGER NOT NULL, undone INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX IF NOT EXISTS exchange_batch_scope ON exchange_batches(household_id,user_id)
        WHERE added>0;
    CREATE TABLE IF NOT EXISTS exchange_batch_receipts (
        batch_id TEXT NOT NULL PRIMARY KEY REFERENCES exchange_batches(id),
        first_date TEXT, last_date TEXT, recorded_at TEXT
    );
    CREATE TABLE IF NOT EXISTS exchange_items (
        household_id TEXT NOT NULL, source TEXT NOT NULL, row_number INTEGER NOT NULL,
        batch_id TEXT NOT NULL REFERENCES exchange_batches(id),
        entry_id TEXT UNIQUE NOT NULL REFERENCES entries(id), changed INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(household_id,source,row_number)
    );
    CREATE INDEX IF NOT EXISTS exchange_batch_items ON exchange_items(batch_id);
    CREATE TRIGGER IF NOT EXISTS exchange_mark_edited AFTER UPDATE OF
        transaction_date,kind,amount_krw,category,account,counter_account,memo,deleted ON entries
    WHEN OLD.transaction_date IS NOT NEW.transaction_date OR OLD.kind IS NOT NEW.kind
        OR OLD.amount_krw IS NOT NEW.amount_krw OR OLD.category IS NOT NEW.category
        OR OLD.account IS NOT NEW.account OR OLD.counter_account IS NOT NEW.counter_account
        OR OLD.memo IS NOT NEW.memo OR OLD.deleted IS NOT NEW.deleted
    BEGIN UPDATE exchange_items SET changed=1 WHERE entry_id=NEW.id; END;
    CREATE TRIGGER IF NOT EXISTS exchange_mark_details_added AFTER INSERT ON entry_details
    BEGIN UPDATE exchange_items SET changed=1 WHERE entry_id=NEW.entry_id; END;
    CREATE TRIGGER IF NOT EXISTS exchange_mark_details_edited AFTER UPDATE ON entry_details
    WHEN OLD.payer_id IS NOT NEW.payer_id OR OLD.merchant IS NOT NEW.merchant
        OR OLD.tags_json IS NOT NEW.tags_json OR OLD.original_entry_id IS NOT NEW.original_entry_id
    BEGIN UPDATE exchange_items SET changed=1 WHERE entry_id=NEW.entry_id; END;
    CREATE TRIGGER IF NOT EXISTS exchange_mark_details_removed AFTER DELETE ON entry_details
    BEGIN UPDATE exchange_items SET changed=1 WHERE entry_id=OLD.entry_id; END;
    """)


def fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(encoded.encode('utf-8')).hexdigest()


def imported_rows(db, household, source):
    return {
        row['row_number']
        for row in db.execute(
            'SELECT row_number FROM exchange_items WHERE household_id=? AND source=?',
            (household, source),
        )
    }


@router.get('/sources')
def sources(after: str = Query('', pattern='^(?:[a-f0-9]{64})?$'),
            user=Depends(current_user), db=Depends(connection)):
    values = [row['source'] for row in db.execute("""
        SELECT DISTINCT source FROM exchange_items
        WHERE household_id=? AND source>? ORDER BY source LIMIT ?
    """, (user['household_id'], after, SOURCE_PAGE_SIZE + 1))]
    page = values[:SOURCE_PAGE_SIZE]
    return {'sources': page, 'next': page[-1] if len(values) > SOURCE_PAGE_SIZE else None}


def has_overlap(db, household, row):
    # Older workbooks can represent one transfer as an expense and an income.
    return db.execute("""
        SELECT 1 FROM entries WHERE household_id=:household AND deleted=0
          AND transaction_date=:transaction_date AND amount_krw=:amount_krw
          AND ((kind=:kind AND account=:account)
               OR (:kind IN ('transfer', 'card_payment') AND
                   ((kind='expense' AND account=:account) OR (kind='income' AND account=:counter_account)))
               OR (kind IN ('transfer', 'card_payment') AND
                   ((:kind='expense' AND account=:account) OR (:kind='income' AND counter_account=:account))))
        LIMIT 1
    """, {**row, 'household': household}).fetchone() is not None


def category_parts(category):
    parent, _, child = (part.strip(CATEGORY_WHITESPACE) for part in category.partition('>'))
    return (parent, child) if parent and child and '>' not in child else None


def overlap_message(db, household, row, prior_category=None):
    if has_overlap(db, household, row):
        return '같은 날짜·자산·금액의 기존 거래가 있습니다.'
    original = entry_request_hash(row)
    parts = category_parts(row['category'])
    parent_only = original
    if parts and ' > '.join(parts) == row['category']:
        parent_only = entry_request_hash({**row, 'category': parts[0]})
    prior = entry_request_hash({**row, 'category': prior_category}) if prior_category else original
    # An edited or manually deleted import retains its original request and row link.
    # Undo removes the row link, so that receipt no longer prevents a fresh import.
    if db.execute("""
        SELECT 1 FROM entries e JOIN exchange_items i ON i.entry_id=e.id AND i.household_id=e.household_id
        WHERE e.household_id=? AND e.request_hash IN (?,?,?) LIMIT 1
    """, (household, original, parent_only, prior)).fetchone():
        return '이전에 가져온 거래의 원래 내용과 일치합니다.'
    return ''


class ImportRow(EntryFields):
    row: int = Field(strict=True, ge=2, le=MAX_ROWS + 1)


class ImportPreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    source: str = Field(min_length=64, max_length=64, pattern='^[a-f0-9]+$')
    rows: list[ImportRow] = Field(min_length=1, max_length=MAX_ROWS)
    separate: StrictBool = False
    prior_categories: dict[str, Annotated[str, Field(strict=True, min_length=1, max_length=100)]] = Field(
        default_factory=dict, max_length=MAX_ROWS)


def validate_prior_categories(prior_categories, fields_by_row):
    for number, prior in prior_categories.items():
        current = fields_by_row.get(number, {}).get('category')
        parts = category_parts(prior)
        if (not parts or ' > '.join(parts) != current or prior == current
                or prior != prior.strip(CATEGORY_WHITESPACE)):
            raise HTTPException(422, '선택한 거래의 이전 분류를 확인하세요.')


def prepare_preview(payload, user, db, request):
    household = user['household_id']
    fields_by_row = {str(row.row): row.model_dump(mode='json', exclude={'row'}) for row in payload.rows}
    if len(fields_by_row) != len(payload.rows):
        raise HTTPException(422, '선택한 행 번호가 중복됩니다.')
    validate_prior_categories(payload.prior_categories, fields_by_row)
    summary_entries = (
        Entry(household, row.transaction_date, row.kind, row.amount_krw) for row in payload.rows
    )
    totals = {month: asdict(total) for month, total in
              monthly_totals(summary_entries, household_id=household).items()}
    preview_id = uuid4().hex
    now = int(time.time())
    results = []
    with db:
        write_user(request, user, db)
        imported = imported_rows(db, household, payload.source)
        if not imported and not payload.separate and payload.source != fingerprint(fields_by_row):
            raise HTTPException(422, '선택한 거래와 가져오기 지문이 일치하지 않습니다.')
        for number, fields in fields_by_row.items():
            prior = payload.prior_categories.get(number)
            if int(number) in imported:
                status, message = 'duplicate', '이 시트에서 이미 가져온 행입니다.'
            else:
                message = overlap_message(db, household, fields, prior)
                status = 'overlap' if message else 'ready'
            if prior:
                fields['prior_category'] = prior
            fields['status'] = status
            results.append(dict(row=int(number), status=status, message=message))
        db.execute('DELETE FROM exchange_previews WHERE expires_at<=?', (now,))
        db.execute("""DELETE FROM exchange_previews WHERE id IN
          (SELECT id FROM exchange_previews WHERE user_id=? AND household_id=? ORDER BY rowid DESC LIMIT -1 OFFSET 3)""",
          (user['id'], household))
        db.execute('INSERT INTO exchange_previews VALUES (?,?,?,?,?,?)', (
            preview_id, household, user['id'], payload.source,
            json.dumps(fields_by_row, ensure_ascii=False), now + PREVIEW_TTL))
    return dict(preview_id=preview_id, rows=results, totals=totals)


@router.post('/preview')
async def preview(request: Request, db=Depends(connection), user=Depends(current_user)):
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_REQUEST:
            raise HTTPException(413, '선택한 거래 데이터가 너무 큽니다. 나누어 가져오세요.')
        content.extend(chunk)
    try:
        payload = ImportPreview.model_validate_json(content)
    except ValidationError:
        raise HTTPException(422, '선택한 거래의 날짜, 종류, 자산과 금액을 확인하세요.') from None
    return await run_in_threadpool(prepare_preview, payload, user, db, request)


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preview_id: str = Field(min_length=1, max_length=64)
    rows: list[StrictInt] = Field(min_length=1, max_length=MAX_ROWS)


RECEIPT_JOINS = """
    LEFT JOIN exchange_batch_receipts r ON r.batch_id=b.id
    LEFT JOIN exchange_items i ON r.batch_id IS NULL AND b.undone=0
                              AND i.batch_id=b.id AND i.household_id=b.household_id
    LEFT JOIN entries e ON e.id=i.entry_id AND e.household_id=b.household_id AND e.author_id=b.user_id
"""
# Legacy edits and deletions can hide the original limits of the batch.
ORIGINAL_DATES_AVAILABLE = 'COUNT(CASE WHEN i.changed=0 AND e.deleted=0 THEN 1 END)=b.added'
RECEIPT_COLUMNS = f"""
    COALESCE(r.first_date, CASE WHEN {ORIGINAL_DATES_AVAILABLE} THEN MIN(e.transaction_date) END) AS first_date,
    COALESCE(r.last_date, CASE WHEN {ORIGINAL_DATES_AVAILABLE} THEN MAX(e.transaction_date) END) AS last_date,
    COALESCE(r.recorded_at, MIN(e.recorded_at)) AS recorded_at
"""


def save_batch_receipts(db, batch_id=None):
    """Capture available receipt details within the caller's transaction."""
    batch_filter = '' if batch_id is None else 'AND b.id=:batch_id'
    db.execute(f"""
        INSERT INTO exchange_batch_receipts (batch_id,first_date,last_date,recorded_at)
        SELECT b.id,{RECEIPT_COLUMNS}
        FROM exchange_batches b
        {RECEIPT_JOINS}
        WHERE r.batch_id IS NULL AND b.undone=0 AND b.added>0 {batch_filter}
        GROUP BY b.rowid
    """, {'batch_id': batch_id})


@router.post('/commit')
def commit(payload: Selection, user=Depends(write_user), db=Depends(connection)):
    numbers = sorted(set(payload.rows))
    if len(numbers) != len(payload.rows):
        raise HTTPException(422, '선택한 행 번호가 중복됩니다.')
    signature = fingerprint(numbers)
    scope = (payload.preview_id,user['household_id'],user['id'])
    with db:
        prior = db.execute("""SELECT * FROM exchange_batches
            WHERE preview_id=? AND household_id=? AND user_id=?""", scope).fetchone()
        if prior:
            if prior['selection'] != signature or prior['undone']:
                raise HTTPException(409, '이미 처리된 미리보기입니다. 파일을 다시 확인하세요.')
            return dict(batch_id=prior['id'], added=prior['added'], skipped=prior['skipped'])
        staged = db.execute("""SELECT * FROM exchange_previews WHERE id=? AND household_id=?
                            AND user_id=? AND expires_at>?""", (*scope,int(time.time()))).fetchone()
        if not staged:
            raise HTTPException(404, '미리보기가 만료되었거나 찾을 수 없습니다.')
        contents = json.loads(staged['rows_json'])
        if any(str(n) not in contents for n in numbers):
            raise HTTPException(422, '문제가 있는 행 또는 선택할 수 없는 행이 포함되어 있습니다.')
        household = user['household_id']
        imported = imported_rows(db, household, staged['source'])
        pending = [number for number in numbers if number not in imported]
        # Compare every selected row before inserting, so identical rows in
        # the same batch do not make each other's previews stale.
        for number in pending:
            row = contents[str(number)]
            prior = row.pop('prior_category', None)
            status = 'overlap' if overlap_message(db, household, row, prior) else 'ready'
            if row.get('status') != status:
                raise HTTPException(409, '가져올 거래의 중복 상태가 바뀌었습니다. 파일을 다시 확인하세요.')
        batch = uuid4().hex
        db.execute("""INSERT INTO exchange_batches
            (id,household_id,user_id,preview_id,selection,added,skipped) VALUES(?,?,?,?,?,0,0)""",
            (batch,user['household_id'],user['id'],payload.preview_id,signature))
        for number in pending:
            key = (household, staged['source'], number)
            entry = insert_entry(db,user,'import-'+batch+'-'+str(number),contents[str(number)])
            db.execute("""INSERT INTO exchange_items(household_id,source,row_number,batch_id,entry_id)
                          VALUES(?,?,?,?,?)""", (*key,batch,entry['id']))
        added = len(pending)
        skipped = len(numbers)-added
        db.execute('UPDATE exchange_batches SET added=?,skipped=? WHERE id=?', (added,skipped,batch))
        if added:
            save_batch_receipts(db, batch)
        db.execute('DELETE FROM exchange_previews WHERE id=?', (payload.preview_id,))
    return dict(batch_id=batch,added=added,skipped=skipped)


@router.get('/batches')
def batches(after: str | None = Query(None, pattern='^[a-f0-9]{32}$'),
            user=Depends(current_user), db=Depends(connection)):
    # Resolve the cursor and page in one snapshot. UUIDs identify receipts;
    # the insertion order breaks ties and also covers imports with no timestamps.
    rows = db.execute(f"""
        WITH page AS (
            SELECT rowid AS batch_order,id,household_id,user_id,added,skipped,undone
            FROM exchange_batches
            WHERE household_id=:household AND user_id=:user AND added>0
              AND rowid <= CASE WHEN :after IS NULL THEN 9223372036854775807 ELSE (
                  SELECT rowid - 1 FROM exchange_batches
                  WHERE id=:after AND household_id=:household AND user_id=:user AND added>0
              ) END
            ORDER BY rowid DESC LIMIT :limit
        )
        SELECT b.id AS batch_id,b.added,b.skipped,b.undone,{RECEIPT_COLUMNS}
        FROM page b
        {RECEIPT_JOINS}
        GROUP BY b.batch_order ORDER BY b.batch_order DESC
    """, {'household': user['household_id'], 'user': user['id'], 'after': after,
          'limit': BATCH_PAGE_SIZE + 1}).fetchall()
    receipts = [dict(row, undone=bool(row['undone'])) for row in rows[:BATCH_PAGE_SIZE]]
    return {'batches': receipts, 'next': receipts[-1]['batch_id'] if len(rows) > BATCH_PAGE_SIZE else None}


@router.post('/undo/{batch_id}')
def undo(batch_id: str, user=Depends(write_user), db=Depends(connection)):
    with db:
        batch = db.execute('SELECT * FROM exchange_batches WHERE id=? AND household_id=? AND user_id=?',
                           (batch_id,user['household_id'],user['id'])).fetchone()
        if not batch:
            raise HTTPException(404, '가져오기 기록을 찾을 수 없습니다.')
        if batch['undone']:
            return {'removed':0}
        if db.execute('SELECT 1 FROM exchange_items WHERE batch_id=? AND changed=1 LIMIT 1',(batch_id,)).fetchone():
            raise HTTPException(409, '가져온 뒤 수정한 거래가 있습니다. 해당 거래들을 먼저 확인하세요.')
        save_batch_receipts(db, batch_id)
        count = db.execute("""UPDATE entries SET deleted=1 WHERE id IN
                      (SELECT entry_id FROM exchange_items WHERE batch_id=?)""", (batch_id,)).rowcount
        db.execute('DELETE FROM exchange_items WHERE batch_id=?', (batch_id,))
        db.execute('UPDATE exchange_batches SET undone=1 WHERE id=?', (batch_id,))
    return {'removed':count}


# Represent non-printable characters unsupported by Excel without losing the whole workbook.
UNSUPPORTED_EXCEL_TEXT = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def export_rows(db, user):
    detail_labels = {
        'author_name': '작성자',
        'payer_name': '결제자',
        'merchant': '거래처',
        'tags': '태그',
        'id': '거래 ID',
        'original_entry_id': '원거래 ID',
    }
    yield [names[0] for names in LABELS.values()] + list(detail_labels.values())
    rows = db.execute(
        PUBLIC_ENTRY + """
        WHERE e.household_id=? AND e.deleted=0 ORDER BY e.transaction_date,e.id
        """,
        (user['household_id'],),
    )
    personal = user["ledger_scope"] == "personal"
    contributions = db.execute(
        (PRIVATE_RECORD if personal else SHARED_RECORD) + " AND r.cancelled=0 ORDER BY r.transaction_date,1",
        (user["household_id"],),
    )
    for row in merge(rows, contributions, key=lambda item: (item["transaction_date"], item["id"])):
        if "kind" in row.keys():
            base = [KIND_LABELS[row[field]] if field == 'kind' else row[field] for field in LABELS]
            values = base + [row[field] for field in detail_labels]
        else:
            account = row["personal_account"] if personal else row["shared_account"]
            counter = row["shared_account"] if personal else ""
            values = [row["transaction_date"], "공동 분담금", account, counter, "", row["amount_krw"], "",
                      "", "", "", "", row["id"], ""]
        yield [UNSUPPORTED_EXCEL_TEXT.sub("�", value) if isinstance(value, str) else value for value in values]


@router.get('/export.{fmt}')
def export(fmt: str, request: Request, db=Depends(connection)):
    # Entries and the contribution receipts must describe the same committed ledger.
    db.execute("BEGIN")
    rows = export_rows(db, current_user(request, db))
    if fmt == 'csv':
        target = StringIO(newline='')
        writer = csv.writer(target, quoting=csv.QUOTE_NONNUMERIC)
        formula_prefixes = ('=', '+', '-', '@', '＝', '＋', '－', '＠')
        for row in rows:
            writer.writerow([
                "'" + value if isinstance(value, str) and (
                    value.startswith(('\t', '\r', '\n')) or value.lstrip().startswith(formula_prefixes)
                ) else value
                for value in row
            ])
        content = target.getvalue().encode('utf-8-sig')
        media = 'text/csv'
    elif fmt == 'xlsx':
        book = Workbook(write_only=True)
        sheet = book.create_sheet('거래')
        for row in rows:
            cells = []
            for value in row:
                cell = WriteOnlyCell(sheet,value=value)
                if isinstance(value,str):
                    cell.data_type = 's'
                cells.append(cell)
            sheet.append(cells)
        buf = BytesIO()
        book.save(buf)
        book.close()
        content,media = buf.getvalue(), XLSX_TYPE
    else:
        raise HTTPException(404, '지원하지 않는 내보내기 형식입니다.')
    return Response(content, media_type=media, headers={
        'Content-Disposition': f'attachment; filename="family-ledger.{fmt}"', 'Cache-Control':'no-store'})
