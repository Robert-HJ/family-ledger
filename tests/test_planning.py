import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from unittest.mock import patch

from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from ledger import planning
from ledger.auth import current_user, write_user
from ledger.storage import SCHEMA, connection, insert_entry, open_db


class PlanningTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name, 'test.db')
        with self.db() as db:
            db.executescript(SCHEMA)
            planning.initialize(db)
            db.executemany('INSERT INTO households VALUES(?,?)', [('A', '가구 A'), ('B', '가구 B')])
            db.executemany('INSERT INTO users VALUES(?,?,?,?,?,?)', [
                (uid, hid, uid, uid, role, 'test') for uid, hid, role in
                [('a', 'A', 'owner'), ('m', 'A', 'member'), ('b', 'B', 'owner')]
            ])
        app = FastAPI()
        app.include_router(planning.router)

        def test_connection():
            db = open_db(self.path)
            try:
                yield db
            finally:
                db.close()

        def test_user(request: Request):
            with self.db() as db:
                return db.execute('SELECT * FROM users WHERE id=?',
                                  (request.headers.get('x-test-user', 'a'),)).fetchone()

        def test_writer(request: Request, db=Depends(connection)):
            db.execute("BEGIN IMMEDIATE")
            return test_user(request)

        app.dependency_overrides.update({current_user: test_user, write_user: test_writer,
                                        connection: test_connection})
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.clock = patch('ledger.planning.today', return_value=date(2024, 2, 29)).start()
        self.addCleanup(patch.stopall)

    def db(self):
        db = open_db(self.path)
        self.addCleanup(db.close)
        return db

    def post(self, path, data, **kwargs):
        res = self.client.post('/api/' + path, json=data, **kwargs)
        self.assertTrue(res.is_success, res.text)
        return res.json()

    def template(self, **extra):
        return {'name': '월 임대료', 'kind': 'expense', 'amount_krw': 10001,
                'category': '주거 및 공과금', 'account': '은행', **extra}

    def test_installments_clamp_month_end_retain_anchor_and_exact_total(self):
        rule = self.post('schedules', self.template(mode='installment', count=3, start_date='2024-01-31'))
        url = 'schedules/' + rule['id'] + '/post-through'
        self.assertEqual(rule['due_count'], 2)
        self.assertEqual(self.post(url, {'through_count': 2})['posted_count'], 2)
        self.assertEqual(self.post(url, {'through_count': 2})['posted_count'], 0)
        after = self.client.get('/api/schedules').json()[0]
        self.assertEqual(after['next_date'], '2024-03-31')
        self.clock.return_value = date(2024, 3, 31)
        self.assertEqual(self.post(url, {'through_count': 3})['posted_count'], 1)
        self.assertEqual(self.client.get('/api/schedules').json()[0]['next_date'], None)
        with self.db() as db:
            rows = db.execute('SELECT transaction_date,amount_krw,recorded_at FROM entries ORDER BY transaction_date').fetchall()
        self.assertEqual([r[0] for r in rows], ['2024-01-31', '2024-02-29', '2024-03-31'])
        self.assertEqual(sum(r[1] for r in rows), 10001)
        self.assertTrue(all(row['recorded_at'].endswith('Z') for row in rows))

    def test_schedule_history_reflects_live_entries_after_edit_and_deletion(self):
        rule = self.post('schedules', self.template(mode='installment', count=2, start_date='2024-01-31'))
        self.assertEqual(rule.get('posted_history'), {'count': 0, 'latest': None})
        key = rule['id']
        url = 'schedules/' + key + '/post-through'
        self.post(url, {'through_count': 2})
        with self.db() as db:
            db.execute('UPDATE entries SET transaction_date=?,amount_krw=? WHERE client_id=?',
                       ('2024-03-05', 5500, f'plan:{key}:1'))
        member = {'x-test-user': 'm'}
        updated = self.client.get('/api/schedules', headers=member).json()[0]
        self.assertEqual(updated.get('posted_history'), {'count': 2, 'latest': {
            'scheduled_date': '2024-02-29', 'transaction_date': '2024-03-05', 'amount_krw': 5500,
        }})
        self.assertIsNone(updated['next_date'])

        with self.db() as db:
            db.execute('UPDATE entries SET deleted=1 WHERE client_id=?', (f'plan:{key}:1',))
        after = self.client.get('/api/schedules', headers=member).json()[0]
        self.assertEqual(after.get('posted_history'), {'count': 1, 'latest': {
            'scheduled_date': '2024-01-31', 'transaction_date': '2024-01-31', 'amount_krw': 5001,
        }})
        self.assertEqual(after['posted_count'], 2)
        self.assertFalse(after['active'])
        self.assertEqual(self.post(url, {'through_count': 2})['posted_count'], 0)

    def test_shared_schedule_post_race_keeps_author_only_and_one_transaction(self):
        rule = self.post('schedules', self.template(mode='monthly', start_date='2024-02-29'))
        url = '/api/schedules/' + rule['id'] + '/post-through'

        def attempt(uid):
            return self.client.post(url, json={'through_count': 1}, headers={'x-test-user': uid})

        with ThreadPoolExecutor(max_workers=3) as pool:
            owner, member, owner_retry = list(pool.map(attempt, ['a', 'm', 'a']))
        self.assertEqual((owner.status_code, member.status_code, owner_retry.status_code), (200, 403, 200))
        self.assertEqual(sorted([owner.json()['posted_count'], owner_retry.json()['posted_count']]), [0, 1])
        with self.db() as db:
            rows = db.execute('SELECT author_id,transaction_date,amount_krw FROM entries WHERE deleted=0').fetchall()
        self.assertEqual([tuple(row) for row in rows], [('a', '2024-02-29', 10001)])
        visible = self.client.get('/api/schedules', headers={'x-test-user': 'm'}).json()[0]
        self.assertEqual(visible['next_date'], '2024-03-29')
        self.assertEqual(visible.get('posted_history'), {'count': 1, 'latest': {
            'scheduled_date': '2024-02-29', 'transaction_date': '2024-02-29', 'amount_krw': 10001,
        }})

    def test_bounded_installment_confirmation_excludes_newly_due_occurrences(self):
        rule = self.post('schedules', self.template(mode='installment', count=3, start_date='2024-01-31'))
        url = 'schedules/' + rule['id'] + '/post-through'
        approved = {'through_count': 2, 'count': 2, 'first_date': '2024-01-31',
                    'last_date': '2024-02-29', 'amount_krw': '6668'}
        self.assertEqual(rule.get('posting'), approved)
        self.assertEqual(self.client.get('/api/schedules').json()[0]['posting'], approved)
        self.assertEqual(self.client.post('/api/' + url, json={'through_count': 3}).status_code, 409)

        self.clock.return_value = date(2024, 3, 31)
        self.assertEqual(self.post(url, {'through_count': 2}),
                         {'posted_count': 2, 'amount_krw': 6668, 'amount_krw_exact': '6668', 'remaining_due': 1})
        self.assertEqual(self.post(url, {'through_count': 2}),
                         {'posted_count': 0, 'amount_krw': 0, 'amount_krw_exact': '0', 'remaining_due': 1})
        self.assertEqual(self.client.get('/api/schedules').json()[0]['posting'],
                         {'through_count': 3, 'count': 1, 'first_date': '2024-03-31',
                          'last_date': '2024-03-31', 'amount_krw': '3333'})
        self.assertEqual(self.post(url, {'through_count': 3})['amount_krw_exact'], '3333')
        self.assertIsNone(self.client.get('/api/schedules').json()[0]['posting'])
        with self.db() as db:
            rows = db.execute('SELECT transaction_date,amount_krw FROM entries ORDER BY transaction_date').fetchall()
        self.assertEqual([tuple(row) for row in rows],
                         [('2024-01-31', 3334), ('2024-02-29', 3334), ('2024-03-31', 3333)])

    def test_bounded_backlog_preview_and_parallel_replay_preserve_exact_amount(self):
        rule = self.post('schedules', self.template(mode='monthly', start_date='2014-01-31',
                                                    amount_krw=8_999_999_999_999_999))
        url = 'schedules/' + rule['id'] + '/post-through'
        self.assertEqual(rule['due_count'], 122)
        self.assertEqual(rule.get('posting'), {'through_count': 120, 'count': 120, 'first_date': '2014-01-31',
                                              'last_date': '2023-12-31', 'amount_krw': '1079999999999999880'})
        self.assertEqual(self.client.post('/api/' + url, json={'through_count': 121}).status_code, 409)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.post(url, {'through_count': 120}), range(2)))
        self.assertEqual(sorted(results, key=lambda result: result['posted_count']), [
            {'posted_count': 0, 'amount_krw': 0, 'amount_krw_exact': '0', 'remaining_due': 2},
            {'posted_count': 120, 'amount_krw': 1_079_999_999_999_999_880,
             'amount_krw_exact': '1079999999999999880', 'remaining_due': 2},
        ])
        self.assertEqual(self.client.get('/api/schedules').json()[0]['posting'],
                         {'through_count': 122, 'count': 2, 'first_date': '2024-01-31',
                          'last_date': '2024-02-29', 'amount_krw': '17999999999999998'})
        self.assertEqual(self.post(url, {'through_count': 122})['amount_krw_exact'], '17999999999999998')
        with self.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM entries').fetchone()[0], 122)

    def test_bounded_post_requires_author_and_positive_integer(self):
        rule = self.post('schedules', self.template(mode='monthly', start_date='2024-02-29'))
        url = '/api/schedules/' + rule['id'] + '/post-through'
        for payload in ({}, {'through_count': 0}, {'through_count': -1}, {'through_count': True},
                        {'through_count': 1.0}, {'through_count': '1'}, {'through_count': None},
                        {'through_count': 1, 'extra': True}):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post(url, json=payload).status_code, 422)
        for uid, code in [('b', 404), ('m', 403)]:
            self.assertEqual(self.client.post(url, json={'through_count': 1},
                                              headers={'x-test-user': uid}).status_code, code)
        with self.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM entries').fetchone()[0], 0)

    def test_recurring_concurrent_post_and_stop_preserve_entries(self):
        rule = self.post('schedules', self.template(mode='monthly', start_date='2024-02-01', client_id='once'))
        self.assertEqual(self.post('schedules', self.template(mode='monthly', start_date='2024-02-01',
                                                          client_id='once'))['id'], rule['id'])
        with ThreadPoolExecutor(max_workers=2) as pool:
            counts = list(pool.map(lambda _: self.post('schedules/' + rule['id'] + '/post-due', {})['posted_count'],
                                   range(2)))
        self.assertEqual(sorted(counts), [0, 1])
        self.assertTrue(self.client.delete('/api/schedules/' + rule['id']).is_success)
        self.clock.return_value = date(2024, 5, 1)
        with self.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM entries').fetchone()[0], 1)

    def test_legacy_confirmation_cannot_include_another_installment_at_month_end(self):
        self.clock.return_value = date(2024, 2, 28)
        rule = self.post('schedules', self.template(mode='monthly', start_date='2024-01-31'))
        self.assertEqual(rule['due_count'], 1)

        self.clock.return_value = date(2024, 2, 29)
        url = '/api/schedules/' + rule['id'] + '/post-due'
        self.assertEqual(self.client.post(url, json={}).status_code, 409)
        self.assertEqual(self.client.get('/api/schedules').json()[0]['posted_count'], 0)
        with self.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM entries').fetchone()[0], 0)

    def test_legacy_retry_cannot_post_a_later_installment_or_an_overdue_batch(self):
        rule = self.post('schedules', self.template(mode='monthly', start_date='2024-02-29'))
        url = 'schedules/' + rule['id'] + '/post-due'
        self.assertEqual(self.post(url, {}), {'posted_count': 1, 'amount_krw': 10001, 'remaining_due': 0})
        self.assertEqual(self.post(url, {}), {'posted_count': 0, 'amount_krw': 0, 'remaining_due': 0})

        self.clock.return_value = date(2024, 3, 29)
        self.assertEqual(self.client.post('/api/' + url, json={}).status_code, 409)
        self.clock.return_value = date(2034, 4, 29)
        self.assertGreater(self.client.get('/api/schedules').json()[0]['due_count'], 120)
        self.assertEqual(self.client.post('/api/' + url, json={}).status_code, 409)
        self.assertEqual(self.client.get('/api/schedules').json()[0]['posted_count'], 1)
        with self.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM entries').fetchone()[0], 1)

    def test_family_budget_includes_subcategories_refunds_and_preserves_renamed_history(self):
        categories = self.client.get('/api/categories').json()
        food = next(c for c in categories if c['name'] == '식비' and not c['parent_id'])
        child = self.post('categories', {'name': '시장', 'kind': 'expense', 'parent_id': food['id']})
        with self.db() as db:
            for uid, eid, kind, value in [('a','one','expense',35000), ('a','two','refund',5000),
                                          ('a','three','transfer',95000), ('b','four','expense',90000)]:
                user = db.execute('SELECT * FROM users WHERE id=?', (uid,)).fetchone()
                insert_entry(db, user, eid, dict(transaction_date='2024-02-10', kind=kind, amount_krw=value,
                    category=child['path'], account='통장', counter_account='', memo=''))
        for category in ['', '식비', child['path']]:
            response = self.client.put('/api/budgets', json=dict(month='2024-02', category=category, amount_krw=50000))
            self.assertTrue(response.is_success, response.text)
        self.assertTrue(self.client.patch('/api/categories/' + food['id'], json={'name':'먹거리'}).is_success)
        self.assertTrue(self.client.patch('/api/categories/' + child['id'], json={'archived': True}).is_success)
        budgets = self.client.get('/api/budgets?month=2024-02').json()
        self.assertEqual({b['category'] for b in budgets}, {'', '먹거리', '먹거리 > 시장'})
        self.assertTrue(all(b['spent_krw'] == 30000 and b['remaining_krw'] == 20000 for b in budgets))
        self.assertEqual(self.client.get('/api/budgets?month=2024-03').json(), [])

    def test_presets_replay_and_household_authorization(self):
        req = self.template(client_id='save-once')
        preset = self.post('presets', req)
        self.assertEqual(self.post('presets', req)['id'], preset['id'])
        self.assertEqual(self.client.post('/api/presets', json={**req,'amount_krw':99}).status_code, 409)
        self.assertEqual(self.client.get('/api/presets', headers={'x-test-user':'b'}).json(), [])
        for uid, code in [('b',404),('m',403)]:
            self.assertEqual(self.client.delete('/api/presets/' + preset['id'],
                                                headers={'x-test-user':uid}).status_code, code)
        self.assertTrue(self.client.delete('/api/presets/' + preset['id']).is_success)
        self.assertEqual(self.client.get('/api/presets').json(), [])

    def test_favorite_details_remain_household_scoped(self):
        saved = self.template(name='마트 장보기', amount_krw=35000, category='식비', account='생활비 카드',
                              client_id='saved-transaction', merchant=' 마트 ', tags=[' 생활비 ', '장보기', '생활비'])
        favorite = self.post('presets', saved)
        self.assertEqual(favorite['merchant'], '마트')
        self.assertEqual(favorite['tags'], ['생활비', '장보기'])
        self.assertEqual(self.post('presets', {**saved, 'merchant':'마트', 'tags':['생활비','장보기']})['id'], favorite['id'])
        self.assertEqual(self.client.post('/api/presets', json={**saved, 'tags':['기타']}).status_code, 409)
        self.assertEqual(self.client.get('/api/presets', headers={'x-test-user':'m'}).json(), [favorite])
        self.assertEqual(self.client.get('/api/presets', headers={'x-test-user':'b'}).json(), [])
        for invalid in ({'original_entry_id':'source-id'}, {'payer_id':'m'}, {'transaction_date':'2024-01-17'},
                        {'merchant':'x' * 101}, {'tags':['x' * 41]}, {'tags':['x'] * 11}, {'tags':[' ']}):
            self.assertEqual(self.client.post('/api/presets', json={**saved, **invalid}).status_code, 422)
        schedule = self.template(mode='monthly', start_date='2024-01-20', merchant='마트', tags=['생활비'])
        self.assertEqual(self.client.post('/api/schedules', json=schedule).status_code, 422)

    def test_preset_retry_accepts_legacy_template_without_details(self):
        previous_template = self.template(counter_account='', memo='')
        with self.db() as db:
            db.execute('INSERT INTO planning_templates(id,household_id,author_id,client_id,data,mode) VALUES(?,?,?,?,?,?)',
                       ('legacy', 'A', 'a', 'before-upgrade', json.dumps(previous_template, ensure_ascii=False, sort_keys=True), 'preset'))
        for details in ({}, {'merchant':'', 'tags':[]}):
            retry = self.post('presets', {**previous_template, **details, 'client_id':'before-upgrade'})
            self.assertEqual((retry['id'], retry['merchant'], retry['tags']), ('legacy', '', []))

    def test_invalid_schedule_and_cross_household_writes(self):
        inputs = [
            self.template(mode='installment', start_date='2024-02-01'),
            self.template(mode='installment', start_date='2024-02-01', count=4, amount_krw=3),
            self.template(mode='installment', start_date='2024-02-01', count=3, kind='income'),
            self.template(mode='monthly', start_date='2024-02-30'),
        ]
        for req in inputs:
            self.assertEqual(self.client.post('/api/schedules', json=req).status_code, 422)
        rule = self.post('schedules', self.template(mode='monthly', start_date='2024-03-31'))
        self.assertEqual(self.post('schedules/' + rule['id'] + '/post-due', {})['posted_count'], 0)
        for uid, code in [('b', 404), ('m', 403)]:
            self.assertEqual(self.client.post('/api/schedules/' + rule['id'] + '/post-due', json={},
                                              headers={'x-test-user':uid}).status_code, code)
        self.assertEqual(self.client.get('/api/budgets?month=2024-00').status_code, 422)
