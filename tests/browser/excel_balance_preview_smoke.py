"""Compare selected Excel movements with the ledger before transmitting rows."""

import os
from pathlib import Path
import shutil

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

from debit_card_smoke import add_asset, asset_row
from scope_smoke import select_scope
from web_smoke import XLSX_MIME, main, register, workbook_bytes


BANK = "생활비 통장"
DEBIT = "생활비 체크카드"
CARD = "청구서 카드"
SAVINGS = "저축"


def load_file(page, rows):
    workbook = Workbook()
    workbook.active.append(["날짜", "종류", "자산", "상대 자산", "분류", "금액(원)", "메모"])
    for row in rows:
        workbook.active.append(row)
    page.get_by_label("엑셀 파일").set_input_files({
        "name": "selected-synthetic.xlsx", "mimeType": XLSX_MIME, "buffer": workbook_bytes(workbook),
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    expect(page.locator('#preview-rows input[data-status="ready"]').first).to_be_visible()


def balance_row(page, account, start, finish):
    row = page.locator("#import-balance-rows").get_by_role("row").filter(
        has=page.get_by_role("rowheader", name=account, exact=True),
    )
    expect(row.locator("[data-before]")).to_have_text(start)
    expect(row.locator("[data-after]")).to_have_text(finish)
    return row


def capture_projection(page, name):
    if directory := os.environ.get("LEDGER_EXCEL_BALANCE_SCREENSHOT_DIR"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        page.locator("#import-balances").screenshot(path=target / name, scale="css")


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        context = browser.new_context(base_url=base, **playwright.devices["iPhone 13"])
        page = context.new_page()
        page.goto("/")
        register(page, "가", "balance-preview@example.test")
        page.goto("/assets/")
        add_asset(page, BANK, "bank", opening=500000)
        add_asset(page, DEBIT, "debit_card", bank=BANK)
        add_asset(page, SAVINGS, "savings", opening=9_000_000_000_000_000)
        add_asset(page, CARD, "credit_card", opening=-70000)
        for client_id, date, account, amount, kind in (
            ("november", "2025-11-03", BANK, 10000, "expense"),
            ("large", "2025-09-30", SAVINGS, 10_000_000_000_001, "income"),
        ):
            result = page.request.post("/api/entries", data={
                "client_id": client_id, "transaction_date": date, "kind": kind,
                "amount_krw": amount, "category": "식비", "account": account,
            })
            assert result.status == 201, result.text()

        page.goto("/tools/#exchange")
        expect(page.locator("#import-history-status")).to_have_text("가져오기 기록이 없습니다.")
        requests = []
        page.on("request", lambda request: requests.append(request) if "/api/" in request.url else None)
        rows = [
            ["2025-10-01", "지출", DEBIT, None, "식비", 50000, "10월 장보기"],
            ["2025-10-02", "환불", DEBIT, None, "식비", 2000, "부분 환불"],
            ["2025-10-03", "이체", BANK, SAVINGS, "이체", 10000, "저축 이체"],
            ["2025-10-04", "카드대금납부", BANK, CARD, "이체", 70000, "카드 납부"],
        ]
        load_file(page, rows)
        page.get_by_role("checkbox", name="2행 가져오기").check()
        assert not requests, [(request.method, request.url) for request in requests]
        lookup = page.get_by_role("button", name="예상 잔액 조회", exact=True)
        lookup.click(timeout=2000)
        row = balance_row(page, BANK, "500,000원", "450,000원")
        expect(page.locator("#import-balance-rows")).not_to_contain_text(DEBIT)
        row.get_by_role("textbox", name="실제 마지막 잔액").fill("500,000")
        expect(row.locator("[data-difference]")).to_have_text("+50,000원")
        capture_projection(page, "historical-mobile.png")
        assert [(request.method, request.url, request.post_data) for request in requests] == [(
            "GET", base + "/api/assets/import-range?from_date=2025-10-01&through_date=2025-10-01", None,
        )]
        assert requests[0].header_value("x-ledger-context")
        page.once("dialog", lambda dialog: dialog.dismiss())
        page.locator("#commit-import").click()
        assert len(requests) == 1

        # The owner saves the corrected opening amount from the linked settings page.
        with page.expect_popup() as settings:
            page.get_by_role("link", name="자산 설정 (새 탭)").click()
        asset_page = settings.value
        asset_row(asset_page, BANK).get_by_role("button", name=BANK + " 설정").click()
        opening = asset_page.get_by_label("기초잔액 (원)")
        expect(opening).to_have_value("500000")
        opening.fill("550000")
        asset_page.locator("#save-settings").click()
        expect(asset_page.locator("#notice")).to_have_text("자산 설정을 저장했습니다.")
        asset_page.close()
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#commit-import").click()
        row = balance_row(page, BANK, "550,000원", "500,000원")
        expect(page.locator("#import-balance-status")).to_contain_text("장부가 바뀌었습니다")
        assert all(request.method == "GET" for request in requests)
        row.get_by_role("textbox", name="실제 마지막 잔액").fill("500000")
        expect(row.locator("[data-difference]")).to_have_text("0원")
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#commit-import").click()
        expect(page.locator("#import-batches")).to_contain_text("1건을 가져왔습니다.")
        bank = next(asset for asset in page.request.get("/api/assets?as_of=2025-10-01").json()["assets"]
                    if asset["name"] == BANK)
        assert (bank["opening_balance_krw"], bank["balance_krw"]) == (550000, 500000)

        # The second selection overlaps the first batch. The duplicate is removed
        # before a new commit, and the revised projection keeps the posted purchase.
        load_file(page, rows)
        page.locator("#select-ready").click()
        lookup.click()
        balance_row(page, BANK, "550,000원", "372,000원")
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#commit-import").click()
        expect(page.get_by_role("checkbox", name="2행 가져오기")).to_be_disabled()
        expect(page.locator("#import-balance-rows")).to_be_hidden()
        lookup.click()
        balance_row(page, BANK, "500,000원", "422,000원")
        balance_row(page, CARD, "-70,000원", "0원")
        row = balance_row(page, SAVINGS, "9,010,000,000,000,001원", "9,010,000,000,010,001원")
        row.get_by_role("textbox", name="실제 마지막 잔액").fill("9,010,000,000,010,002")
        expect(row.locator("[data-difference]")).to_have_text("+1원")
        assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")

        other = context.new_page()
        other.goto("/")
        select_scope(other, "내 장부")
        expect(page).to_have_url(base + "/")
        page.goto("/tools/#exchange")
        load_file(page, rows)
        page.get_by_role("checkbox", name="2행 가져오기").check()
        delayed = []
        page.route(lambda url: url.endswith("from_date=2025-10-01&through_date=2025-10-01"),
                   lambda route: delayed.append(route), times=1)
        with page.expect_request(lambda request: "/api/assets/import-range?" in request.url):
            lookup.click()
        expect(page.locator("#commit-import")).to_be_disabled()
        page.get_by_role("checkbox", name="3행 가져오기").check()
        lookup.click()
        balance_row(page, DEBIT, "0원", "-48,000원")
        with page.expect_response(lambda response: response.url.endswith("through_date=2025-10-01")):
            delayed[0].continue_()
        row = balance_row(page, DEBIT, "0원", "-48,000원")
        row.get_by_role("textbox", name="실제 마지막 잔액").fill("-48000.5")
        expect(row.get_by_role("textbox", name="실제 마지막 잔액")).to_have_attribute("aria-invalid", "true")
        expect(page.locator("#import-balance-rows")).not_to_contain_text(BANK)

        invalid = page.request.get("/api/assets/import-range?from_date=2025-10-01&through_date=2025-09-30")
        assert invalid.status == 422, invalid.text()
        year_one = page.request.get("/api/assets/import-range?from_date=0001-01-01&through_date=0001-01-01")
        assert year_one.ok, year_one.text()

        # A first import starts from a configured opening balance on a fresh ledger.
        first_bank = "개인 이관 통장"
        first_setting = page.request.put("/api/assets", data={
            "name": first_bank, "kind": "bank", "opening_balance_krw": 550000,
        })
        assert first_setting.ok, first_setting.text()
        first_page = context.new_page()
        first_page.set_viewport_size({"width": 1200, "height": 800})
        first_page.goto("/tools/#exchange")
        load_file(first_page, [["2025-10-01", "지출", first_bank, None, "식비", 50000, "첫 이관"]])
        first_page.locator("#select-ready").click()
        first_page.get_by_role("button", name="예상 잔액 조회", exact=True).click()
        balance_row(first_page, first_bank, "550,000원", "500,000원")
        expect(first_page.locator("#import-history-status")).to_have_text("가져오기 기록이 없습니다.")
        capture_projection(first_page, "first-import-desktop.png")
        browser.close()


if __name__ == "__main__":
    main(verify, "Excel balance projection, exact won, and scoped duplicate handling")
