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


def fingerprint(rows):
    fields = {str(row["row"]): {key: value for key, value in row.items() if key != "row"} for row in rows}
    return sha256(json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def verify_typed_fingerprint(page):
    book = Workbook()
    book.active.append(["거래일", "종류", "자산", "분류", "금액", "이체 식별자"])
    book.active.append(["2025-01-05", "지출", "생활비", "이체", 500, "=1+1"])
    legacy = [{"row": 2, "transaction_date": "2025-01-05", "kind": "expense", "account": "생활비",
               "counter_account": "", "category": "이체", "amount_krw": 500, "memo": ""}]
    assert local_workbook_probe(page, workbook_bytes(book))["source"] == fingerprint(legacy)


def open_statement(page):
    page.locator("#preview-form input").set_input_files({
        "name": "LOCAL_ONLY_FILENAME.xlsx", "mimeType": XLSX_MIME, "buffer": statement(),
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    page.get_by_label("시트", exact=True).select_option("LOCAL_ONLY_STATEMENT")
    expect(page.locator("#preview-totals")).to_contain_text("종류")


def review_selection(page, *, dates, count, totals, confirm):
    messages = []

    def handle(dialog):
        messages.append(dialog.message)
        if confirm:
            dialog.accept()
        else:
            dialog.dismiss()

    page.once("dialog", handle)
    page.locator("#commit-import").click()
    assert len(messages) == 1, messages
    message = messages[0]
    for expected in ("예시 가족", *dates, f"{count}건", totals):
        assert expected in message, message
    assert "LOCAL_ONLY" not in message, message
    return message


def verify_desktop_reconciliation(page, base):
    page.goto(base + "/tools/#exchange")
    expect(page.locator("#import-history-refresh")).to_be_enabled()
    book = Workbook()
    sheet = book.active
    sheet.title = "LOCAL_ONLY_DESKTOP_SHEET"
    sheet.append(["거래일", "종류", "자산", "분류", "금액", "상대계좌", "메모"])
    sheet.append(["2025-02-12", "환불", "현금", "식비", 155, None, "LOCAL_ONLY_SELECTED_NOTE"])
    sheet.append(["2025-02-20", "수입", "현금", "급여", 30000])
    sheet.append(["2025-01-29", "지출", "현금", "식비", 1200])
    sheet.append(["2025-02-11", "이체", "현금", "저축", 700, "저축"])
    sheet.append(["2025-02-10", "지출", "현금", "식비", 415])
    page.locator("#preview-form input").set_input_files({
        "name": "LOCAL_ONLY_DESKTOP.xlsx", "mimeType": XLSX_MIME, "buffer": workbook_bytes(book),
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    page.locator("#select-ready").click()
    start = page.get_by_label("시작일", exact=True)
    end = page.get_by_label("종료일", exact=True)
    start.fill("2025-02-01")
    end.fill("2025-02-28")
    page.get_by_label("3행 가져오기", exact=True).uncheck()
    requests = []
    page.on("request", lambda request: requests.append(request) if request.method == "POST" else None)
    message = review_selection(page, dates=("2025-02-10", "2025-02-12"), count=3,
                               totals="수입 0원 · 순지출 260원 · 이체 700원", confirm=False)
    assert all(date not in message for date in ("2025-02-01", "2025-02-28", "2025-02-20", "2025-01-29")), message
    summary = page.request.get(base + "/api/summary?month=2025-02").json()
    assert summary["transaction_count"] == 0, summary
    assert not requests, [request.url for request in requests]

    start.fill("2025-01-01")
    page.locator("#select-ready").click()
    monthly = page.locator("#selection-summary")
    expect(monthly).to_contain_text("2025-01 · 수입 0원 · 순지출 1,200원 · 이체 0원")
    expect(monthly).to_contain_text("2025-02 · 수입 30,000원 · 순지출 260원 · 이체 700원")
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    review_selection(page, dates=("2025-01-29", "2025-02-20"), count=5,
                     totals="수입 30,000원 · 순지출 1,460원 · 이체 700원", confirm=True)
    expect(page.locator("#import-result")).to_contain_text("5건")
    assert [request.url.split("/api/")[-1] for request in requests] == ["exchange/preview", "exchange/commit"]
    assert [row["row"] for row in requests[0].post_data_json["rows"]] == [2, 3, 4, 5, 6]
    for month, expected in (("2025-01", (8, 13450, 4150, 10000)), ("2025-02", (4, 30000, 260, 700))):
        summary = page.request.get(base + f"/api/summary?month={month}").json()
        actual = tuple(summary[key] for key in ("transaction_count", "income_krw", "net_expense_krw", "transfers_krw"))
        assert actual == expected, summary


def verify_typed_transfer(page, base, requests):
    legacy = [
        {"row": 2, "transaction_date": "2025-03-01", "kind": "expense", "account": "생활비",
         "counter_account": "", "category": "이체", "amount_krw": 4000, "memo": ""},
        {"row": 3, "transaction_date": "2025-03-01", "kind": "income", "account": "비상금",
         "counter_account": "", "category": "이체", "amount_krw": 4000, "memo": "LOCAL_ONLY_DEPOSIT"},
        {"row": 4, "transaction_date": "2025-03-04", "kind": "transfer", "account": "생활비",
         "counter_account": "저축", "category": "이체", "amount_krw": 8000, "memo": ""},
    ]
    preview = page.request.post(base + "/api/exchange/preview", data={"source": fingerprint(legacy), "rows": legacy})
    assert preview.ok, preview.text()
    recorded = page.request.post(base + "/api/exchange/commit", data={
        "preview_id": preview.json()["preview_id"], "rows": [2, 3, 4],
    })
    assert recorded.ok and recorded.json()["added"] == 3, recorded.text()
    requests.clear()
    book = Workbook()
    sheet = book.active
    sheet.append(["날짜", "구분", "자산", "분류", "금액", "이체 식별자", "메모"])
    sheet.append(["2025-03-01", "지출", "생활비", "이체", 4000, "LOCAL_ONLY_PAIR"])
    sheet.append(["2025-03-01", "수입", "비상금", "이체", 4000, "LOCAL_ONLY_PAIR", "LOCAL_ONLY_DEPOSIT"])
    sheet.append(["2025-03-02", "지출", "생활비", "이체", 6000, "LOCAL_ONLY_AMBIGUOUS"])
    sheet.append(["2025-03-02", "수입", "비상금", "이체", 6000, "LOCAL_ONLY_AMBIGUOUS"])
    sheet.append(["2025-03-02", "수입", "저축", "이체", 6000, "LOCAL_ONLY_AMBIGUOUS"])
    sheet.append(["2025-03-03", "지출", "생활비", "이체", 7000])
    sheet.append(["2025-03-03", "수입", "저축", "이체", 7000])
    sheet.append(["2025-03-04", "지출", "생활비", "기타", 8000])
    sheet.append(["2025-03-04", "수입", "저축", "기타", 8000])
    sheet.append(["2025-03-04", "수입", "생활비", "기타", 8000])
    page.locator("#preview-form input").set_input_files({
        "name": "typed.xlsx", "mimeType": XLSX_MIME, "buffer": workbook_bytes(book),
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    rows = page.locator("#preview-rows tr")
    expect(rows.first).to_contain_text("입금 3행과 연결")
    for number in range(3, 9):
        expect(page.get_by_label(f"{number}행 가져오기", exact=True)).to_be_disabled()
    check = page.get_by_label("2행 가져오기", exact=True)
    check.check()
    expect(page.locator("#selection-summary")).to_contain_text("수입 0원 · 순지출 0원 · 이체 4,000원")
    assert not requests, [(request.method, request.url) for request in requests]
    submit_exchange(page)
    expect(rows.first).to_contain_text("중복 가능성")
    expect(check).not_to_be_checked()
    expect(page.locator("#commit-import")).to_be_disabled()
    posted = [request for request in requests if request.method == "POST"]
    assert [request.url.split("/api/")[-1] for request in posted] == ["exchange/preview"]
    data = posted[0].post_data_json
    assert data["rows"] == [{"row": 2, "transaction_date": "2025-03-01", "kind": "transfer", "account": "생활비",
                             "counter_account": "비상금", "category": "이체", "amount_krw": 4000, "memo": ""}]
    assert "LOCAL_ONLY" not in posted[0].post_data
    totals = page.request.get(base + "/api/summary?month=2025-03").json()
    assert (totals["transaction_count"], totals["transfers_krw"]) == (3, 8000), totals
    check.check()
    expect(page.locator("#commit-import")).to_be_enabled()
    submit_exchange(page, confirm=False)
    assert [request for request in requests if request.method == "POST"] == posted
    check.uncheck()

    requests.clear()
    for number in (9, 10, 11):
        page.get_by_label(f"{number}행 가져오기", exact=True).check()
    submit_exchange(page)
    for number in (9, 10):
        expect(rows.nth(number - 2)).to_contain_text("중복 가능성")
        expect(page.get_by_label(f"{number}행 가져오기", exact=True)).not_to_be_checked()
    expect(page.get_by_label("11행 가져오기", exact=True)).to_be_checked()
    assert [request.url.split("/api/")[-1] for request in requests if request.method == "POST"] == ["exchange/preview"]


def verify_separate_categories(page, base):
    page.goto(base + "/tools/#exchange")
    expect(page.locator("#import-history-refresh")).to_be_enabled()
    book = Workbook()
    sheet = book.active
    sheet.append(["날짜", "종류", "자산", "대분류", "소분류", "금액", "상대 자산", "사용자 열"])
    sheet.append(["2025-04-01", "지출", "현금", "식비", "장보기", 120, None, "생필품"])
    sheet.append(["2025-04-01", "지출", "현금", "교통", None, 80])
    sheet.append(["2025-04-02", "환불", "현금", "식비>장보기", "식비 > 장보기", 30])
    sheet.append(["2025-04-02", "지출", "현금", "식비 > 장보기", "LOCAL_ONLY_CONFLICT", 50])
    sheet.append(["2025-04-02", "지출", "현금", "식비", "=1+1", 70])
    sheet.append(["2025-04-02", "지출", "현금", "가" * 60, "나" * 40, 90])
    sheet.append(["2025-04-02", "지출", "현금", None, "외식", 100])
    sheet.append(["2025-04-03", "이체 출금", "현금", "이체", "저축", 300, "저축"])
    sheet.append(["2025-04-03", "이체 입금", "저축", "이체", "현금", 300, "현금"])
    sheet.append(["2025-04-04", "지출", "현금", "의료", "LOCAL_ONLY_NOTE", 135])
    sheet.append(["2025-04-04", "지출", "현금", "교통/차량", "버스›기차", 25])
    sheet.append(["2025-04-04", "지출", "현금", "건강", "건강>약국", 35])
    sheet.append(["2025-04-04", "지출", "현금", "건강", "건강 > 병원 > 건물", 45])
    sheet.append(["2025-04-04", "지출", "현금", "건강", "이체", 55])
    requests = []
    page.on("request", lambda request: requests.append(request))
    page.locator("#preview-form input").set_input_files({
        "name": "LOCAL_ONLY_FILENAME.xlsx", "mimeType": XLSX_MIME, "buffer": workbook_bytes(book),
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    rows = page.locator("#preview-rows tr")
    categories = rows.locator("td:nth-child(5)")
    expect(rows).to_have_count(14)
    assert categories.first.inner_text() == "식비 > 장보기", categories.first.inner_text()
    child = page.get_by_role("combobox", name="소분류", exact=True)
    expect(child).to_have_value("소분류")
    expect(categories.nth(1)).to_have_text("교통")
    expect(categories.nth(2)).to_have_text("식비 > 장보기")
    expect(categories.nth(10)).to_have_text("교통/차량 > 버스›기차")
    expect(categories.nth(11)).to_have_text("건강 > 약국")
    for number, message in ((5, "분류"), (6, "수식"), (7, "100자"), (8, "분류"), (14, "분류")):
        expect(rows.nth(number - 2)).to_contain_text(message)
        expect(page.get_by_label(f"{number}행 가져오기", exact=True)).to_be_disabled()
    expect(rows.nth(7)).to_contain_text("입금 10행과 연결")
    expect(categories.nth(7)).to_have_text("이체")
    expect(page.get_by_label("10행 가져오기", exact=True)).to_be_disabled()

    remap = page.get_by_role("button", name="이 연결로 다시 보기")
    child.select_option("")
    remap.click()
    expect(categories.first).to_have_text("식비")
    expect(categories.nth(2)).to_have_text("식비>장보기")
    expect(page.get_by_label("6행 가져오기", exact=True)).to_be_enabled()
    child.select_option("사용자 열")
    remap.click()
    expect(categories.first).to_have_text("식비 > 생필품")
    child.select_option("소분류")
    remap.click()
    expect(categories.first).to_have_text("식비 > 장보기")
    expect(categories.last).to_have_text("건강 > 이체")
    mode = page.get_by_label("거래 종류 읽기")
    mode.select_option("positive-expense")
    remap.click()
    expect(rows.last).to_contain_text("소분류의 이체 표기와 거래 종류를 확인하세요.")
    expect(page.get_by_label("15행 가져오기", exact=True)).to_be_disabled()
    mode.select_option("type")
    remap.click()
    expect(categories.last).to_have_text("건강 > 이체")
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")

    for number in (2, 3, 4, 9):
        page.get_by_label(f"{number}행 가져오기", exact=True).check()
    assert not requests, [(request.method, request.url) for request in requests]
    submit_exchange(page)
    expect(page.locator("#import-result")).to_contain_text("4건")
    posted = [request for request in requests if request.method == "POST"]
    assert [request.url.split("/api/")[-1] for request in posted] == ["exchange/preview", "exchange/commit"]
    assert "LOCAL_ONLY" not in posted[0].post_data
    data = posted[0].post_data_json
    expected = [(2, "expense", "식비 > 장보기"), (3, "expense", "교통"),
                (4, "refund", "식비 > 장보기"), (9, "transfer", "이체")]
    assert [(row["row"], row["kind"], row["category"]) for row in data["rows"]] == expected
    assert all("subcategory" not in row for row in data["rows"])
    entries = page.request.get(base + "/api/entries?month=2025-04").json()
    assert sorted((row["kind"], row["category"]) for row in entries) == sorted(
        (kind, category) for _, kind, category in expected
    )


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
            expect(page.get_by_role("heading", name="엑셀 가져오기", exact=True)).to_be_visible()
            expect(page.locator("#import-history-refresh")).to_be_enabled()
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
            review_selection(page, dates=("2025-01-02", "2025-01-04"), count=7,
                             totals="수입 13,450원 · 순지출 2,950원 · 이체 10,000원", confirm=True)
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
            verify_typed_transfer(page, base, requests)
            verify_separate_categories(page, base)
            desktop = browser.new_page(viewport={"width": 1280, "height": 900}, storage_state=page.context.storage_state())
            desktop.on("pageerror", lambda error: errors.append(str(error)))
            verify_desktop_reconciliation(desktop, base)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "signed Excel, separate category columns, local date range and transfer legs")
