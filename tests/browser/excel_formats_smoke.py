"""Exercise Excel export formats, date selection and transfer reconciliation."""

from datetime import datetime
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
    page.get_by_role("combobox", name="시트", exact=True).select_option("LOCAL_ONLY_STATEMENT")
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


def verify_realbyte_export(page, base):
    page.goto(base + "/tools/#exchange")
    expect(page.locator("#import-history-refresh")).to_be_enabled()
    book = Workbook()
    sheet = book.active
    sheet.append(["기간", "자산", "분류", "소분류", "내용", "KRW", "수입/지출", "추가입력", "금액", "화폐", "자산"])
    day = datetime(2025, 5, 10, 18, 30)
    for values in (
        ["여행", "식비", "간식", "간식 구매", 12500, "지출", 8.75],
        ["여행", "급여", None, "추가 수입", 10400, "수입", 7],
        ["여행", "저축", None, "공동 통장으로 이동", 4200, "이체출금", 3.25],
        ["저축", "여행", None, "LOCAL_ONLY_CREDIT", 4200, "이체입금", 3.25],
        ["여행", "저축", None, None, 2000, "이체출금", 2],
        ["저축", "여행", None, None, 2000, "이체입금", 2.25],
        ["저축", "여행", None, None, 2000, "이체입금", 2],
        ["여행", "공동", None, None, 5000, "이체출금", 5],
        ["공동", "여행", None, None, 5001, "이체입금", 5],
        ["여행", "여행", None, None, 3000, "이체출금", 3],
        ["여행", "여행", None, None, 3000, "이체입금", 3],
        ["여행", "식비", None, None, -2500, "지출", 2],
        [7654321, "식비", None, None, 1000, "지출", 1],
        ["여행", "식비", None, None, None, "지출", 9],
        ["공동", "이체", None, None, 5000, "수입", 5],
        ["공동", "다른 자산", None, None, 5000, "이체입금", 5],
    ):
        account, category, subcategory, memo, krw, kind, original = values
        date = day.replace(hour=9) if kind == "이체입금" else day
        sheet.append([date, account, category, subcategory, memo, krw, kind,
                      "LOCAL_ONLY_EXTRA", original, "USD", 9876543])
    sheet.append([day.replace(day=11), "공동", "여행", None, None, 5000, "이체입금", None, 5, "USD", 9876543])
    for krw, outbound, inbound, currency_from, currency_to in (
        (6300, 4.75, 4.75, "USD", "EUR"), (6400, 4.75, 4.25, "USD", "USD"),
        (6500, 4.75, None, "USD", "USD"), (6600, 4.75, 4.75, "USD", None),
        (6700, 4.75, 4.75, "ZZZ", "ZZZ"),
        (6800, "9007199254740992", "9007199254740993", "USD", "USD"),
        (6900, "9007199254740993", "9007199254740993", "USD", "USD"),
    ):
        sheet.append([day, "여행", "저축", None, None, krw, "이체출금", None, outbound, currency_from, None])
        sheet.append([day, "저축", "여행", None, None, krw, "이체입금", None, inbound, currency_to, None])
    sheet.append([day, "여행", "저축", None, None, 7000, "이체출금", None, 5, "USD", None])
    sheet.append([day, "저축", "여행", None, None, 7000, "이체입금", None, 5, "USD", None])
    sheet.append([day, "저축", "여행", None, "=1+1", 7000, "이체입금", None, 5, "USD", None])
    content = workbook_bytes(book)
    requests = []
    page.on("request", lambda request: requests.append(request))
    file = {
        "name": "LOCAL_ONLY_REALBYTE.xlsx", "mimeType": XLSX_MIME, "buffer": content,
    }
    page.locator("#preview-form input").set_input_files(file)
    page.get_by_role("button", name="미리보기", exact=True).click()
    rows = page.locator("#preview-rows tr")
    expect(rows).to_have_count(34)
    expect(page.locator("#preview-totals")).to_contain_text("내용이 메모로, KRW가 원화 금액으로")
    expect(page.locator("#preview-totals")).to_contain_text("추가입력·원래 금액·화폐·잔액은 브라우저에서만")
    expect(rows.first).to_contain_text("2025-05-10")
    expect(rows.first).to_contain_text("식비 > 간식")
    expect(rows.first).to_contain_text("12,500원")
    expect(rows.nth(2)).to_contain_text("입금 5행과 연결")
    expect(rows.nth(3)).to_contain_text("출금 4행에 포함")
    for number in (*range(5, 16), *range(17, 36)):
        expect(page.get_by_label(f"{number}행 가져오기", exact=True)).to_be_disabled()
    expect(page.get_by_label("16행 가져오기", exact=True)).to_be_enabled()
    expect(page.get_by_label("거래 종류 읽기")).to_be_disabled()
    for label, column in (("자산·결제수단", "자산"), ("금액(원)", "KRW"), ("소분류", "소분류"), ("메모", "내용")):
        field = page.get_by_role("combobox", name=label, exact=True)
        expect(field).to_have_value(column)
        expect(field).to_be_disabled()
    expect(page.get_by_role("button", name="이 연결로 다시 보기")).to_be_hidden()

    forced = page.evaluate("""async ([bytes, mimeType]) => {
        const {readWorkbook, previewWorkbook} = await import("/tools/local-xlsx.js");
        const workbook = await readWorkbook(new File([Uint8Array.from(bytes)], "synthetic.xlsx", {type: mimeType}));
        const attempts = [
          {amount_krw: "금액", account: "추가입력", memo: "화폐", subcategory: "금액"},
          {memo: "", subcategory: ""},
        ];
        return Promise.all(attempts.map(async mapping => {
          const preview = await previewWorkbook(workbook, mapping, "positive-income");
          return preview.rows.slice(0, 2).map(({kind, account, amount_krw, memo, category}) =>
            [kind, account, amount_krw, memo, category]);
        }));
    }""", [list(content), XLSX_MIME])
    assert forced == [[
        ["expense", "여행", 12500, "간식 구매", "식비 > 간식"],
        ["income", "여행", 10400, "추가 수입", "급여"],
    ]] * 2, forced
    for number in (2, 3, 4):
        page.get_by_label(f"{number}행 가져오기", exact=True).check()
    expect(page.locator("#selection-summary")).to_contain_text("수입 10,400원 · 순지출 12,500원 · 이체 4,200원")
    assert not requests, [(request.method, request.url) for request in requests]
    submit_exchange(page)
    expect(page.locator("#import-batches")).to_contain_text("2025-05-10")
    posted = [request for request in requests if request.method == "POST"]
    assert [request.url.split("/api/")[-1] for request in posted] == ["exchange/preview", "exchange/commit"], posted
    assert posted[0].post_data_json["rows"] == [
        {"row": 2, "transaction_date": "2025-05-10", "kind": "expense", "account": "여행",
         "counter_account": "", "category": "식비 > 간식", "amount_krw": 12500, "memo": "간식 구매"},
        {"row": 3, "transaction_date": "2025-05-10", "kind": "income", "account": "여행",
         "counter_account": "", "category": "급여", "amount_krw": 10400, "memo": "추가 수입"},
        {"row": 4, "transaction_date": "2025-05-10", "kind": "transfer", "account": "여행",
         "counter_account": "저축", "category": "이체", "amount_krw": 4200, "memo": "공동 통장으로 이동"},
    ]
    assert all(private not in posted[0].post_data for private in ("LOCAL_ONLY", "9876543", "8.75", "USD"))

    entries_url = base + "/api/entries?month=2025-05"
    saved = next(row for row in page.request.get(entries_url).json() if row["memo"] == "간식 구매")
    corrected = page.request.patch(base + "/api/entries/" + saved["id"],
                                   headers={"If-Match": f'"{saved["revision"]}"'},
                                   data={"transaction_date": "2025-05-12", "amount_krw": 12000,
                                         "account": "현금", "memo": "영수증 정정"})
    assert corrected.ok, corrected.text()
    with page.context.browser.new_context() as device:
        login = device.request.post(base + "/api/auth/login",
                                    data={"email": "statement@example.com", "password": "Test-only-password"})
        assert login.ok, login.text()
        second = device.new_page()
        second.goto(base + "/tools/#exchange")
        second.locator("#preview-form input").set_input_files(file)
        second.get_by_role("button", name="미리보기", exact=True).click()
        expense = second.get_by_label("2행 가져오기", exact=True)
        expense.check()
        with second.expect_request("**/api/exchange/preview") as sent:
            submit_exchange(second)
        expect(expense).to_have_attribute("data-status", "overlap")
        expect(expense).not_to_be_checked()
        expect(second.locator("#commit-import")).to_be_disabled()
        assert sent.value.post_data_json["rows"] == posted[0].post_data_json["rows"][:1]
        assert all(private not in sent.value.post_data for private in ("LOCAL_ONLY", "9876543", "8.75", "USD"))
    entries = page.request.get(entries_url).json()
    assert len(entries) == 3 and any(row["memo"] == "영수증 정정" for row in entries), entries

    # A similar workbook with duplicate asset headers still requires unique titles.
    sheet["A1"] = "날짜"
    assert "error" in local_workbook_probe(page, workbook_bytes(book))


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
            verify_realbyte_export(page, base)
            desktop = browser.new_page(viewport={"width": 1280, "height": 900}, storage_state=page.context.storage_state())
            desktop.on("pageerror", lambda error: errors.append(str(error)))
            verify_desktop_reconciliation(desktop, base)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "Money Manager export, signed Excel, category columns, local date range and transfer legs")
