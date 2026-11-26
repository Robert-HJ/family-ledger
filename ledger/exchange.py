"""Household-scoped XLSX preview, selective import, reconciliation and export."""
import csv
from dataclasses import asdict
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO, StringIO
import json
import re
import time
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.utils.datetime import from_excel
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError
from starlette.concurrency import run_in_threadpool

from .auth import current_user
from .monthly import Entry, monthly_totals
from .storage import ENTRY_FIELDS, EntryFields, connection, insert_entry


router = APIRouter(prefix='/api/exchange')
MAX_FILE = 4 * 1024 * 1024
MAX_INFLATED = 16 * 1024 * 1024
MAX_ROWS = 3000
MAX_COLS = 64
PREVIEW_TTL = 20 * 60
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
KIND_MAP = {**{v:k for k,v in KIND_LABELS.items()}, **{k:k for k in KIND_LABELS}}
REQUIRED = ('transaction_date', 'kind', 'account', 'amount_krw')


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
    """)


def fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(encoded.encode('utf-8')).hexdigest()


def header_mapping(columns, custom):
    by_name = {c.replace(' ', '').casefold(): c for c in columns}
    result = {}
    for key, labels in LABELS.items():
        if key in custom:
            column = custom[key]
            if column and column not in columns:
                raise HTTPException(422, '지정한 열 제목이 시트에 없습니다.')
        else:
            column = next((by_name[label.replace(' ', '').casefold()] for label in (*labels, key)
                           if label.replace(' ', '').casefold() in by_name), None)
        if column:
            if column in result.values():
                raise HTTPException(422, '한 열을 두 항목에 연결할 수 없습니다.')
            result[key] = column
    return result


def normalize(cells, positions, epoch):
    values = {}
    for field, index in positions.items():
        cell = cells[index]
        if cell.data_type in ('f', 'e'):
            raise ValueError('수식 또는 오류 셀을 값으로 변환한 뒤 다시 시도하세요.')
        values[field] = cell.value
    raw_date = values['transaction_date']
    if isinstance(raw_date, (int, float)) and not isinstance(raw_date, bool):
        try:
            raw_date = from_excel(raw_date, epoch)
        except (ValueError, OverflowError):
            raise ValueError('거래 날짜가 올바르지 않습니다.') from None
    if isinstance(raw_date, datetime):
        raw_date = raw_date.date()
    if isinstance(raw_date, str):
        raw_date = raw_date.strip().replace('.', '-').replace('/', '-')
    amount = values['amount_krw']
    if isinstance(amount, str) and re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', amount.strip()):
        amount = int(amount.strip().replace(',', ''))
    if isinstance(amount, float) and amount.is_integer():
        amount = int(amount)
    kind = str(values['kind'] or '').strip().replace(' ', '').casefold()
    fields = {f: str(values.get(f) or '').strip() for f in ('category','account','counter_account','memo')}
    if 'category' not in positions and kind not in ('이체', 'transfer', '카드대금납부', 'card_payment'):
        fields['category'] = '미분류'
    fields.update(transaction_date=raw_date, amount_krw=amount, kind=KIND_MAP.get(kind, kind))
    try:
        return EntryFields.model_validate(fields).model_dump(mode='json')
    except ValidationError as exc:
        error = exc.errors(include_input=False)[0]
        key = error['loc'][0] if error['loc'] else None
        if key in LABELS:
            raise ValueError(f"{LABELS[key][0]} 값을 확인하세요.") from None
        raise ValueError('거래 종류와 분류, 출금·입금 자산을 확인하세요.') from None


def parse_workbook(content, sheet_name, custom):
    try:
        with ZipFile(BytesIO(content)) as archive:
            parts = archive.infolist()
            if len(parts) > 512 or sum(p.file_size for p in parts) > MAX_INFLATED:
                raise HTTPException(413, '압축 해제한 파일이 너무 큽니다. 시트를 나눠 주세요.')
            if len({p.filename for p in parts}) != len(parts):
                raise ValueError('duplicate ZIP members')
            if any(part.filename.casefold().endswith('vbaproject.bin') for part in parts):
                raise HTTPException(422, '매크로 없는 XLSX 파일을 선택하세요.')
        book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
        try:
            sheets = [ws.title for ws in book.worksheets if ws.sheet_state == 'visible']
            if not sheets or (sheet_name is not None and sheet_name not in sheets):
                raise HTTPException(422, '표시된 시트 중 하나를 선택하세요.')
            sheet = book[sheet_name or sheets[0]]
            if (sheet.max_row or 0) > MAX_ROWS + 1 or (sheet.max_column or 0) > MAX_COLS:
                raise HTTPException(413, '시트 한도는 거래 3,000행, 64열입니다.')
            # Some exporters under-report the sheet dimensions. Read within our own bounds.
            sheet.reset_dimensions()
            rows = sheet.iter_rows(max_col=MAX_COLS+1)
            headers = next(rows, ())
            names = [str(cell.value or '').strip() for cell in headers]
            if names and names[-1]:
                raise HTTPException(413, '시트 한도는 64열입니다.')
            columns = [n for n in names if n]
            if len(set(columns)) != len(columns):
                raise HTTPException(422, '서로 다른 열 제목을 사용해 주세요.')
            mapping = header_mapping(columns, custom)
            missing = [k for k in REQUIRED if k not in mapping]
            result = dict(sheets=sheets, sheet=sheet.title, columns=columns, mapping=mapping,
                          missing=missing, preview_id=None, rows=[], totals={})
            if missing:
                return result
            positions = {field: names.index(col) for field,col in mapping.items()}
            for number, cells in enumerate(rows, start=2):
                if number > MAX_ROWS+1:
                    raise HTTPException(413, '시트 한도는 거래 3,000행입니다.')
                if not any(c.value is not None for c in cells):
                    continue
                try:
                    fields = normalize(cells, positions, book.epoch)
                    result['rows'].append(dict(row=number, **fields, status='ready', message=''))
                except ValueError as e:
                    result['rows'].append(dict(row=number, status='error', message=str(e)))
            return result
        finally:
            book.close()
    except HTTPException:
        raise
    except Exception as exc:
        # openpyxl and its XML backend expose different errors for malformed OOXML.
        raise HTTPException(422, '읽을 수 있는 XLSX 파일과 첫 행의 열 제목을 확인하세요.') from exc


def imported_rows(db, household, source):
    return {
        row['row_number']
        for row in db.execute(
            'SELECT row_number FROM exchange_items WHERE household_id=? AND source=?',
            (household, source),
        )
    }


def has_overlap(db, household, row):
    return db.execute("""
        SELECT 1 FROM entries WHERE household_id=? AND deleted=0
          AND transaction_date=? AND kind=? AND amount_krw=? AND account=? LIMIT 1
    """, (household, row['transaction_date'], row['kind'], row['amount_krw'], row['account'])).fetchone() is not None


def prepare_preview(content, sheet, custom, user, db):
    result = parse_workbook(content, sheet, custom)
    if result['missing']:
        return result
    rows = result['rows']
    valid = [row for row in rows if row['status'] != 'error']
    if not valid:
        return result
    household = user['household_id']
    fields_by_row = {str(row['row']): {k: row[k] for k in ENTRY_FIELDS} for row in valid}
    source = fingerprint(fields_by_row)
    summary_entries = (Entry(household,date.fromisoformat(r['transaction_date']),r['kind'],r['amount_krw'])
                       for r in valid)
    result['totals'] = {m: asdict(t) for m,t in monthly_totals(summary_entries, household_id=household).items()}
    preview_id = uuid4().hex
    now = int(time.time())
    with db:
        db.execute('BEGIN IMMEDIATE')
        imported = imported_rows(db, household, source)
        for row in valid:
            if row['row'] in imported:
                row.update(status='duplicate', message='이 시트에서 이미 가져온 행입니다.')
            elif has_overlap(db, household, row):
                row.update(status='overlap', message='같은 날짜·자산·금액의 기존 거래가 있습니다.')
            fields_by_row[str(row['row'])]['status'] = row['status']
        db.execute('DELETE FROM exchange_previews WHERE expires_at<=?', (now,))
        db.execute("""DELETE FROM exchange_previews WHERE id IN
          (SELECT id FROM exchange_previews WHERE user_id=? ORDER BY rowid DESC LIMIT -1 OFFSET 3)""",
          (user['id'],))
        db.execute('INSERT INTO exchange_previews VALUES (?,?,?,?,?,?)', (
            preview_id,household,user['id'],source,json.dumps(fields_by_row,ensure_ascii=False),now+PREVIEW_TTL))
    result['preview_id'] = preview_id
    return result


@router.post('/preview')
async def preview(request: Request, sheet: str | None = Query(None, max_length=128),
                  mapping: str = Query('{}', max_length=3000), db=Depends(connection), user=Depends(current_user)):
    try:
        custom = json.loads(mapping)
    except ValueError:
        raise HTTPException(422, '열 연결 형식을 확인하세요.') from None
    if not isinstance(custom, dict) or set(custom).difference(LABELS) or not all(
            isinstance(value,str) for value in custom.values()):
        raise HTTPException(422, '열 연결 형식을 확인하세요.')
    content = bytearray()
    async for chunk in request.stream():
        if len(content)+len(chunk) > MAX_FILE:
            raise HTTPException(413, '4MB 이하의 XLSX 파일을 선택하세요.')
        content.extend(chunk)
    return await run_in_threadpool(prepare_preview, bytes(content), sheet, custom, user, db)


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preview_id: str = Field(min_length=1, max_length=64)
    rows: list[StrictInt] = Field(min_length=1, max_length=MAX_ROWS)


@router.post('/commit')
def commit(payload: Selection, user=Depends(current_user), db=Depends(connection)):
    numbers = sorted(set(payload.rows))
    if len(numbers) != len(payload.rows):
        raise HTTPException(422, '선택한 행 번호가 중복됩니다.')
    signature = fingerprint(numbers)
    scope = (payload.preview_id,user['household_id'],user['id'])
    with db:
        db.execute('BEGIN IMMEDIATE')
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
            status = 'overlap' if has_overlap(db, household, row) else 'ready'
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
        db.execute('DELETE FROM exchange_previews WHERE id=?', (payload.preview_id,))
    return dict(batch_id=batch,added=added,skipped=skipped)


@router.post('/undo/{batch_id}')
def undo(batch_id: str, user=Depends(current_user), db=Depends(connection)):
    with db:
        db.execute('BEGIN IMMEDIATE')
        batch = db.execute('SELECT * FROM exchange_batches WHERE id=? AND household_id=? AND user_id=?',
                           (batch_id,user['household_id'],user['id'])).fetchone()
        if not batch:
            raise HTTPException(404, '가져오기 기록을 찾을 수 없습니다.')
        if batch['undone']:
            return {'removed':0}
        if db.execute('SELECT 1 FROM exchange_items WHERE batch_id=? AND changed=1 LIMIT 1',(batch_id,)).fetchone():
            raise HTTPException(409, '가져온 뒤 수정한 거래가 있습니다. 해당 거래들을 먼저 확인하세요.')
        count = db.execute("""UPDATE entries SET deleted=1 WHERE id IN
                      (SELECT entry_id FROM exchange_items WHERE batch_id=?)""", (batch_id,)).rowcount
        db.execute('DELETE FROM exchange_items WHERE batch_id=?', (batch_id,))
        db.execute('UPDATE exchange_batches SET undone=1 WHERE id=?', (batch_id,))
    return {'removed':count}


def export_rows(db, user):
    yield [names[0] for names in LABELS.values()]
    rows = db.execute('SELECT * FROM entries WHERE household_id=? AND deleted=0 ORDER BY transaction_date,id',
                      (user['household_id'],))
    for row in rows:
        yield [KIND_LABELS[row[f]] if f=='kind' else row[f] for f in LABELS]


@router.get('/export.{fmt}')
def export(fmt: str, user=Depends(current_user), db=Depends(connection)):
    rows = export_rows(db,user)
    if fmt == 'csv':
        target = StringIO(newline='')
        writer = csv.writer(target)
        for row in rows:
            writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(('=', '+', '-', '@')) else v
                             for v in row])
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
