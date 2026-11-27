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
from ledger.storage import open_db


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

    def test_batch_history_is_private_to_importing_member(self):
        member = self.client('member', self.owner.post('/api/invites', json={}).json()['code'])
        outsider = self.client('outsider')
        url = '/api/exchange/batches'
        with TestClient(self.app, base_url='https://ledger.test') as anonymous:
            self.assertEqual(anonymous.get(url).status_code, 401)

        batches = []
        for index, client in enumerate((self.owner, member, outsider)):
            selected = packet(trade(amount_krw=1200 + index))
            preview = self.preview(selected, client).raise_for_status().json()
            batch = self.commit(preview, client=client).raise_for_status().json()
            batches.append(batch['batch_id'])

        for client, batch_id in zip((self.owner, member, outsider), batches):
            page = client.get(url).raise_for_status().json()
            self.assertEqual([batch['batch_id'] for batch in page['batches']], [batch_id])
            self.assertIsNone(page['next'])
        for cursor in batches[1:]:
            self.assertEqual(self.owner.get(url, params={'after': cursor}).raise_for_status().json(),
                             {'batches': [], 'next': None})

    def test_batch_history_recovers_receipts_after_undo(self):
        url = '/api/exchange/batches'
        data = packet(trade(day='2026-11-15'), trade(day='2026-11-03'), trade(day='2026-11-09'))
        first = self.commit(self.preview(data).raise_for_status().json(), [2]).raise_for_status().json()
        second = self.commit(self.preview(data).raise_for_status().json()).raise_for_status().json()
        self.assertEqual(self.commit(self.preview(data).json()).raise_for_status().json()['added'], 0)
        imported = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        recorded_at = min(entry['recorded_at'] for entry in imported if entry['transaction_date'] != '2026-11-15')
        db = open_db(self.app.state.db_path)
        try:
            with db:
                db.execute('DELETE FROM exchange_batch_receipts WHERE batch_id=?', (first['batch_id'],))
                db.execute("UPDATE entries SET recorded_at=NULL WHERE transaction_date='2026-11-15'")
        finally:
            db.close()

        with TestClient(self.app, base_url='https://ledger.test') as fresh:
            login = fresh.post('/api/auth/login', json={
                'email': 'owner@example.test', 'password': 'a safe test password',
            })
            self.assertTrue(login.is_success, login.text)
            first_receipt = dict(first, undone=False, first_date='2026-11-15', last_date='2026-11-15',
                                 recorded_at=None)
            second_receipt = dict(second, undone=False, first_date='2026-11-03', last_date='2026-11-09',
                                  recorded_at=recorded_at)
            self.assertEqual(fresh.get(url).raise_for_status().json(), {
                'batches': [second_receipt, first_receipt], 'next': None,
            })
            undo_url = '/api/exchange/undo/' + second['batch_id']
            self.assertEqual(fresh.post(undo_url, json={}).raise_for_status().json(), {'removed': 2})
            self.assertEqual(fresh.post(undo_url, json={}).raise_for_status().json(), {'removed': 0})
            undone = dict(second_receipt, undone=True)
            self.assertEqual(fresh.get(url).raise_for_status().json(), {
                'batches': [undone, first_receipt], 'next': None,
            })
            first_undo_url = '/api/exchange/undo/' + first['batch_id']
            self.assertEqual(fresh.post(first_undo_url, json={}).raise_for_status().json(), {'removed': 1})
            self.assertEqual(fresh.get(url).raise_for_status().json(), {
                'batches': [undone, dict(first_receipt, undone=True)], 'next': None,
            })

    def test_batch_history_keeps_original_dates_after_a_transaction_changes(self):
        data = packet(trade(day='2026-11-03'), trade(day='2026-11-09'))
        preview = self.preview(data).raise_for_status().json()
        batch = self.commit(preview).raise_for_status().json()
        entries = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        changed = next(entry for entry in entries if entry['transaction_date'] == '2026-11-03')
        self.owner.patch('/api/entries/' + changed['id'], headers={"If-Match": f'"{changed["revision"]}"'}, json={
            'transaction_date': '2026-11-30',
        }).raise_for_status()

        url = '/api/exchange/batches'
        receipt = self.owner.get(url).raise_for_status().json()['batches'][0]
        self.assertEqual((receipt['first_date'], receipt['last_date']), ('2026-11-03', '2026-11-09'))
        db = open_db(self.app.state.db_path)
        try:
            with db:
                db.execute('DELETE FROM exchange_batch_receipts WHERE batch_id=?', (batch['batch_id'],))
        finally:
            db.close()
        legacy = self.owner.get(url).raise_for_status().json()['batches'][0]
        self.assertEqual(legacy, dict(receipt, first_date=None, last_date=None))

    def test_batch_history_pages_keep_commit_order_when_a_new_batch_arrives(self):
        url = '/api/exchange/batches'

        def imported_batch(amount):
            preview = self.preview(packet(trade(amount_krw=amount))).raise_for_status().json()
            return self.commit(preview).raise_for_status().json()['batch_id']

        batch_ids = [imported_batch(1200 + number) for number in range(22)]
        first = self.owner.get(url).raise_for_status().json()
        self.assertEqual([batch['batch_id'] for batch in first['batches']], batch_ids[:1:-1])
        self.assertEqual(first['next'], batch_ids[2])
        imported_batch(3000)
        second = self.owner.get(url, params={'after': first['next']}).raise_for_status().json()
        self.assertEqual([batch['batch_id'] for batch in second['batches']], [batch_ids[1], batch_ids[0]])
        self.assertIsNone(second['next'])

    def test_linked_refund_conflict_preserves_entire_import_batch(self):
        url = '/api/exchange/batches'
        data = packet(trade(day='2026-11-01'), trade(day='2026-11-03'))
        batch = self.commit(self.preview(data).raise_for_status().json()).raise_for_status().json()
        entries = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        purchase = next(entry for entry in entries if entry['transaction_date'] == '2026-11-03')
        refund = self.owner.post('/api/entries', json={
            'client_id': 'imported-purchase-refund', 'original_entry_id': purchase['id'],
            'transaction_date': '2026-11-05', 'kind': 'refund', 'amount_krw': 300,
        })
        self.assertEqual(refund.status_code, 201, refund.text)
        undo = self.owner.post('/api/exchange/undo/' + batch['batch_id'], json={})
        self.assertEqual(undo.status_code, 409, undo.text)
        self.assertIn('연결', undo.json()['detail'])
        after = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        self.assertEqual({entry['id'] for entry in after}, {entry['id'] for entry in [*entries, refund.json()]})
        self.assertEqual([row['status'] for row in self.preview(data).raise_for_status().json()['rows']],
                         ['duplicate', 'duplicate'])
        receipt = self.owner.get(url).raise_for_status().json()['batches'][0]
        self.assertEqual(receipt['batch_id'], batch['batch_id'])
        self.assertFalse(receipt['undone'])

    def test_edited_batch_cannot_be_partially_undone(self):
        p = self.preview(fixture_packet()).json()
        batch = self.commit(p, [2,3]).json()['batch_id']
        entry = self.owner.get('/api/entries?month=2026-11').json()[0]
        edit = self.owner.patch('/api/entries/' + entry['id'], headers={"If-Match": f'"{entry["revision"]}"'},
                                json={'memo': '수정'})
        self.assertTrue(edit.is_success)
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

    def test_fresh_retry_of_edited_partial_import_warns_across_source_fingerprints(self):
        old_rows = (
            trade(category='식비', amount_krw=1200),
            trade(day='2026-11-04', amount_krw=2300),
            trade(day='2026-11-05', category='교통 > 버스', amount_krw=3400),
            trade(day='2026-11-06', amount_krw=4100),
        )
        old_subset = packet(*old_rows, selected=[2, 4])
        first = self.preview(old_subset).raise_for_status().json()
        self.commit(first).raise_for_status()
        entries = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        for entry, day, amount in zip(entries, ['2026-11-22', '2026-11-24'], [4500, 5600]):
            self.owner.patch('/api/entries/' + entry['id'], headers={'If-Match': f'"{entry["revision"]}"'},
                             json={'transaction_date': day, 'amount_krw': amount,
                                   'account': '현금', 'category': '정정'}).raise_for_status()

        # The old mapper kept only the parent for one row. Today's selections have a new source.
        retry = packet(dict(old_rows[0], category='식비 > 장보기'), *old_rows[1:], selected=[2, 3, 4])
        self.assertNotEqual(old_subset['source'], retry['source'])
        member = self.client('member', self.owner.post('/api/invites', json={}).json()['code'])
        outsider = self.client('outsider')
        for client, statuses in ((member, ['overlap', 'ready', 'overlap']),
                                 (outsider, ['ready', 'ready', 'ready'])):
            preview = self.preview(retry, client=client).raise_for_status().json()
            self.assertEqual([row['status'] for row in preview['rows']], statuses)

        with TestClient(self.app, base_url='https://ledger.test') as fresh:
            fresh.post('/api/auth/login', json={'email': 'owner@example.test',
                                                'password': 'a safe test password'}).raise_for_status()
            preview = self.preview(retry, client=fresh).raise_for_status().json()
            self.assertEqual([row['status'] for row in preview['rows']], ['overlap', 'ready', 'overlap'])
            self.assertEqual(self.commit(preview, [3], client=fresh).raise_for_status().json()['added'], 1)
            originals = self.preview(old_subset, client=fresh).raise_for_status().json()['rows']
            self.assertEqual([row['status'] for row in originals], ['duplicate', 'duplicate'])
            separate = dict(packet(*old_rows, selected=[4]), source='a' * 64, separate=True)
            reviewed = self.preview(separate, client=fresh).raise_for_status().json()
            self.assertEqual(reviewed['rows'][0]['status'], 'overlap')
            self.assertEqual(self.commit(reviewed, client=fresh).raise_for_status().json()['added'], 1)
        entries = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        self.assertEqual(sorted(entry['amount_krw'] for entry in entries), [2300, 3400, 4500, 5600])

    def test_changed_import_received_after_preview_requires_fresh_review(self):
        first_row = trade(category='식비')
        retry = packet(dict(first_row, category='식비 > 장보기'))
        stale = self.preview(retry).raise_for_status().json()
        self.assertEqual(stale['rows'][0]['status'], 'ready')
        batch = self.preview(packet(first_row)).raise_for_status().json()
        self.commit(batch).raise_for_status()
        entry, = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        self.owner.patch('/api/entries/' + entry['id'], headers={'If-Match': f'"{entry["revision"]}"'},
                         json={'amount_krw': 1500}).raise_for_status()
        self.assertEqual(self.commit(stale).status_code, 409)
        self.assertEqual(self.preview(retry).raise_for_status().json()['rows'][0]['status'], 'overlap')

    def test_legacy_category_spacing_is_reviewed_without_changing_saved_category(self):
        rows = (trade(), trade(day='2026-11-05', category='식비\t>\n장보기', amount_krw=2300))
        retry = packet(rows[0], dict(rows[1], category='식비 > 장보기'))
        retry['prior_categories'] = {'3': rows[1]['category']}
        staged = self.preview(retry).raise_for_status().json()
        self.assertEqual([row['status'] for row in staged['rows']], ['ready', 'ready'])
        original = self.preview(packet(*rows, selected=[3])).raise_for_status().json()
        self.commit(original).raise_for_status()
        entry, = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        self.owner.patch('/api/entries/' + entry['id'], headers={'If-Match': f'"{entry["revision"]}"'},
                         json={'transaction_date': '2026-11-24', 'amount_krw': 4500, 'account': '현금',
                               'category': '정정'}).raise_for_status()
        self.assertEqual(self.commit(staged, [3]).status_code, 409)

        with TestClient(self.app, base_url='https://ledger.test') as fresh:
            fresh.post('/api/auth/login', json={'email': 'owner@example.test',
                                                'password': 'a safe test password'}).raise_for_status()
            canonical_only = {key: value for key, value in retry.items() if key != 'prior_categories'}
            no_hint = self.preview(canonical_only, client=fresh).raise_for_status().json()
            self.assertEqual([row['status'] for row in no_hint['rows']], ['ready', 'ready'])
            preview = self.preview(retry, client=fresh).raise_for_status().json()
            self.assertEqual([row['status'] for row in preview['rows']], ['ready', 'overlap'])
            self.assertEqual(self.commit(preview, [3], client=fresh).raise_for_status().json()['added'], 1)
        entries = self.owner.get('/api/entries?month=2026-11').raise_for_status().json()
        self.assertEqual(sorted(entry['category'] for entry in entries), ['식비 > 장보기', '정정'])
        self.assertTrue(all('prior_category' not in entry for entry in entries))
        export = self.owner.get('/api/exchange/export.csv').raise_for_status().content.decode('utf-8-sig')
        self.assertNotIn(rows[1]['category'], export)
        self.assertNotIn('prior_category', export)

    def test_prior_categories_accept_only_selected_rows_with_the_same_category_path(self):
        data = packet(trade(category='식비 > 장보기'))
        for invalid in ({'3': '식비>장보기'}, {'02': '식비>장보기'}, {'2': '다른>장보기'},
                        {'2': '식비 > 장보기 > 추가'}, {'2': ' 식비>장보기'}, {'2': '식비>장보기\u0000'},
                        {'2': '식비' + ' ' * 100 + '>장보기'}, {'2': '식비 > 장보기'}, {'2': 45}):
            with self.subTest(invalid=invalid):
                self.assertEqual(self.preview(dict(data, prior_categories=invalid)).status_code, 422)
        for prior in ('식비>장보기', '식비\u00a0>\u2003장보기', '식비\ufeff>장보기'):
            with self.subTest(prior=prior):
                preview = self.preview(dict(data, prior_categories={'2': prior})).raise_for_status().json()
                self.assertEqual(preview['rows'][0]['status'], 'ready')

    def test_retry_distinguishes_manual_deletion_from_batch_undo(self):
        rows = (trade(), trade(day='2026-11-05', amount_krw=2300))
        first = packet(*rows, selected=[2])
        second = packet(*rows, selected=[3])
        manual = self.commit(self.preview(first).raise_for_status().json()).raise_for_status().json()
        undone = self.commit(self.preview(second).raise_for_status().json()).raise_for_status().json()
        entry = next(entry for entry in self.owner.get('/api/entries?month=2026-11').json()
                     if entry['transaction_date'] == '2026-11-03')
        self.owner.delete('/api/entries/' + entry['id'], headers={'If-Match': f'"{entry["revision"]}"'}).raise_for_status()
        self.assertEqual(self.owner.post('/api/exchange/undo/' + manual['batch_id'], json={}).status_code, 409)
        self.assertEqual(self.preview(first).raise_for_status().json()['rows'][0]['status'], 'duplicate')

        retry = packet(*rows)
        before_undo = self.preview(retry).raise_for_status().json()
        self.assertEqual([row['status'] for row in before_undo['rows']], ['overlap', 'overlap'])
        undo = self.owner.post('/api/exchange/undo/' + undone['batch_id'], json={})
        self.assertEqual(undo.raise_for_status().json(), {'removed': 1})
        self.assertEqual(self.commit(before_undo, [3]).status_code, 409)
        after_undo = self.preview(retry).raise_for_status().json()
        self.assertEqual([row['status'] for row in after_undo['rows']], ['overlap', 'ready'])
        receipt = self.owner.get('/api/exchange/batches').raise_for_status().json()['batches'][0]
        self.assertEqual(receipt['batch_id'], undone['batch_id'])
        self.assertTrue(receipt['undone'])
        self.assertEqual((receipt['first_date'], receipt['last_date']), ('2026-11-05', '2026-11-05'))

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
