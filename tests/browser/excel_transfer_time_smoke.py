"""Check that only exact official workbook timestamps resolve ambiguous transfer legs."""

from datetime import datetime
import os
import shutil

from openpyxl import Workbook
from openpyxl.utils.datetime import to_excel
from playwright.sync_api import expect, sync_playwright

from excel_formats_smoke import fingerprint
from web_smoke import XLSX_MIME, main, register, submit_exchange, workbook_bytes


HEADERS = ['기간', '자산', '분류', '소분류', '내용', 'KRW', '수입/지출', '추가입력', '금액', '화폐', '자산']


def transfer_workbook():
    book = Workbook()
    sheet = book.active
    sheet.append(HEADERS)

    def transfer(day, times, amount, principals=None):
        directions = ('이체출금', '이체입금', '이체출금', '이체입금')
        for index, (direction, stamp) in enumerate(zip(directions, times)):
            asset, other = ('통장 A', '통장 B') if direction == '이체출금' else ('통장 B', '통장 A')
            when = stamp if isinstance(stamp, str) else datetime(2025, 6, day, *stamp)
            principal = amount if principals is None else principals[index]
            sheet.append([when, asset, other, None, None, amount, direction, None, principal, 'KRW', 0])

    # A unique pair always keeps the historical behavior, even if the times differ.
    transfer(1, [(8, 0), (8, 1)], 100)
    # Credits are deliberately not in matching row order.
    transfer(2, [(11, 0, 15), (11, 0, 30), (11, 0, 30), (11, 0, 15)], 200)
    # A date-only cell and a midnight serial carry no time evidence.
    transfer(3, [(11, 0), (11, 0), (0, 0), '2025-06-03'], 300)
    # Displayed/rounded time may agree, but the stored serials differ.
    transfer(4, [(11, 0, 0, 100), (11, 0, 0, 200), (11, 0, 0, 300), (11, 0, 0, 400)], 400)
    # Shared exact time is ambiguous even though all four legs have a timestamp.
    transfer(5, [(11, 0)] * 4, 500)
    # Time can narrow a candidate set but cannot waive other matching conditions.
    transfer(6, [(11, 0), (11, 0), (12, 0), (12, 0)], 600, [600, 601, 602, 603])
    # Two indistinguishable credits still block a unique debit, even with accurate times.
    transfer(7, [(11, 0), (11, 0), (12, 0), (11, 0)], 700)
    return workbook_bytes(book)


def iso_transfer_workbook():
    book = Workbook(iso_dates=True)
    book.active.append(HEADERS)
    for day, mixed in ((8, True), (9, False)):
        first = datetime(2025, 6, day, 8, 0)
        second = datetime(2025, 6, day, 9, 0)
        for index, (stamp, outgoing) in enumerate(((first, True), (first, False), (second, True), (second, False))):
            if mixed:
                stamp = to_excel(stamp) if index < 2 else first
            account, peer = ('통장 A', '통장 B') if outgoing else ('통장 B', '통장 A')
            kind = '이체출금' if outgoing else '이체입금'
            book.active.append([stamp, account, peer, None, None, 100, kind, None, 100, 'KRW', 0])
    return workbook_bytes(book)


def check_status(page, number, status):
    expect(page.get_by_label(f'{number}행 가져오기', exact=True)).to_have_attribute('data-status', status)


def open_preview(page, workbook):
    page.locator('#preview-form input').set_input_files({
        'name': 'synthetic-times.xlsx', 'mimeType': XLSX_MIME, 'buffer': workbook,
    })
    page.get_by_role('button', name='미리보기', exact=True).click()


def verify(base):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get('CHROMIUM') or shutil.which('chromium'))
        try:
            page = browser.new_page()
            page.goto(base)
            register(page, '테스트', 'transfer-time@example.test')
            old = [{'row': 2, 'transaction_date': '2025-06-01', 'kind': 'transfer', 'account': '통장 A',
                    'counter_account': '통장 B', 'category': '이체', 'amount_krw': 100, 'memo': ''}]
            staged = page.request.post(base + '/api/exchange/preview', data={'source': fingerprint(old), 'rows': old})
            assert staged.ok, staged.text()
            committed = page.request.post(base + '/api/exchange/commit', data={
                'preview_id': staged.json()['preview_id'], 'rows': [2],
            })
            assert committed.ok and committed.json()['added'] == 1, committed.text()

            page.goto(base + '/tools/#exchange')
            workbook = transfer_workbook()
            open_preview(page, workbook)
            for number in (2, 4, 6):
                check_status(page, number, 'ready')
            for number in (3, 5, 7):
                check_status(page, number, 'transfer-linked')
            for number in range(8, 28):
                check_status(page, number, 'transfer-review')
            expect(page.locator('#preview-rows tr').nth(2)).to_contain_text('입금 7행과 연결')
            expect(page.locator('#preview-rows tr').nth(4)).to_contain_text('입금 5행과 연결')

            page.locator('#select-ready').click()
            with page.expect_request('**/api/exchange/preview') as submitted:
                submit_exchange(page)
            sent = submitted.value.post_data_json
            assert sent['source'] == fingerprint(old), sent
            assert [row['row'] for row in sent['rows']] == [2, 4, 6], sent
            assert all(set(row) == set(old[0]) for row in sent['rows']), sent
            check_status(page, 2, 'duplicate')
            submit_exchange(page)
            expect(page.locator('#preview')).to_be_hidden()
            total = page.request.get(base + '/api/summary?month=2025-06').json()
            assert (total['transaction_count'], total['transfers_krw']) == (3, 500), total

            page.reload()
            open_preview(page, workbook)
            page.locator('#select-ready').click()
            submit_exchange(page)
            for number in (2, 4, 6):
                check_status(page, number, 'duplicate')
            expect(page.locator('#commit-import')).to_be_disabled()
            assert page.request.get(base + '/api/summary?month=2025-06').json() == total

            open_preview(page, iso_transfer_workbook())
            for number in range(2, 6):
                check_status(page, number, 'transfer-review')
            for number, status in ((6, 'ready'), (7, 'transfer-linked'), (8, 'ready'), (9, 'transfer-linked')):
                check_status(page, number, status)
        finally:
            browser.close()


if __name__ == '__main__':
    main(verify, 'exact official workbook transfer timestamps and legacy import retry')
