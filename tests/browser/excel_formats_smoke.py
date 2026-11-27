"""Exercise signed Excel transactions, date selection and transfer reconciliation."""

from hashlib import sha256
import json
import os
import shutil

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

from web_smoke import XLSX_MIME, local_workbook_probe, main, register, submit_exchange, workbook_bytes


def statement():
    book = Workbook()
    book.active.title = "LOCAL_ONLY_INTRO"
    book.active.append(["LOCAL_ONLY_INTRO_CONTENT"])
    sheet = book.create_sheet("LOCAL_ONLY_STATEMENT")
    sheet.append(["거래일", "자산", "분류", "금액", "상대계좌", "메모", "이체 식별자"])
    sheet.append(["2025-01-01", "생활비", "기타", "+88", None, "LOCAL_ONLY_EARLIER"])
    sheet.append(["2025-01-02", "생활비", "급여", "+10,000", None, "급여"])
    sheet.append(["2025-01-03", "생활비", "식비/장보기", -2500, None, "장보기"])
    sheet.append(["2025-01-03", "생활비", "이체", -3000, "저축", "저축 이체"])
    sheet.append(["2025-01-03", "저축", "이체", 3000, "생활비", "LOCAL_ONLY_CREDIT"])
    sheet.append(["2025-01-03", "여유금", "기타", 3000, None, "독립 수입"])
    sheet.append(["2025-01-04", "생활비", "이체", -5000, None, "LOCAL_ONLY_UNPAIRED"])
    sheet.append(["2025-01-04", "생활비", "기타", -7000, None, "공동 통장", "LOCAL_ONLY_REFERENCE"])
    sheet.append(["2025-01-04", "공동 통장", "기타", 7000, None, "LOCAL_ONLY_CREDIT", "LOCAL_ONLY_REFERENCE"])
    sheet.append(["2025-01-04", "생활비", "이체", -6000, "저축"])
    sheet.append(["2025-01-04", "저축", "이체", 6000, "생활비"])
    sheet.append(["2025-01-04", "저축", "이체", 6000, "생활비"])
    sheet.append(["2025-01-04", "생활비", "이체", -6200, "예비비"])
    sheet.append(["2025-01-04", "예비비", "기타", 6200])
    sheet.append(["2025-01-04", "현금", "식비", -450])
    sheet.append(["2025-01-04", "저축", "기타", 450])
    sheet.append(["2025-02-01", "생활비", "식비", -900, None, "LOCAL_ONLY_LATER"])
    return workbook_bytes(book)


def verify_typed_fingerprint(page):
    book = Workbook()
    book.active.append(["거래일", "종류", "자산", "분류", "금액", "이체 식별자"])
    book.active.append(["2025-01-05", "지출", "생활비", "이체", 500, "=1+1"])
    legacy = {"2": {"transaction_date": "2025-01-05", "kind": "expense", "account": "생활비",
                    "counter_account": "", "category": "이체", "amount_krw": 500, "memo": ""}}
    expected = sha256(json.dumps(legacy, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    assert local_workbook_probe(page, workbook_bytes(book))["source"] == expected


def open_statement(page):
    page.locator("#preview-form input").set_input_files({
        "name": "LOCAL_ONLY_FILENAME.xlsx", "mimeType": XLSX_MIME, "buffer": statement(),
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    page.get_by_label("시트", exact=True).select_option("LOCAL_ONLY_STATEMENT")
    expect(page.locator("#preview-totals")).to_contain_text("종류")


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(executable_path=chromium)
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base)
            register(page, "엑셀", "statement@example.com")
            page.goto(base + "/tools/#exchange")
            expect(page.get_by_role("heading", name="엑셀 가져오기")).to_be_visible()
            verify_typed_fingerprint(page)
            requests = []
            page.on("request", lambda request: requests.append(request))
            open_statement(page)
            mode = page.get_by_label("거래 종류 읽기")
            mode.select_option("positive-expense")
            page.get_by_role("button", name="이 연결로 다시 보기").click()
            rows = page.locator("#preview-rows tr")
            expect(rows.nth(1)).to_contain_text("지출")
            mode.select_option("positive-income")
            page.get_by_role("button", name="이 연결로 다시 보기").click()
            expect(rows.nth(1)).to_contain_text("수입")
            expect(rows.nth(2)).to_contain_text("지출")
            expect(rows.nth(3)).to_contain_text("입금 6행과 연결")
            assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            expect(rows.nth(4).get_by_role("checkbox")).to_be_disabled()
            expect(rows.nth(6).get_by_role("checkbox")).to_be_disabled()
            expect(rows.nth(7)).to_contain_text("입금 10행과 연결")
            for number in (11, 12, 13, 14, 15):
                expect(page.get_by_label(f"{number}행 가져오기", exact=True)).to_be_disabled()
            for number in (16, 17):
                expect(page.get_by_label(f"{number}행 가져오기", exact=True)).to_be_enabled()

            page.get_by_label("2행 가져오기", exact=True).check()
            page.get_by_label("시작일", exact=True).fill("2025-01-02")
            page.get_by_label("종료일", exact=True).fill("2025-01-04")
            expect(rows).to_have_count(15)
            expect(page.locator("#selection-summary")).to_contain_text("거래 0건")
            page.get_by_label("종료일", exact=True).fill("2025-01-01")
            expect(page.locator("#commit-import")).to_be_disabled()
            page.get_by_label("종료일", exact=True).fill("2025-01-04")
            page.locator("#select-ready").click()
            expect(page.locator("#selection-summary")).to_contain_text(
                "수입 13,450원 · 순지출 2,950원 · 이체 10,000원"
            )
            assert not requests, [(request.method, request.url) for request in requests]
            submit_exchange(page)
            expect(page.locator("#import-result")).to_contain_text("7건")
            posted = [request for request in requests if request.method == "POST"]
            assert [request.url.split("/api/")[-1] for request in posted] == ["exchange/preview", "exchange/commit"]
            assert "LOCAL_ONLY" not in posted[0].post_data
            selected = posted[0].post_data_json["rows"]
            assert [(row["row"], row["kind"], row["amount_krw"]) for row in selected] == [
                (3, "income", 10000), (4, "expense", 2500), (5, "transfer", 3000),
                (7, "income", 3000), (9, "transfer", 7000), (16, "expense", 450), (17, "income", 450),
            ], selected
            assert selected[1]["category"] == "식비/장보기"
            assert (selected[2]["account"], selected[2]["counter_account"]) == ("생활비", "저축")
            assert (selected[4]["account"], selected[4]["counter_account"]) == ("생활비", "공동 통장")
            summary = page.request.get(base + "/api/summary?month=2025-01").json()
            assert (summary["income_krw"], summary["net_expense_krw"], summary["transfers_krw"]) == (13450, 2950, 10000)

            requests.clear()
            open_statement(page)
            mode.select_option("positive-income")
            page.get_by_role("button", name="이 연결로 다시 보기").click()
            page.get_by_label("종료일", exact=True).fill("2025-01-02")
            page.get_by_label("시작일", exact=True).fill("2025-01-02")
            expect(rows).to_have_count(1)
            page.locator("#select-ready").click()
            submit_exchange(page)
            expect(rows.first).to_contain_text("가져온 거래")
            replay = [request for request in requests if request.method == "POST"]
            assert len(replay) == 1 and replay[0].post_data_json["source"] == posted[0].post_data_json["source"]
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "signed Excel, local date range and transfer legs")
