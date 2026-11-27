"""Reconcile an extended Excel history against a bank statement in Chromium."""

import os
import re
import shutil

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

from debit_card_smoke import add_asset, asset_row
from scope_smoke import select_scope
from web_smoke import XLSX_MIME, main, register, workbook_bytes


BANK = "생활비 통장"
DEBIT = "생활비 체크카드"
CREDIT = "청구서 카드"
OVERDRAWN = "마이너스 통장"
LARGE = "큰 잔액 통장"


def post_entry(page, date, amount, account, kind="expense"):
    response = page.request.post("/api/entries", data={
        "client_id": account + date, "transaction_date": date, "kind": kind,
        "amount_krw": amount, "category": "식비", "account": account,
    })
    assert response.status == 201, response.text()


def import_october(page):
    book = Workbook()
    sheet = book.active
    sheet.append(["날짜", "종류", "분류", "결제수단", "메모", "금액"])
    sheet.append(["2025-10-01", "지출", "식비", DEBIT, "10월 장보기", 50000])
    page.get_by_label("엑셀 파일").set_input_files({
        "name": "october.xlsx", "mimeType": XLSX_MIME, "buffer": workbook_bytes(book),
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    expect(page.locator("#preview-rows")).to_contain_text("10월 장보기")
    page.locator("#select-ready").click()
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("#commit-import").click()
    expect(page.locator("#import-batches")).to_contain_text("1건을 가져왔습니다.")


def compare(page, amount, ledger_balance, actual_balance, difference, *, match=True):
    page.get_by_label("실제 잔액 (원)").fill(amount)
    page.get_by_role("button", name="잔액 대조", exact=True).click()
    expect(page.locator("#reconciliation-status")).to_have_text("잔액 일치" if match else "잔액 차이 있음")
    expect(page.locator("#reconciliation-ledger")).to_have_text(ledger_balance)
    expect(page.locator("#reconciliation-actual")).to_have_text(actual_balance)
    expect(page.locator("#reconciliation-difference")).to_have_text(difference)


def select_date(page, date, expected_balance):
    page.get_by_label("기준일").fill(date)
    expect(page.locator("#reconciliation-result")).to_be_hidden()
    expect(page.get_by_role("button", name="잔액 대조", exact=True)).to_be_disabled()
    page.get_by_role("button", name="조회", exact=True).click()
    expect(page.locator("#reconciliation-date")).to_have_attribute("datetime", date)
    expect(asset_row(page, BANK).locator(".asset-total strong")).to_have_text(expected_balance)
    expect(page.get_by_label("실제 잔액 (원)")).to_have_value("")


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        context = browser.new_context(base_url=base, **playwright.devices["iPhone 13"])
        page = context.new_page()
        page.goto("/")
        register(page, "첫째", "reconciliation-owner@example.test")
        invitation = page.request.post("/api/invites", data={})
        assert invitation.ok, invitation.text()
        page.goto("/assets/")
        add_asset(page, BANK, "bank", opening=500000)
        add_asset(page, DEBIT, "debit_card", bank=BANK)
        add_asset(page, CREDIT, "credit_card", opening=-70000)
        add_asset(page, OVERDRAWN, "bank", opening=-10000)
        add_asset(page, LARGE, "bank", opening=9_000_000_000_000_000)
        post_entry(page, "2025-11-03", 10000, BANK)
        post_entry(page, "2025-09-30", 10_000_000_000_001, LARGE, "income")
        select_date(page, "2025-11-01", "500,000원")
        account = page.get_by_label("대조할 자산")
        account.select_option(BANK)
        compare(page, "500000", "500,000원", "500,000원", "0원")

        page.goto("/tools/#exchange")
        import_october(page)
        page.get_by_role("link", name="계좌 잔액 대조").click(timeout=2000)
        expect(page).to_have_url(re.compile(r"/assets/#reconciliation$"))
        writes = []
        page.on("request", lambda request: writes.append(request) if request.method not in {"GET", "HEAD"} else None)

        select_date(page, "2025-10-01", "450,000원")
        expect(account.get_by_role("option", name=DEBIT, exact=True)).to_have_count(0)
        expect(account.get_by_role("option", name=CREDIT, exact=True)).to_have_count(0)
        account.select_option(BANK)
        compare(page, "500000", "450,000원", "500,000원", "+50,000원", match=False)
        assert not writes, [(request.method, request.url) for request in writes]
        asset_row(page, BANK).get_by_role("button", name=BANK + " 설정").click()
        opening = page.get_by_label("기초잔액 (원)")
        expect(opening).to_have_value("500000")
        opening.fill("550000")
        page.locator("#save-settings").click()
        expect(page.locator("#notice")).to_have_text("자산 설정을 저장했습니다.")
        expect(page.locator("#reconciliation-result")).to_be_hidden()
        expect(page.get_by_label("실제 잔액 (원)")).to_have_value("")
        assert [(request.method, request.url) for request in writes] == [("PUT", base + "/api/assets")]
        writes.clear()

        select_date(page, "2025-09-30", "550,000원")
        expect(account).to_have_value(BANK)
        compare(page, "550,000", "550,000원", "550,000원", "0원")

        select_date(page, "2025-10-01", "500,000원")
        expect(account).to_have_value(BANK)
        compare(page, "500000", "500,000원", "500,000원", "0원")
        compare(page, "490000", "500,000원", "490,000원", "-10,000원", match=False)
        compare(page, "510000", "500,000원", "510,000원", "+10,000원", match=False)
        page.get_by_label("실제 잔액 (원)").fill("1.5")
        expect(page.locator("#reconciliation-result")).to_be_hidden()
        page.get_by_role("button", name="잔액 대조", exact=True).click()
        expect(page.get_by_label("실제 잔액 (원)")).to_have_attribute("aria-invalid", "true")
        expect(page.locator("#reconciliation-result")).to_be_hidden()

        account.select_option(OVERDRAWN)
        expect(page.get_by_label("실제 잔액 (원)")).to_have_value("")
        compare(page, "-10,000", "-10,000원", "-10,000원", "0원")
        account.select_option(LARGE)
        expect(page.locator("#reconciliation-result")).to_be_hidden()
        compare(page, "9,010,000,000,000,002", "9,010,000,000,000,001원",
                "9,010,000,000,000,002원", "+1원", match=False)
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        assert not writes, [(request.method, request.url) for request in writes]

        member = browser.new_page(base_url=base, viewport={"width": 1200, "height": 850})
        member.goto("/")
        register(member, "둘째", "reconciliation-member@example.test", invitation.json()["code"])
        member.goto("/assets/?as_of=2025-10-01#reconciliation")
        expect(member.locator("#reconciliation-date")).to_have_attribute("datetime", "2025-10-01")
        expect(member.get_by_role("button", name="자산 추가")).to_be_hidden()
        member.get_by_label("대조할 자산").select_option(BANK)
        compare(member, "500000", "500,000원", "500,000원", "0원")

        second_tab = context.new_page()
        second_tab.goto("/")
        select_scope(second_tab, "내 장부")
        expect(page).to_have_url(base + "/")
        page.goto("/assets/#reconciliation")
        expect(page.get_by_role("heading", name="계좌 잔액 대조")).to_be_visible()
        expect(page.locator("#household")).to_have_text("내 장부")
        expect(page.get_by_label("대조할 자산")).to_be_hidden()
        expect(page.locator("#reconciliation-result")).to_be_hidden()
        expect(page.locator("#reconciliation-actual")).to_be_empty()
        browser.close()


if __name__ == "__main__":
    main(verify, "October Excel extension and exact account reconciliation across ledger scopes")
