"""Reconcile a synthetic 3,000-row Money Manager export in real Chromium."""

import os
import shutil
from datetime import datetime

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

from membership_smoke import invite
from three_member_ledger_smoke import month, record
from web_smoke import XLSX_MIME, main, register, submit_exchange, workbook_bytes

OWNER = "max-workbook-owner@example.test"
MEMBER = "max-workbook-member@example.test"
JAN, FEB = "2025-01", "2025-02"
SENTINEL = "둘째가 직접 기록한 간식"
TRANSFER = "단일 저축 이체"

# Independent reconciliation of the fixture design. January has 500 of each
# regular amount, three 1,250-won purchases, and one reconciled transfer.
# February has 497 of each regular amount and no accepted transfer or adjustment.
IMPORT_TOTALS = {
    JAN: (1504, 500 * 1200, 500 * (2300 + 3400) + 3 * 1250, 8700),
    FEB: (1491, 497 * 2100, 497 * (3200 + 4300), 0),
}
IMPORTED = sum(total[0] for total in IMPORT_TOTALS.values())


def synthetic_export():
    book = Workbook()
    sheet = book.active
    sheet.title = "가상 장부"
    sheet.append(["기간", "자산", "분류", "소분류", "내용", "KRW", "수입/지출", "추가입력", "금액", "화폐", "자산"])

    def append(date, account, category, memo, amount, kind, principal, currency="KRW"):
        sheet.append([date, account, category, None, memo, amount, kind,
                      "기기에만 남는 가상 추가입력", principal, currency, 123456789])

    boundary = datetime(2025, 1, 31, 18)
    for memo in ("반복 영수증", "반복 영수증", "같은 금액 별개 구매"):
        append(boundary, "생활비 카드", "식비", memo, 1250, "지출", 1250)
    append(boundary, "생활비 통장", "저축 통장", TRANSFER, 8700, "이체출금", 6, "USD")
    append(boundary.replace(hour=9), "저축 통장", "생활비 통장", "연결할 입금", 8700, "이체입금", 6, "USD")

    next_day = datetime(2025, 2, 1, 10)
    append(next_day, "생활비 통장", "저축 통장", "짝이 여러 개인 출금", 9100, "이체출금", 9100)
    for memo in ("첫 번째 입금 후보", "두 번째 입금 후보"):
        append(next_day, "저축 통장", "생활비 통장", memo, 9100, "이체입금", 9100)
    append(next_day, "생활비 카드", "식비", "음수 금액 확인", -999, "지출", 999)

    for index in range(500):
        date = datetime(2025, 1, index % 30 + 1, 13)
        append(date, "생활비 통장", "급여", f"1월 가상 수입 {index}", 1200, "수입", 1200)
        append(date, "생활비 카드", "식비", f"1월 가상 식비 {index}", 2300, "지출", 2300)
        append(date, "현금", "교통", f"1월 가상 교통비 {index}", 3400, "지출", 3400)
    for index in range(497):
        date = datetime(2025, 2, index % 27 + 2, 13)
        append(date, "생활비 통장", "급여", f"2월 가상 수입 {index}", 2100, "수입", 2100)
        append(date, "생활비 카드", "식비", f"2월 가상 식비 {index}", 3200, "지출", 3200)
        append(date, "현금", "교통", f"2월 가상 교통비 {index}", 4300, "지출", 4300)

    assert sheet.max_row == 3001  # 3,000 source rows plus the header.
    return {"name": "synthetic-money-manager.xlsx", "mimeType": XLSX_MIME, "buffer": workbook_bytes(book)}


def open_preview(page, base, workbook):
    page.goto(base + "/tools/#exchange")
    expect(page.locator("#import-history-refresh")).to_be_enabled()
    page.locator("#preview-form input").set_input_files(workbook)
    page.get_by_role("button", name="미리보기", exact=True).click()
    expect(page.locator("#preview-totals")).to_contain_text("편한가계부 형식입니다")
    expect(page.locator("#preview-rows tr")).to_have_count(3000)
    expect(page.locator("#preview-rows input").last).to_have_attribute("aria-label", "3001행 가져오기")


def verify_month(page, key, totals):
    count, income, expense, transfer = totals
    month(page, key)
    expect(page.locator("#out-total")).to_have_text(f"{expense:,}원")
    expect(page.locator("#in-total")).to_have_text(f"{income:,}원")
    expect(page.locator("#transfer-total")).to_have_text(f"{transfer:,}원")
    rows = page.locator("#entry-list .entry-row")
    expect(rows).to_have_count(count)
    return rows


