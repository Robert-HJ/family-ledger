"""Household category catalogue, budget envelopes, and scheduled ledger entries."""

from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime
import json
import sqlite3
from typing import Annotated, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from ledger.auth import current_user, write_user
from ledger.storage import Amount, EntryFields, Kind, Label, Note, Tags, connection, insert_entry, with_exact_won

router = APIRouter(prefix='/api')
User = Annotated[dict, Depends(current_user)]
WriteUser = Annotated[dict, Depends(write_user)]
Database = Annotated[sqlite3.Connection, Depends(connection)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]
Key = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
Month = Annotated[str, StringConstraints(pattern=r'^[0-9]{4}-(0[1-9]|1[0-2])$')]
MAX_SCHEDULE_POST_COUNT = 120
DEFAULTS = {
    'income': ('급여', '사업', '이자', '기타'),
    'expense': ('식비', '생활용품', '주거 및 공과금', '교통 및 차량', '건강', '교육 및 돌봄',
                '문화 및 여가', '의류 및 미용', '경조 및 선물', '세금 및 보험', '기타'),
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS planning_categories (
    id TEXT PRIMARY KEY, household_id TEXT NOT NULL REFERENCES households(id), kind TEXT NOT NULL,
    name TEXT NOT NULL, parent_id TEXT REFERENCES planning_categories(id),
    path TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS planning_categories_family ON planning_categories(household_id);
CREATE TABLE IF NOT EXISTS planning_category_paths (
    household_id TEXT NOT NULL, kind TEXT NOT NULL, path TEXT NOT NULL,
    category_id TEXT NOT NULL REFERENCES planning_categories(id),
    PRIMARY KEY(household_id,kind,path)
);
CREATE TABLE IF NOT EXISTS planning_budgets (
    id TEXT PRIMARY KEY, household_id TEXT NOT NULL REFERENCES households(id),
    month TEXT NOT NULL, category_id TEXT NOT NULL, amount_krw INTEGER NOT NULL,
    UNIQUE(household_id,month,category_id)
);
CREATE TABLE IF NOT EXISTS planning_templates (
    id TEXT PRIMARY KEY, household_id TEXT NOT NULL REFERENCES households(id),
    author_id TEXT NOT NULL REFERENCES users(id), client_id TEXT NOT NULL, data TEXT NOT NULL,
    mode TEXT NOT NULL, posted_count INTEGER NOT NULL DEFAULT 0, removed INTEGER NOT NULL DEFAULT 0,
    UNIQUE(household_id,author_id,client_id)
);
CREATE INDEX IF NOT EXISTS planning_templates_family ON planning_templates(household_id,mode);
"""


def initialize(db):
    for statement in SCHEMA.strip().split(';'):
        if statement.strip():
            db.execute(statement)


def today():
    return datetime.now(ZoneInfo('Asia/Seoul')).date()


class RequestModel(BaseModel):
    model_config = ConfigDict(extra='forbid')


class CategoryInput(RequestModel):
    name: Name
    kind: Literal['income', 'expense']
    parent_id: Key | None = None


class CategoryChange(RequestModel):
    name: Name | None = None
    archived: bool | None = None


class BudgetInput(RequestModel):
    month: Month
    category: Label
    amount_krw: Amount


class TemplateInput(RequestModel):
    name: Name
    kind: Kind
    amount_krw: Amount
    category: Label = ''
    account: Label
    counter_account: Label = ''
    memo: Note = ''
    client_id: Key | None = None

    @model_validator(mode='after')
    def validate_ledger_fields(self):
        # Use the same normalization and transfer rules as manually entered transactions.
        fields = self.model_dump(include={'kind', 'amount_krw', 'category', 'account', 'counter_account', 'memo'})
        canonical = EntryFields(transaction_date=date(2000, 1, 1), **fields)
        self.category = canonical.category
        return self


class PresetInput(TemplateInput):
    merchant: Label = ''
    tags: Tags = Field(default_factory=list)

    @field_validator('tags')
    @classmethod
    def unique_tags(cls, tags):
        return list(dict.fromkeys(tags))


class ScheduleInput(TemplateInput):
    mode: Literal['monthly', 'installment']
    start_date: date
    count: Annotated[int, Field(strict=True, ge=1, le=120)] | None = None

    @field_validator('start_date', mode='before')
    @classmethod
    def require_calendar_date(cls, value):
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError('시작일은 YYYY-MM-DD 형식으로 입력하세요.')
        return value

    @model_validator(mode='after')
    def validate_schedule(self):
        if not 1900 <= self.start_date.year <= 2200:
            raise ValueError('시작일은 1900년에서 2200년 사이여야 합니다.')
        if self.mode == 'installment' and (
            self.kind != 'expense' or self.count is None or self.amount_krw < self.count
        ):
            raise ValueError('할부는 회차별 금액이 1원 이상인 지출에서 설정하세요.')
        return self


class SchedulePostingInput(RequestModel):
    through_count: Annotated[int, Field(strict=True, gt=0)]


def owner(user):
    if user['role'] != 'owner':
        raise HTTPException(403, '가구 관리자만 변경할 수 있습니다.')


def get_category(db, family, key):
    row = db.execute('SELECT * FROM planning_categories WHERE household_id=? AND id=?',
                     (family, key)).fetchone()
    if row is None:
        raise HTTPException(404, '분류를 찾을 수 없습니다.')
    return row


def category_json(row):
    return {k: row[k] for k in ('id', 'kind', 'name', 'parent_id', 'path')} | {'archived': bool(row['archived'])}


def reserve_path(db, family, kind, path, key):
    db.execute('INSERT OR IGNORE INTO planning_category_paths VALUES(?,?,?,?)', (family, kind, path, key))
    match = db.execute('SELECT category_id FROM planning_category_paths WHERE household_id=? AND kind=? AND path=?',
                       (family, kind, path)).fetchone()
    if match['category_id'] != key:
        raise HTTPException(409, '이 이름을 사용한 분류가 있습니다.')


def create_category(db, family, name, kind, parent):
    if '>' in name:
        raise HTTPException(422, '분류 이름에 계층 구분 기호를 사용할 수 없습니다.')
    if parent and (parent['parent_id'] or parent['archived'] or parent['kind'] != kind):
        raise HTTPException(422, '같은 종류의 사용 중인 대분류를 선택하세요.')
    key = uuid4().hex
    path = f"{parent['name']} > {name}" if parent else name
    db.execute('INSERT INTO planning_categories(id,household_id,kind,name,parent_id,path) VALUES(?,?,?,?,?,?)',
               (key, family, kind, name, parent['id'] if parent else None, path))
    reserve_path(db, family, kind, path, key)
    return get_category(db, family, key)


def seed(db, family):
    if db.execute('SELECT 1 FROM planning_categories WHERE household_id=? LIMIT 1', (family,)).fetchone():
        return
    for kind, names in DEFAULTS.items():
        for name in names:
            parent = create_category(db, family, name, kind, None)
            if name == '식비':
                for child in ('장보기', '외식'):
                    create_category(db, family, child, kind, parent)


def ensure_categories(db, family):
    if not db.execute('SELECT 1 FROM planning_categories WHERE household_id=? LIMIT 1', (family,)).fetchone():
        with db:
            db.execute('BEGIN IMMEDIATE')
            seed(db, family)


@router.get('/categories')
def categories(user: User, db: Database):
    family = user['household_id']
    ensure_categories(db, family)
    return [category_json(row) for row in db.execute(
        'SELECT * FROM planning_categories WHERE household_id=? ORDER BY kind,path', (family,))]


@router.post('/categories', status_code=201)
def add_category(payload: CategoryInput, user: WriteUser, db: Database):
    owner(user)
    family = user['household_id']
    with db:
        seed(db, family)
        parent = get_category(db, family, payload.parent_id) if payload.parent_id else None
        return category_json(create_category(db, family, payload.name, payload.kind, parent))


@router.patch('/categories/{key}')
def change_category(key: str, payload: CategoryChange, user: WriteUser, db: Database):
    owner(user)
    family = user['household_id']
    with db:
        item = get_category(db, family, key)
        if payload.name is None and payload.archived is None:
            raise HTTPException(422, '변경할 이름 또는 보관 상태를 입력하세요.')
        if payload.name is not None:
            if '>' in payload.name:
                raise HTTPException(422, '분류 이름에 계층 구분 기호를 사용할 수 없습니다.')
            parent = get_category(db, family, item['parent_id']) if item['parent_id'] else None
            path = f"{parent['name']} > {payload.name}" if parent else payload.name
            reserve_path(db, family, item['kind'], path, key)
            db.execute('UPDATE planning_categories SET name=?,path=? WHERE id=?', (payload.name, path, key))
            for child in db.execute('SELECT * FROM planning_categories WHERE parent_id=?', (key,)).fetchall():
                child_path = f"{payload.name} > {child['name']}"
                reserve_path(db, family, item['kind'], child_path, child['id'])
                db.execute('UPDATE planning_categories SET path=? WHERE id=?', (child_path, child['id']))
        if payload.archived is not None:
            if not payload.archived and item['parent_id'] and get_category(db, family, item['parent_id'])['archived']:
                raise HTTPException(422, '대분류를 먼저 복원하세요.')
            db.execute('UPDATE planning_categories SET archived=? WHERE id=?', (int(payload.archived), key))
            if payload.archived:
                db.execute('UPDATE planning_categories SET archived=1 WHERE parent_id=?', (key,))
        return category_json(get_category(db, family, key))


def expense_category_aliases(db, family):
    return db.execute("""
        SELECT a.path,c.id,p.id AS parent_id,c.path AS current_path,
               COALESCE(p.path,c.path) AS current_group
        FROM planning_category_paths a
        JOIN planning_categories c ON c.id=a.category_id AND c.household_id=a.household_id AND c.kind=a.kind
        LEFT JOIN planning_categories p ON p.id=c.parent_id AND p.household_id=c.household_id AND p.kind=c.kind
        WHERE a.household_id=? AND a.kind='expense'
    """, (family,)).fetchall()


def report_category_paths(db, family):
    ensure_categories(db, family)
    return {row['path']: (row['current_group'], row['current_path']) for row in expense_category_aliases(db, family)}


def budget_results(db, family, month):
    rows = db.execute("""
        SELECT id,category_id,amount_krw FROM planning_budgets
        WHERE household_id=? AND month=? ORDER BY category_id,id
    """, (family, month)).fetchall()
    if not rows:
        return []
    paths = expense_category_aliases(db, family)
    classified = {r['path']: (r['id'], r['parent_id']) for r in paths}
    labels = {r['id']: r['current_path'] for r in paths}
    spent = defaultdict(int)
    entries = db.execute("""
        SELECT category,kind,amount_krw FROM entries
        WHERE household_id=? AND deleted=0 AND kind IN ('expense','refund')
          AND transaction_date >= ? AND transaction_date < ?
    """, (family, month+'-01', month+'-32'))
    for entry in entries:
        net = -entry['amount_krw'] if entry['kind'] == 'refund' else entry['amount_krw']
        spent[''] += net
        for cid in classified.get(entry['category'], ()):
            if cid:
                spent[cid] += net
    return [
        with_exact_won({
            'id': row['id'],
            'month': month,
            'category': labels.get(row['category_id'], ''),
            'amount_krw': row['amount_krw'],
            'spent_krw': spent[row['category_id']],
            'remaining_krw': row['amount_krw'] - spent[row['category_id']],
        })
        for row in rows
    ]


@router.get('/budgets')
def budgets(month: Month, user: User, db: Database):
    return budget_results(db, user['household_id'], month)


@router.put('/budgets')
def save_budget(payload: BudgetInput, user: WriteUser, db: Database):
    owner(user)
    family = user['household_id']
    with db:
        seed(db, family)
        category_id, name = '', ''
        if payload.category:
            row = db.execute("""
                SELECT id,path FROM planning_categories WHERE household_id=? AND path=?
                  AND kind='expense' AND archived=0
            """, (family, payload.category)).fetchone()
            if row is None:
                raise HTTPException(422, '사용 중인 지출 분류를 먼저 선택하거나 추가하세요.')
            category_id, name = row['id'], row['path']
        db.execute("""
            INSERT INTO planning_budgets VALUES(?,?,?,?,?)
            ON CONFLICT(household_id,month,category_id) DO UPDATE SET amount_krw=excluded.amount_krw
        """, (uuid4().hex, family, payload.month, category_id, payload.amount_krw))
        return next(b for b in budget_results(db, family, payload.month) if b['category'] == name)


@router.delete('/budgets/{key}', status_code=204)
def delete_budget(key: str, user: WriteUser, db: Database):
    owner(user)
    with db:
        deleted = db.execute('DELETE FROM planning_budgets WHERE id=? AND household_id=?',
                             (key, user['household_id'])).rowcount
        if not deleted:
            raise HTTPException(404, '예산을 찾을 수 없습니다.')
    return Response(status_code=204)


def occurrence(start, index):
    year, month_index = divmod(start.year * 12 + start.month - 1 + index, 12)
    month = month_index + 1
    return date(year, month, min(start.day, monthrange(year, month)[1]))


def occurrence_amount(template, index):
    if template['mode'] == 'monthly':
        return template['amount_krw']
    base, remainder = divmod(template['amount_krw'], template['count'])
    return base + int(index < remainder)


def template_json(row):
    data = json.loads(row['data'])
    data.update(id=row['id'], author_id=row['author_id'])
    if row['mode'] == 'preset':
        return {'merchant': '', 'tags': []} | data
    start = date.fromisoformat(data['start_date'])
    now = today()
    last = (now.year - start.year) * 12 + now.month - start.month
    due = max(0, last + 1 - (now < occurrence(start, last))) if last >= 0 else 0
    done = row['posted_count']
    limit = data['count']
    if limit is not None:
        due = min(due, limit)
    active = not row['removed'] and (limit is None or done < limit)
    due_count = max(0, due - done) if active else 0
    next_date = occurrence(start, done).isoformat() if active else None
    batch_count = min(MAX_SCHEDULE_POST_COUNT, due_count)
    posting = None
    if batch_count:
        through_count = done + batch_count
        posting = {
            'through_count': through_count, 'count': batch_count, 'first_date': next_date,
            'last_date': occurrence(start, through_count - 1).isoformat(),
            'amount_krw': str(sum(occurrence_amount(data, index) for index in range(done, through_count))),
        }
    return data | {
        'posted_count': done, 'due_count': due_count, 'active': active,
        'next_date': next_date, 'posting': posting,
        'next_amount_krw': occurrence_amount(data, done) if active else None,
    }


def template_response(db, row):
    template = template_json(row)
    if row['mode'] == 'preset':
        return template

    history = {'count': 0, 'latest': None}
    if row['posted_count']:
        prefix = f"plan:{row['id']}:"
        # A schedule consumes each index once. Read the matching live entries for display
        # without reopening any occurrence whose entry was edited or deleted.
        latest = db.execute("""
            WITH posted AS (
                SELECT client_id, transaction_date, amount_krw,
                       CAST(substr(client_id, length(:prefix) + 1) AS INTEGER) AS occurrence_index
                FROM entries
                WHERE household_id=:family AND author_id=:author AND deleted=0
                  AND client_id >= :prefix || '0' AND client_id < :prefix || ':'
            )
            SELECT occurrence_index, transaction_date, amount_krw, count(*) OVER () AS live_count
            FROM posted
            WHERE occurrence_index < :posted_count AND client_id = :prefix || occurrence_index
            ORDER BY occurrence_index DESC LIMIT 1
        """, {'prefix': prefix, 'family': row['household_id'], 'author': row['author_id'],
              'posted_count': row['posted_count']}).fetchone()
        if latest:
            start = date.fromisoformat(template['start_date'])
            history = {'count': latest['live_count'], 'latest': {
                'scheduled_date': occurrence(start, latest['occurrence_index']).isoformat(),
                'transaction_date': latest['transaction_date'],
                'amount_krw': latest['amount_krw'],
            }}
    return template | {'posted_history': history}


def save_template(db, user, payload, mode):
    data = payload.model_dump(mode='json', exclude={'client_id'})
    if mode == 'preset':
        # Empty details keep the original serialized form for pre-upgrade retries.
        for field in ('merchant', 'tags'):
            if not data[field]:
                del data[field]
    serialized = json.dumps(data, ensure_ascii=False, sort_keys=True)
    client_id = payload.client_id or uuid4().hex
    with db:
        db.execute("""
            INSERT INTO planning_templates(id,household_id,author_id,client_id,data,mode)
            VALUES(?,?,?,?,?,?) ON CONFLICT(household_id,author_id,client_id) DO NOTHING
        """, (uuid4().hex, user['household_id'], user['id'], client_id, serialized, mode))
        row = db.execute("""
            SELECT * FROM planning_templates WHERE household_id=? AND author_id=? AND client_id=?
        """, (user['household_id'], user['id'], client_id)).fetchone()
        if row['data'] != serialized or row['mode'] != mode:
            raise HTTPException(409, '이미 사용한 요청의 내용이 달라졌습니다.')
        if row['removed']:
            raise HTTPException(410, '이미 삭제한 항목입니다.')
        return template_response(db, row)


def templates(db, user, preset):
    rows = db.execute("""
        SELECT * FROM planning_templates WHERE household_id=? AND (mode='preset')=?
          AND removed=0 ORDER BY rowid DESC
    """, (user['household_id'], int(preset)))
    return [template_response(db, row) for row in rows]


def authored_template(db, user, key, preset):
    row = db.execute("""
        SELECT * FROM planning_templates WHERE id=? AND household_id=? AND (mode='preset')=? AND removed=0
    """, (key, user['household_id'], int(preset))).fetchone()
    if row is None:
        raise HTTPException(404, '항목을 찾을 수 없습니다.')
    if row['author_id'] != user['id']:
        raise HTTPException(403, '작성자만 변경할 수 있습니다.')
    return row


def remove_template(db, user, key, preset):
    with db:
        authored_template(db, user, key, preset)
        db.execute('UPDATE planning_templates SET removed=1 WHERE id=?', (key,))
    return Response(status_code=204)


@router.get('/presets')
def presets(user: User, db: Database):
    return templates(db, user, True)


@router.post('/presets', status_code=201)
def add_preset(payload: PresetInput, user: WriteUser, db: Database):
    return save_template(db, user, payload, 'preset')


@router.delete('/presets/{key}', status_code=204)
def delete_preset(key: str, user: WriteUser, db: Database):
    return remove_template(db, user, key, True)


@router.get('/schedules')
def schedules(user: User, db: Database):
    return templates(db, user, False)


@router.post('/schedules', status_code=201)
def add_schedule(payload: ScheduleInput, user: WriteUser, db: Database):
    return save_template(db, user, payload, payload.mode)


@router.delete('/schedules/{key}', status_code=204)
def stop_schedule(key: str, user: WriteUser, db: Database):
    return remove_template(db, user, key, False)


@router.post('/schedules/{key}/post-due')
def post_due(key: str, user: WriteUser, db: Database):
    return post_schedule(key, user, db)


@router.post('/schedules/{key}/post-through')
def post_through(key: str, payload: SchedulePostingInput, user: WriteUser, db: Database):
    result = post_schedule(key, user, db, payload.through_count)
    return result | {'amount_krw_exact': str(result['amount_krw'])}


def post_schedule(key, user, db, through_count=None):
    with db:
        template = template_json(authored_template(db, user, key, False))
        start = date.fromisoformat(template['start_date'])
        before = template['posted_count']
        max_count = min(MAX_SCHEDULE_POST_COUNT, template['due_count'])
        batch_count = max_count
        if through_count is None:
            # Older clients send no confirmation bound. Only the first sole due occurrence is unambiguous.
            if batch_count and (before != 0 or template['due_count'] != 1):
                raise HTTPException(409, '화면을 새로고침하거나 앱을 업데이트한 뒤 기록할 회차를 확인해 주세요.')
        else:
            # The bound is absolute, so retries cannot consume the next batch.
            batch_count = max(0, through_count - before)
            if batch_count > max_count:
                raise HTTPException(409, f'오늘까지 예정된 회차만 한 번에 최대 {MAX_SCHEDULE_POST_COUNT}건 기록할 수 있습니다.')
        total = 0
        for index in range(before, before + batch_count):
            fields = {k: template[k] for k in ('kind','account','counter_account','category','memo')}
            fields.update(transaction_date=occurrence(start, index).isoformat(),
                          amount_krw=occurrence_amount(template, index))
            insert_entry(db, user, f'plan:{key}:{index}', fields)
            total += fields['amount_krw']
        if batch_count:
            db.execute('UPDATE planning_templates SET posted_count=? WHERE id=?', (before + batch_count, key))
        return {'posted_count': batch_count, 'amount_krw': total, 'remaining_due': template['due_count'] - batch_count}
