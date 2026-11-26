import csv
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from ledger.server import create_app


FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures/household-example.xlsx'
HEADERS = ['날짜', '종류', '자산', '상대 자산', '분류', '금액(원)', '메모']


def workbook(headers, *rows):
    book = Workbook()
    sheet = book.active
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    out = BytesIO()
    book.save(out)
    book.close()
    return out.getvalue()


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = create_app(Path(tmp.name) / 'ledger.db')
        self.owner = self.client('owner')

    def client(self, name, invite_code=None):
        c = TestClient(self.app, base_url='https://ledger.test')
        self.addCleanup(c.close)
        fields = dict(email=name+'@example.test', password='a safe test password', name=name)
        if invite_code:
            fields['invite_code'] = invite_code
        resp = c.post('/api/auth/register', json=fields)
        self.assertTrue(resp.is_success, resp.text)
        return c

    def preview(self, content, client=None, **params):
        return (client or self.owner).post('/api/exchange/preview', content=content,
            headers={'content-type': 'application/octet-stream'}, params=params)

    def commit(self, preview, rows=None, client=None):
        ids = rows if rows is not None else [r['row'] for r in preview['rows']]
        return (client or self.owner).post('/api/exchange/commit', json={
            'preview_id': preview['preview_id'], 'rows': ids})

    def test_fixture_preview_is_read_only_and_commit_replay_safe(self):
        data = FIXTURE.read_bytes()
        response = self.preview(data)
        self.assertTrue(response.is_success, response.text)
        p = response.json()
        self.assertEqual(len(p['rows']), 8)
        self.assertEqual(p['totals']['2026-11']['net_expense_krw'], 90000)
        self.assertEqual(p['totals']['2026-12']['net_expense_krw'], -10000)
        self.assertEqual(self.owner.get('/api/entries?month=2026-11').json(), [])
        self.assertTrue(all(r['status']=='ready' for r in p['rows']))
        first = self.commit(p)
        self.assertTrue(first.is_success, first.text)
        self.assertEqual(first.json()['added'], 8)
        self.assertEqual(self.commit(p).json(), first.json())
        self.assertEqual(self.commit(p, [2]).status_code, 409)
        again = self.preview(data).json()
        self.assertTrue(all(r['status']=='duplicate' for r in again['rows']))
        self.assertEqual(self.commit(again).json()['added'], 0)
        self.assertEqual(len(self.owner.get('/api/entries?month=2026-11').json()), 7)

    def test_ownership_selection_safe_undo_and_reimport(self):
        member = self.client('member', self.owner.post('/api/invites', json={}).json()['code'])
        outsider = self.client('other')
        data = FIXTURE.read_bytes()
        p = self.preview(data).json()
        self.assertEqual(self.commit(p, [2], member).status_code,404)
        batch = self.commit(p, [2,3]).json()['batch_id']
        self.assertEqual(self.owner.get('/api/summary?month=2026-11').json()['transaction_count'], 2)
        self.assertEqual(outsider.get('/api/exchange/export.xlsx').status_code,200)
        book = load_workbook(BytesIO(outsider.get('/api/exchange/export.xlsx').content), read_only=True)
        self.addCleanup(book.close)
        self.assertEqual(len(list(book.active.values)), 1)
        self.assertEqual(member.post('/api/exchange/undo/'+batch,json={}).status_code,404)
        self.assertEqual(self.owner.post('/api/exchange/undo/'+batch,json={}).json()['removed'],2)
        self.assertEqual(self.owner.post('/api/exchange/undo/'+batch,json={}).json()['removed'],0)
        self.assertEqual(self.commit(self.preview(data).json(),[2,3]).json()['added'],2)

    def test_edited_batch_cannot_be_partially_undone(self):
        p = self.preview(FIXTURE.read_bytes()).json()
        batch = self.commit(p, [2,3]).json()['batch_id']
        entry = self.owner.get('/api/entries?month=2026-11').json()[0]
        self.assertTrue(self.owner.patch('/api/entries/'+entry['id'], json={'memo':'수정'}).is_success)
        self.assertEqual(self.owner.post('/api/exchange/undo/'+batch,json={}).status_code, 409)
        self.assertEqual(len(self.owner.get('/api/entries?month=2026-11').json()),2)

    def test_custom_mapping_and_invalid_selection_rollback(self):
        stream = workbook(['시점','분류구분','계좌명','비목','원화'], ['2026-11-01','지출','현금','식비',1200],
                          ['합계',None,None,None,1200])
        pre = self.preview(stream).json()
        self.assertTrue(pre['missing'])
        self.assertIsNone(pre['preview_id'])
        mapping={'transaction_date':'시점','kind':'분류구분','account':'계좌명','category':'비목','amount_krw':'원화'}
        p = self.preview(stream,mapping=json.dumps(mapping)).json()
        self.assertEqual([x['status'] for x in p['rows']],['ready','error'])
        self.assertEqual(self.commit(p,[2,3]).status_code,422)
        self.assertEqual(self.owner.get('/api/entries?month=2026-11').json(), [])
        self.assertEqual(self.commit(p,[2]).json()['added'],1)

    def test_cross_file_overlap_is_a_warning_and_export_is_formula_safe(self):
        row=['2026-11-03','지출','생활비통장','','식비',1200,'+주문']
        p=self.preview(workbook(HEADERS,row)).json()
        self.commit(p)
        p2=self.preview(workbook(HEADERS,row,['2026-11-08','지출','현금','','교통',3200,'버스'])).json()
        self.assertEqual([r['status'] for r in p2['rows']],['overlap','ready'])
        self.assertEqual(self.commit(p2,[3]).json()['added'],1)
        export=self.owner.get('/api/exchange/export.csv')
        records=list(csv.DictReader(StringIO(export.content.decode('utf-8-sig'))))
        self.assertIn("'+주문", [r['메모'] for r in records])
        book=load_workbook(BytesIO(self.owner.get('/api/exchange/export.xlsx').content))
        self.addCleanup(book.close)
        self.assertTrue(all(cell.data_type!='f' for row_values in book.active for cell in row_values))

    def test_stale_overlapping_file_requires_a_new_preview(self):
        row=['2026-11-03','지출','생활비통장','','식비',1200,'장보기']
        first = self.preview(workbook(HEADERS,row)).json()
        second_file = workbook(HEADERS,row,['2026-11-08','지출','현금','','교통',3200,'버스'])
        second = self.preview(second_file).json()
        self.assertTrue(self.commit(first).is_success)
        self.assertEqual(self.commit(second).status_code,409)
        self.assertEqual(len(self.owner.get('/api/entries?month=2026-11').json()),1)
        renewed = self.preview(second_file).json()
        self.assertEqual(renewed['rows'][0]['status'],'overlap')
        self.assertEqual(self.commit(renewed,[2]).json()['added'],1)

    def test_preview_of_duplicate_cannot_restore_a_batch_undone_since_preview(self):
        data = FIXTURE.read_bytes()
        first = self.preview(data).json()
        batch = self.commit(first, [2]).json()['batch_id']
        duplicate = self.preview(data).json()
        self.assertEqual(duplicate['rows'][0]['status'], 'duplicate')
        self.assertEqual(self.owner.post('/api/exchange/undo/' + batch, json={}).json()['removed'], 1)
        self.assertEqual(self.commit(duplicate, [2]).status_code, 409)
        self.assertEqual(self.owner.get('/api/entries?month=2026-11').json(), [])

    def test_equal_rows_in_the_same_file_are_distinct_transactions(self):
        row = ['2026-11-03', '지출', '생활비통장', '', '식비', 1200, '장보기']
        preview = self.preview(workbook(HEADERS, row, row)).json()
        self.assertEqual([row['status'] for row in preview['rows']], ['ready', 'ready'])
        self.assertEqual(self.commit(preview).json()['added'], 2)
        self.assertEqual(self.owner.get('/api/summary?month=2026-11').json()['net_expense_krw'], 2400)

    def test_bad_file_and_oversized_requested_dimensions(self):
        self.assertEqual(self.preview(b'invalid xlsx').status_code,422)
        oversized=workbook(['날짜']+['열']*100)
        self.assertIn(self.preview(oversized).status_code,(413,422))