def verify_imported_months(member):
    count, income, expense, transfer = IMPORT_TOTALS[JAN]
    rows = verify_month(member, JAN, (count + 1, income, expense + 731, transfer))
    expect(rows.filter(has_text="반복 영수증")).to_have_count(2)
    expect(rows.filter(has_text="같은 금액 별개 구매")).to_contain_text("1,250원")
    transfer_row = rows.filter(has_text=TRANSFER)
    expect(transfer_row).to_contain_text("8,700원")
    expect(transfer_row).to_contain_text("생활비 통장 → 저축 통장 · 첫째")
    expect(rows.filter(has_text=SENTINEL)).to_contain_text("둘째")
    rows = verify_month(member, FEB, IMPORT_TOTALS[FEB])
    expect(rows.filter(has_text="2월 가상 교통비 496")).to_contain_text("4,300원")


def verify_flow(base, owner, member, fresh):
    workbook = synthetic_export()
    owner.goto(base)
    register(owner, "첫째", OWNER)
    member.goto(base)
    register(member, "둘째", MEMBER, invite=invite(owner))
    month(member, JAN)
    record(member, JAN + "-01", "expense", 731, "현금", SENTINEL, category="식비")
    verify_month(member, JAN, (1, 0, 731, 0))
    entries_url = base + f"/api/entries?month={JAN}"
    sentinel, = member.request.get(entries_url).json()

    open_preview(owner, base, workbook)
    for status, count in (("ready", IMPORTED), ("transfer-linked", 1), ("transfer-review", 3), ("error", 1)):
        expect(owner.locator(f'#preview-rows input[data-status="{status}"]')).to_have_count(count)
    preview = owner.locator("#preview-rows tr")
    expect(preview.nth(3)).to_contain_text("입금 6행과 연결")
    expect(preview.nth(4)).to_contain_text("출금 5행에 포함")
    for number in (7, 8, 9):
        ambiguous = owner.get_by_label(f"{number}행 가져오기", exact=True)
        expect(ambiguous).to_have_attribute("data-status", "transfer-review")
        expect(ambiguous).to_be_disabled()
    expect(preview.nth(8)).to_contain_text("금액(원) 값을 확인하세요.")
    owner.locator("#select-ready").click()
    expect(owner.locator("#preview-rows input:checked")).to_have_count(IMPORTED)
    selection = owner.locator("#selection-summary")
    for key, (_, income, expense, transfer) in IMPORT_TOTALS.items():
        expect(selection).to_contain_text(f"{key} · 수입 {income:,}원 · 순지출 {expense:,}원 · 이체 {transfer:,}원")
    submit_exchange(owner)
    batch = owner.locator("#import-batches li")
    expect(batch).to_have_count(1)
    expect(batch).to_contain_text(f"{IMPORTED}건을 가져왔습니다.")
    expect(batch).to_contain_text("2025-01-01 ~ 2025-02-28")

    member.locator("#refresh").click()
    verify_imported_months(member)

    fresh.goto(base)
    fresh.get_by_label("이메일", exact=True).fill(OWNER)
    fresh.get_by_label("비밀번호", exact=True).fill("Test-only-password")
    fresh.locator("#auth-submit").click()
    expect(fresh.locator("#house-title")).to_have_text("예시 가족")
    open_preview(fresh, base, workbook)
    posted = []
    fresh.on("request", lambda request: posted.append(request.url) if request.method == "POST" else None)
    fresh.locator("#select-ready").click()
    submit_exchange(fresh)
    expect(fresh.locator('#preview-rows input[data-status="duplicate"]:disabled')).to_have_count(IMPORTED)
    expect(fresh.locator("#preview-rows input:checked")).to_have_count(0)
    expect(fresh.locator("#commit-import")).to_be_disabled()
    assert posted == [base + "/api/exchange/preview"], posted
    batch = fresh.locator("#import-batches li")
    expect(batch).to_have_count(1)
    verify_imported_months(member)

    fresh.once("dialog", lambda dialog: dialog.accept())
    batch.get_by_role("button", name="가져오기 되돌리기").click()
    expect(fresh.locator("#import-feedback")).to_have_text(f"{IMPORTED}건을 되돌렸습니다.")
    expect(batch).to_contain_text("되돌림")
    member.locator("#refresh").click()
    verify_month(member, FEB, (0, 0, 0, 0))
    verify_month(member, JAN, (1, 0, 731, 0))
    assert member.request.get(entries_url).json() == [sentinel]

    for key, (count, income, expense, transfer) in IMPORT_TOTALS.items():
        print(f"{key}: {count} imported entries, income {income:,}, net expense {expense:,}, transfers {transfer:,} KRW",
              flush=True)


def verify(base):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
        try:
            owner = browser.new_page()
            member = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            fresh = browser.new_page()
            verify_flow(base, owner, member, fresh)
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "3,000-row Korean Excel import, second member reconciliation, fresh login retry and undo")
