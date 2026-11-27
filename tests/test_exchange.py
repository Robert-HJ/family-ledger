import csv
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from ledger.server import create_app


FIXTURE = Path(__file__).resolve().parents[1] / 'fixtures/household-example.xlsx'
KINDS = {'수입': 'income', '지출': 'expense', '환불': 'refund', '이체': 'transfer', '카드대금납부': 'card_payment'}


def trade(day='2026-11-03', kind='expense', account='생활비통장', counter_account='',
          category='식비', amount_krw=1200, memo='장보기'):
    return dict(transaction_date=day, kind=kind, account=account, counter_account=counter_account,
                category=category, amount_krw=amount_krw, memo=memo)


def packet(*entries, selected=None):
    rows = {number: entry for number, entry in enumerate(entries, 2)}
    selection = list(rows) if selected is None else selected
    canonical = json.dumps({str(number): rows[number] for number in selection},
                           sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    source = sha256(canonical.encode()).hexdigest()
    return dict(source=source, rows=[dict(row=number, **rows[number]) for number in selection])


def fixture_packet():
    book = load_workbook(FIXTURE, read_only=True)
    try:
        return packet(*(
            trade(day.date().isoformat(), KINDS[kind], account, counter or '',
                  category or '이체', amount, memo or '')
            for day, kind, account, counter, category, amount, memo
            in book.worksheets[0].iter_rows(min_row=2, values_only=True)
        ))
    finally:
        book.close()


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

    def preview(self, data, client=None):
        return (client or self.owner).post('/api/exchange/preview', json=data)

    def commit(self, preview, rows=None, client=None):
        ids = rows if rows is not None else [r['row'] for r in preview['rows']]
        return (client or self.owner).post('/api/exchange/commit', json={
            'preview_id': preview['preview_id'], 'rows': ids})

    def test_preview_accepts_only_selected_json_rows_and_no_original_workbook(self):
        original = self.owner.post('/api/exchange/preview', content=FIXTURE.read_bytes(),
                                   headers={'content-type': 'application/octet-stream'})
        self.assertEqual(original.status_code, 415)
        data = packet(trade(), trade(day='2026-11-05', amount_krw=18500), selected=[3])
        preview = self.preview(data)
        self.assertEqual(preview.status_code, 200, preview.text)
        self.assertEqual(preview.json()['totals']['2026-11']['net_expense_krw'], 18500)
        self.assertEqual(self.commit(preview.json()).json()['added'], 1)
        rows = self.owner.get('/api/entries?month=2026-11').json()
        self.assertEqual([(record['amount_krw'], record['account']) for record in rows],
                         [(18500, '생활비통장')])

    def test_fixture_preview_is_read_only_and_commit_replay_safe(self):
        data = fixture_packet()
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
        recorded = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        self.assertTrue(all(row['recorded_at'].endswith('Z') for row in recorded))
        self.assertEqual(self.commit(p).json(), first.json())
        self.assertEqual(self.owner.get('/api/entries?month=2026-11').json(), recorded)
        self.assertEqual(self.commit(p, [2]).status_code, 409)
        again = self.preview(data).json()
        self.assertTrue(all(r['status']=='duplicate' for r in again['rows']))
        self.assertEqual(self.commit(again).json()['added'], 0)
        self.assertEqual(len(self.owner.get('/api/entries?month=2026-11').json()), 7)

    def test_ownership_selection_safe_undo_and_reimport(self):
        member = self.client('member', self.owner.post('/api/invites', json={}).json()['code'])
        outsider = self.client('other')
        data = fixture_packet()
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
        p = self.preview(fixture_packet()).json()
        batch = self.commit(p, [2,3]).json()['batch_id']
        entry = self.owner.get('/api/entries?month=2026-11').json()[0]
        self.assertTrue(self.owner.patch('/api/entries/'+entry['id'], json={'memo':'수정'}).is_success)
        self.assertEqual(self.owner.post('/api/exchange/undo/'+batch,json={}).status_code, 409)
        self.assertEqual(len(self.owner.get('/api/entries?month=2026-11').json()),2)

    def test_invalid_rows_and_out_of_selection_commit_are_rejected(self):
        selected = packet(trade(), trade(amount_krw=3000), selected=[2])
        bad = dict(selected, rows=selected['rows'] + [dict(row=3, **trade(amount_krw=True))])
        self.assertEqual(self.preview(bad).status_code, 422)
        p = self.preview(selected).json()
        self.assertEqual(self.commit(p, [2, 3]).status_code, 422)
        self.assertEqual(self.owner.get('/api/entries?month=2026-11').json(), [])
        self.assertEqual(self.commit(p, [2]).json()['added'], 1)

    def test_partial_import_reuses_source_and_row_position_when_more_rows_are_selected(self):
        entries = (trade(), trade())
        data = packet(*entries, selected=[3])
        first = self.preview(data).json()
        self.assertEqual(self.commit(first).json()['added'], 1)
        self.assertEqual(self.owner.get('/api/exchange/sources').json(), {
            'sources': [data['source']], 'next': None,
        })
        other = self.client('other-household')
        self.assertEqual(other.get('/api/exchange/sources').json()['sources'], [])
        expanded = dict(packet(*entries), source=data['source'])
        self.assertEqual(self.preview(expanded, client=other).status_code, 422)
        second = self.preview(expanded).json()
        self.assertEqual([row['status'] for row in second['rows']], ['overlap', 'duplicate'])
        self.assertEqual(self.commit(second).json()['added'], 1)
        self.assertEqual(self.owner.get('/api/summary?month=2026-11').json()['net_expense_krw'], 2400)

    def test_explicit_separate_import_can_record_an_identical_purchase_and_replay(self):
        data = packet(trade())
        self.assertEqual(self.preview(dict(data, source='a' * 64)).status_code, 422)
        self.assertEqual(self.commit(self.preview(data).json()).json()['added'], 1)
        self.assertEqual(self.preview(data).json()['rows'][0]['status'], 'duplicate')
        separate = dict(data, source='a' * 64, separate=True)
        preview = self.preview(separate).json()
        self.assertEqual(preview['rows'][0]['status'], 'overlap')
        self.assertEqual(self.commit(preview).json()['added'], 1)
        replay = self.preview(separate).json()
        self.assertEqual(replay['rows'][0]['status'], 'duplicate')
        self.assertEqual(self.commit(replay).json()['added'], 0)

    def test_cross_file_overlap_is_a_warning_and_export_is_formula_safe(self):
        row = trade(memo='+주문')
        p=self.preview(packet(row)).json()
        self.commit(p)
        p2=self.preview(packet(row, trade(day='2026-11-08', account='현금', category='교통', amount_krw=3200, memo='버스'))).json()
        self.assertEqual([r['status'] for r in p2['rows']],['overlap','ready'])
        self.assertEqual(self.commit(p2,[3]).json()['added'],1)
        export=self.owner.get('/api/exchange/export.csv')
        records=list(csv.DictReader(StringIO(export.content.decode('utf-8-sig'))))
        self.assertIn("'+주문", [r['메모'] for r in records])
        book=load_workbook(BytesIO(self.owner.get('/api/exchange/export.xlsx').content))
        self.addCleanup(book.close)
        self.assertTrue(all(cell.data_type!='f' for row_values in book.active for cell in row_values))

    def test_stale_overlapping_file_requires_a_new_preview(self):
        row = trade()
        first = self.preview(packet(row)).json()
        second_file = packet(row, trade(day='2026-11-08', account='현금', category='교통', amount_krw=3200, memo='버스'))
        second = self.preview(second_file).json()
        self.assertTrue(self.commit(first).is_success)
        self.assertEqual(self.commit(second).status_code,409)
        self.assertEqual(len(self.owner.get('/api/entries?month=2026-11').json()),1)
        renewed = self.preview(second_file).json()
        self.assertEqual(renewed['rows'][0]['status'],'overlap')
        self.assertEqual(self.commit(renewed,[2]).json()['added'],1)

    def test_preview_of_duplicate_cannot_restore_a_batch_undone_since_preview(self):
        data = fixture_packet()
        first = self.preview(data).json()
        batch = self.commit(first, [2]).json()['batch_id']
        duplicate = self.preview(data).json()
        self.assertEqual(duplicate['rows'][0]['status'], 'duplicate')
        self.assertEqual(self.owner.post('/api/exchange/undo/' + batch, json={}).json()['removed'], 1)
        self.assertEqual(self.commit(duplicate, [2]).status_code, 409)
        self.assertEqual(self.owner.get('/api/entries?month=2026-11').json(), [])

    def test_equal_rows_in_the_same_file_are_distinct_transactions(self):
        row = trade()
        preview = self.preview(packet(row, row)).json()
        self.assertEqual([row['status'] for row in preview['rows']], ['ready', 'ready'])
        self.assertEqual(self.commit(preview).json()['added'], 2)
        self.assertEqual(self.owner.get('/api/summary?month=2026-11').json()['net_expense_krw'], 2400)

    def test_only_bounded_rows_and_minimal_context_are_accepted(self):
        data = packet(trade())
        self.assertEqual(self.preview(dict(data, file_name='private.xlsx')).status_code, 422)
        self.assertEqual(self.preview(dict(data, rows=[dict(data['rows'][0], row=3002)])).status_code, 422)
        self.assertEqual(self.preview(dict(data, rows=data['rows'] * 2)).status_code, 422)
        self.assertEqual(self.preview(dict(data, source='not-a-hash')).status_code, 422)
