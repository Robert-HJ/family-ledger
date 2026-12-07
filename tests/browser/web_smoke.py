"""Run the Korean web UI against a disposable local service using real Chromium."""

import os
from csv import DictReader
import json
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
from urllib.parse import urljoin
from zoneinfo import ZoneInfo
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook
from openpyxl.utils.datetime import CALENDAR_MAC_1904
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def register(page, name, email, invite=None):
    page.locator("#auth-switch").click()
    page.get_by_label("이메일", exact=True).fill(email)
    page.get_by_label("비밀번호", exact=True).fill("Test-only-password")
    page.get_by_label("내 이름").fill(name)
    if invite:
        page.locator("#join-type").select_option("invite")
        page.get_by_label("초대 코드", exact=True).fill(invite)
    else:
        page.get_by_label("가족 장부 이름").fill("예시 가족")
    page.locator("#auth-submit").click()
    expect(page.locator("#house-title")).to_have_text("예시 가족")


def record(page, kind, amount, category, account, *, counter=None, memo=""):
    page.get_by_role("button", name="거래 입력").click()
    page.locator("#entry-kind").select_option(kind)
    page.locator("#entry-amount").fill(str(amount))
    if category:
        page.locator("#entry-category").fill(category)
    page.locator("#entry-account").fill(account)
    if counter:
        page.locator("#entry-counter").fill(counter)
    page.locator("#entry-memo").fill(memo)
    page.locator("#save-entry").click()
    expect(page.locator("#entry-dialog")).not_to_be_visible()


def tools_tab(page, name):
    page.locator("#tabs").get_by_role("link", name=name, exact=True).click()


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
LEGACY_FIXTURE_SOURCE = "16064f3edb934cae7bb0a47435cdc7188a2f29f17fed7825d5c58de6ec276406"


def workbook_bytes(book):
    data = BytesIO()
    book.save(data)
    book.close()
    return data.getvalue()


def local_workbook_probe(page, content):
    return page.evaluate("""
      async ([bytes, fileType]) => {
        const {readWorkbook, previewWorkbook} = await import("/tools/local-xlsx.js");
        try {
          const file = new File([Uint8Array.from(bytes)], "synthetic.xlsx", {type: fileType});
          const preview = await previewWorkbook(await readWorkbook(file));
          return {source: preview.legacySource, dates: preview.rows.map(row => row.transaction_date)};
        } catch (error) {
          return {error: error.message};
        }
      }
    """, [list(content), XLSX_MIME])


def verify_spreadsheet_calendar(page, phone):
    fixture = (ROOT / "fixtures" / "household-example.xlsx").read_bytes()
    old = local_workbook_probe(page, fixture)
    assert old["source"] == LEGACY_FIXTURE_SOURCE, old
    assert local_workbook_probe(phone, fixture) == old
    for iso_dates in (False, True):
        book = Workbook(iso_dates=iso_dates)
        book.epoch = CALENDAR_MAC_1904
        sheet = book.active
        sheet.append(["날짜", "구분", "자산", "분류", "금액"])
        sheet.append([datetime(2025, 3, 1, 23, 30), "지출", "현금", "식비", 1])
        sheet.append(["2025/03/02", "지출", "현금", "식비", 2])
        sheet.append(["2025.03.03", "지출", "현금", "식비", 3])
        sample = workbook_bytes(book)
        parsed = local_workbook_probe(page, sample)
        assert parsed["dates"] == ["2025-03-01", "2025-03-02", "2025-03-03"], parsed
        assert local_workbook_probe(phone, sample) == parsed
    book = Workbook()
    book.active.cell(1, 65, "한도 초과")
    assert "64열" in local_workbook_probe(page, workbook_bytes(book))["error"]
    bomb = BytesIO()
    with ZipFile(bomb, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("over-limit.xml", b"x" * (16 * 1024 * 1024 + 1))
    assert "압축 해제" in local_workbook_probe(page, bomb.getvalue())["error"]


def exchange_workbook(hidden_amount, hidden_note):
    book = Workbook()
    intro = book.active
    intro.title = "LOCAL_ONLY_OTHER_TAB"
    intro.append(["LOCAL_ONLY_OTHER_CELL"])
    sheet = book.create_sheet("LOCAL_ONLY_SELECTED_TAB")
    sheet.append(["거래일", "구분", "자산", "분류", "지출원", "메모", "LOCAL_ONLY_COLUMN"])
    sheet.append([datetime(2025, 1, 1, 21), "지출", "카드", "식비", 2000, "LOCAL_ONLY_UNMAPPED", "LOCAL_ONLY_AUX"])
    sheet.append(["2025/01/02", "지출", "카드", "식비", hidden_amount, hidden_note, "LOCAL_ONLY_OTHER_AUX"])
    sheet.append(["2025.01.03", "지출", "카드", "식비", "=1+1", "LOCAL_ONLY_FORMULA", None])
    return workbook_bytes(book)


def open_exchange_workbook(page, data):
    file_picker = page.get_by_label("엑셀 파일")
    expect(file_picker).to_be_visible()
    expect(file_picker).to_be_enabled()
    file_picker.set_input_files({
        "name": "LOCAL_ONLY_ORIGINAL.xlsx", "mimeType": XLSX_MIME, "buffer": data,
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    try:
        expect(page.locator("#preview")).to_be_visible()
    except AssertionError as error:
        notice = " ".join(page.locator("#notice").all_text_contents()).strip()
        raise AssertionError(f"Workbook preview did not open. App notice: {notice or '(empty)'}") from error
    page.get_by_role("combobox", name="시트", exact=True).select_option("LOCAL_ONLY_SELECTED_TAB")
    amount = page.get_by_role("combobox", name="금액(원)", exact=True)
    expect(amount.locator("option", has_text="지출원")).to_have_count(1)
    amount.select_option("지출원")
    page.get_by_role("combobox", name="메모", exact=True).select_option("")
    page.get_by_role("button", name="이 연결로 다시 보기").click()
    rows = page.locator("#preview-rows tr")
    expect(rows).to_have_count(3)
    expect(rows.nth(0)).to_contain_text("2025-01-01")
    expect(rows.nth(1)).to_contain_text("2025-01-02")
    expect(rows.nth(2)).to_contain_text("수식")
    return rows


def submit_exchange(page, *, confirm=True):
    page.once("dialog", lambda dialog: dialog.accept() if confirm else dialog.dismiss())
    page.locator("#commit-import").click()


def verify_exchange(page, phone):
    verify_spreadsheet_calendar(page, phone)
    expect(page.locator("#import-history-refresh")).to_be_enabled()
    expect(page.get_by_label("엑셀 파일")).to_have_accessible_description(re.compile(
        r"자산별로 가장 오래된 거래 직전의 잔액.*현재 잔액.*거래가 중복 반영"
    ))
    requests = []
    def observe_request(request):
        requests.append(request)

    page.on("request", observe_request)
    original = exchange_workbook(3000, "LOCAL_ONLY_UNSELECTED_A")
    different_hidden = exchange_workbook(9876, "LOCAL_ONLY_UNSELECTED_B")
    rows = open_exchange_workbook(page, original)
    assert not requests, [(req.method, req.url) for req in requests]
    expect(page.get_by_role("group", name="가져올 기간")).to_have_accessible_description(re.compile(
        r"더 오래된 거래.*새로운 첫 거래 직전.*기초잔액"
    ))
    page.locator("#select-ready").click()
    rows.nth(1).get_by_role("checkbox").press("Space")
    expect(page.locator("#selection-summary")).to_contain_text("순지출 2,000원")
    confirmations = []

    def decline_import(dialog):
        confirmations.append(dialog.message)
        dialog.dismiss()

    page.once("dialog", decline_import)
    page.locator("#commit-import").click()
    assert len(confirmations) == 1 and re.search(
        r"더 오래된 거래.*새로운 첫 거래 직전.*기초잔액", confirmations[0]
    ), confirmations
    expect(page.locator("#preview")).to_be_visible()
    assert not requests, [(req.method, req.url) for req in requests]
    submit_exchange(page)
    expect(page.locator("#import-result")).to_contain_text("1건")
    posted = [req for req in requests if req.method == "POST"]
    assert [req.url.split("/api/")[-1] for req in posted] == ["exchange/preview", "exchange/commit"]
    first = posted[0].post_data
    body = json.loads(first)
    assert set(body) == {"source", "rows"}, body
    assert body["rows"] == [{"row": 2, "transaction_date": "2025-01-01", "kind": "expense", "account": "카드",
                             "counter_account": "", "category": "식비", "amount_krw": 2000, "memo": ""}], body
    assert "LOCAL_ONLY" not in first and posted[0].post_data_buffer != original, first
    assert base_summary(page) == 2000
    for label, suffix in (("엑셀 다운로드", ".xlsx"), ("CSV 다운로드", ".csv")):
        with page.expect_download() as download:
            page.get_by_role("button", name=label).click()
        assert download.value.suggested_filename == "family-ledger" + suffix
        if suffix == ".csv":
            with download.value.path().open(encoding="utf-8-sig", newline="") as csv:
                exported = [row for row in DictReader(csv) if row["날짜"].startswith("2025-01-")]
            assert [(row["날짜"], row["금액(원)"], row["메모"]) for row in exported] == [
                ("2025-01-01", "2000", ""),
            ]

    requests.clear()
    rows = open_exchange_workbook(page, different_hidden)
    assert not [request for request in requests if request.method != "GET"]
    rows.nth(0).get_by_role("checkbox").check()
    submit_exchange(page)
    expect(rows.nth(0)).to_contain_text("가져온 거래")
    posted = [req for req in requests if req.method == "POST"]
    assert len(posted) == 1 and posted[0].post_data == first, [(req.url, req.post_data) for req in posted]
    assert base_summary(page) == 2000

    separate = page.get_by_role("button", name="별개 거래로 가져오기", exact=True)
    page.once("dialog", lambda dialog: dialog.dismiss())
    separate.click()
    expect(rows.nth(0).get_by_role("checkbox")).to_be_disabled()
    page.once("dialog", lambda dialog: dialog.accept())
    separate.click()
    overlap = rows.nth(0).get_by_role("checkbox")
    expect(overlap).not_to_be_checked()
    overlap.press("Space")
    submit_exchange(page)
    expect(page.locator("#preview")).to_be_hidden()
    alternate = [req for req in requests if req.url.endswith("/api/exchange/preview")][-1].post_data_json
    assert alternate["separate"] is True and alternate["source"] != body["source"], alternate
    assert alternate["rows"] == body["rows"]
    assert base_summary(page) == 4000

    page.reload()
    rows = open_exchange_workbook(page, different_hidden)
    page.locator("#select-ready").click()
    submit_exchange(page)
    expect(rows.nth(0)).to_contain_text("가져온 거래")
    expect(rows.nth(0).get_by_role("checkbox")).to_be_disabled()
    expect(rows.nth(1).get_by_role("checkbox")).to_be_checked()
    assert base_summary(page) == 4000
    submit_exchange(page)
    expect(page.locator("#preview")).to_be_hidden()
    assert base_summary(page) == 13876

    page.reload()
    rows = open_exchange_workbook(page, original)
    page.locator("#select-ready").click()
    submit_exchange(page)
    expect(rows.nth(0)).to_contain_text("가져온 거래")
    expect(rows.nth(0).get_by_role("checkbox")).to_be_disabled()
    expect(rows.nth(1).get_by_role("checkbox")).to_be_checked()
    assert base_summary(page) == 13876
    submit_exchange(page)
    expect(page.locator("#preview")).to_be_hidden()
    assert base_summary(page) == 16876

    phone.goto(page.url)
    phone_rows = open_exchange_workbook(phone, exchange_workbook(4321, "LOCAL_ONLY_UNSELECTED_C"))
    phone.locator("#select-ready").click()
    submit_exchange(phone)
    expect(phone_rows.nth(0)).to_contain_text("중복 가능성")
    expect(phone_rows.nth(0).get_by_role("checkbox")).not_to_be_checked()
    expect(phone_rows.nth(1).get_by_role("checkbox")).to_be_checked()
    assert base_summary(phone) == 16876
    phone.get_by_role("link", name="가계부").click()

    assert all(request.url.startswith(page.url.split("/tools/")[0] + "/") for request in requests)
    page.remove_listener("request", observe_request)
    page.get_by_role("link", name="가계부").click()
    page.locator("#tools-nav").click()
    expect(page.locator("#import-result")).to_contain_text("1건을 가져왔습니다")
    page.once("dialog", lambda confirm: confirm.accept())
    page.get_by_role("button", name="가져오기 되돌리기").first.click()
    expect(page.locator("#import-result")).to_contain_text("1건을 되돌렸습니다")
    assert base_summary(page) == 13876


def base_summary(page):
    return page.request.get(urljoin(page.url, "/api/summary?month=2025-01")).json()["net_expense_krw"]


def verify_planning(page, phone):
    tools_tab(page, "분류")
    expect(page.locator("#category-list")).to_contain_text("식비")
    page.locator("#category-form").get_by_label("이름").fill("정원")
    page.get_by_role("button", name="분류 추가").click()
    category = page.locator("#category-list .item").filter(has_text="정원")
    expect(category).to_be_visible()
    page.once("dialog", lambda confirm: confirm.accept())
    category.get_by_role("button", name="보관", exact=True).click()
    category.get_by_role("button", name="복원", exact=True).click()
    expect(category.get_by_role("button", name="보관", exact=True)).to_be_visible()

    tools_tab(page, "예산")
    page.locator("#budget-form").get_by_label("한도(원)").fill("60000")
    page.get_by_role("button", name="예산 저장").click()
    expect(page.locator("#budget-list")).to_contain_text("사용 30,000원")
    expect(page.locator("#budget-list")).to_contain_text("남음 30,000원")

    tools_tab(page, "반복·할부")
    schedule = page.locator("#schedule-form")
    schedule.get_by_label("일정 이름").fill("가상 할부")
    schedule.get_by_label("방식").select_option("installment")
    schedule.get_by_label("처음 기록할 날짜").fill(datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-01"))
    schedule.get_by_label("횟수").fill("2")
    schedule.get_by_label("총금액(원)").fill("501")
    schedule.get_by_label("분류", exact=True).fill("생활용품")
    schedule.get_by_label("결제수단·출금 자산").fill("카드")
    schedule.get_by_role("button", name="일정 저장").click()
    upcoming = page.locator("#schedule-list .item").filter(has_text="가상 할부")
    expect(upcoming).to_contain_text("251원")
    page.once("dialog", lambda confirm: confirm.accept())
    upcoming.get_by_role("button", name="도래한 거래 기록").click()
    expect(upcoming).to_contain_text("250원")
    expect(upcoming.get_by_role("button", name="도래한 거래 기록")).to_have_count(0)

    tools_tab(page, "자주 쓰는 거래")
    preset = page.locator("#preset-form")
    preset.get_by_label("이름").fill("간식 즐겨찾기")
    preset.get_by_label("금액(원)").fill("1500")
    preset.get_by_label("분류", exact=True).fill("정원")
    preset.get_by_label("결제수단·출금 자산").fill("현금")
    preset.get_by_role("button", name="항목 저장").click()
    page.get_by_role("link", name="이 거래 입력").click()
    expect(page.locator("#entry-dialog")).to_be_visible()
    expect(page.locator("#entry-amount")).to_have_value("1500")
    expect(page.locator("#entry-category")).to_have_value("정원")
    page.keyboard.press("Escape")
    expect(page.locator("#out-total")).to_have_text("30,251원")

    phone.locator("#tools-nav").click()
    tools_tab(phone, "예산")
    expect(phone.locator("#budget-list")).to_contain_text("남음 29,749원")
    expect(phone.locator("#budget-form")).not_to_be_visible()
    tools_tab(phone, "반복·할부")
    expect(phone.locator("#schedule-list")).to_contain_text("가상 할부")
    expect(phone.locator("#schedule-list").get_by_role("button")).to_have_count(0)
    assert phone.evaluate("document.documentElement.scrollWidth === window.innerWidth")


def verify_accounts(page, phone):
    tools_tab(phone, "계정·가족")
    expect(phone.locator("#members-list")).to_contain_text("둘째")
    expect(phone.get_by_role("button", name="접근 해제")).to_have_count(0)
    phone.locator("#code-form").get_by_label("현재 비밀번호").fill("Test-only-password")
    phone.get_by_role("button", name="복구 코드 발급").click()
    expect(phone.locator("#new-code")).not_to_be_empty()
    code = phone.locator("#new-code").inner_text()
    phone.get_by_role("link", name="가계부").click()
    phone.locator("#logout").click()
    phone.get_by_role("link", name="비밀번호 복구").click()
    phone.get_by_label("이메일", exact=True).fill("two@example.com")
    phone.get_by_label("복구 코드", exact=True).fill(code)
    phone.get_by_label("새 비밀번호").fill("Reset-test-password")
    phone.get_by_role("button", name="비밀번호 재설정").click()
    expect(phone.locator("#notice")).to_contain_text("비밀번호를 재설정했습니다")
    phone.get_by_role("link", name="가계부").click()
    phone.get_by_label("이메일", exact=True).fill("two@example.com")
    phone.get_by_label("비밀번호", exact=True).fill("Reset-test-password")
    phone.locator("#auth-submit").click()
    expect(phone.locator("#house-title")).to_have_text("예시 가족")

    page.locator("#tools-nav").click()
    tools_tab(page, "계정·가족")
    member = page.locator("#members-list .item").filter(has_text="둘째")
    page.once("dialog", lambda confirm: confirm.accept())
    member.get_by_role("button", name="접근 해제").click()
    expect(member).to_have_count(0)
    phone.reload()
    expect(phone.locator("#auth-submit")).to_be_visible()


def verify_opening_balance_guidance(page, base):
    page.goto(base + "/assets/")
    page.get_by_role("button", name="자산 추가").click()
    page.get_by_label("자산 종류").select_option("bank")
    opening = page.get_by_label("기초잔액 (원)")
    expect(opening).to_be_visible()
    expect(opening).to_have_accessible_description(re.compile(
        r"이 자산의 가장 오래된 거래 직전의 잔액.*현재 잔액.*거래가 중복 반영.*더 오래된 거래.*기초잔액"
    ))
    page.get_by_role("button", name="취소").click()


def seed_category_detail(page, base):
    def add(client_id, date, kind, amount, **details):
        response = page.request.post(base + "/api/entries", data={
            "client_id": client_id, "transaction_date": date, "kind": kind, "amount_krw": amount, **details,
        })
        assert response.status == 201, response.text()
        return response.json()["id"]

    purchase = add("month-end-purchase", "2025-11-29", "expense", 35000,
                   category="식비", account="생활비 카드", memo="장보기")
    add("month-end-second", "2025-11-30", "expense", 28000,
        category="식비", account="생활비 카드", memo="마트")
    add("month-end-other-account", "2025-11-30", "expense", 7000,
        category="식비", account="현금", memo="생활비 카드 대신 현금")
    add("month-end-refund", "2025-11-30", "refund", 3000, original_entry_id=purchase, memo="당월 부분 환불")
    add("month-end-other-category", "2025-11-30", "expense", 5000,
        category="교통", account="생활비 카드", memo="택시")
    add("month-end-card-payment", "2025-11-30", "card_payment", 63000,
        account="생활비 통장", counter_account="생활비 카드")
    add("month-end-later-refund", "2025-12-02", "refund", 10000, original_entry_id=purchase, memo="익월 부분 환불")


def verify_category_detail(page, phone, base):
    seed_category_detail(page, base)
    for client, activate in ((page, "click"), (phone, "tap")):
        client.locator("#month").fill("2025-11")
        expect(client.locator("#out-total")).to_have_text("72,000원")
        expect(client.locator("#transfer-total")).to_have_text("63,000원")
        getattr(client.get_by_role("button", name="분류별", exact=True), activate)()
        getattr(client.get_by_role("button", name="식비 67,000원"), activate)()
        entries = client.locator("#entry-list .entry-row")
        subtotal = client.locator("#category-subtotal")
        account = client.get_by_role("combobox", name="결제수단", exact=True)
        expect(account).to_be_focused()
        expect(account).to_have_value("")
        expect(subtotal).to_have_text("67,000원")
        expect(entries).to_have_count(4)
        account.select_option("생활비 카드")
        expect(subtotal).to_have_text("60,000원")
        expect(entries).to_have_count(3)
        expect(entries.filter(has_text="당월 부분 환불")).to_be_visible()
        expect(entries.filter(has_text="생활비 카드 대신 현금")).to_have_count(0)
        client.get_by_role("searchbox", name="거래 검색").fill("마트")
        expect(subtotal).to_have_text("28,000원")
        expect(entries).to_have_count(1)
        client.get_by_role("searchbox", name="거래 검색").fill("없는 기록")
        expect(subtotal).to_have_text("0원")
        expect(entries).to_have_count(0)
        client.get_by_role("searchbox", name="거래 검색").clear()
        account.select_option("현금")
        expect(subtotal).to_have_text("7,000원")
        expect(entries).to_have_count(1)
        assert client.evaluate("document.documentElement.scrollWidth === window.innerWidth")

        client.locator("#next-month").click()
        expect(client.locator("#period")).to_have_text("2025년 12월")
        expect(client.locator("#out-total")).to_have_text("-10,000원")
        expect(account).not_to_be_visible()
        getattr(client.get_by_role("button", name="분류별", exact=True), activate)()
        getattr(client.get_by_role("button", name="식비 -10,000원"), activate)()
        expect(account).to_have_value("")
        expect(account.locator("option")).to_have_text(["모든 결제수단", "생활비 카드"])
        account.select_option("생활비 카드")
        expect(subtotal).to_have_text("-10,000원")
        expect(entries).to_have_count(1)
        expect(entries.first).to_contain_text("익월 부분 환불")
        client.locator("#clear-date").click()
        expect(account).not_to_be_visible()
        client.locator("#current-month").click()
        expect(client.locator("#out-total")).to_have_text("30,000원")


def verify(base):
    with sync_playwright() as playwright:
        config = {"headless": True}
        if chromium := (os.environ.get("CHROMIUM") or shutil.which("chromium")):
            config["executable_path"] = chromium
        browser = playwright.chromium.launch(**config)
        try:
            main = browser.new_context(viewport={"width": 1200, "height": 850}, locale="en-US", timezone_id="America/Los_Angeles")
            page = main.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base)
            register(page, "첫째", "one@example.com")
            page.get_by_role("button", name="테마", exact=True).click()
            page.get_by_role("button", name="폴리오").press("Enter")
            expect(page.locator("html")).to_have_attribute("data-theme", "folio")
            expect(page.get_by_role("button", name="테마", exact=True)).to_be_focused()
            page.reload()
            expect(page.locator("html")).to_have_attribute("data-theme", "folio")
            record(page, "expense", 35000, "식비", "생활비 카드", memo="장보기")
            expect(page.locator("#out-total")).to_have_text("35,000원")
            record(page, "transfer", 100000, None, "생활비", counter="저축")
            daily_spending = page.locator('#spending-bars [data-sign="positive"]')
            expect(daily_spending).to_have_count(1)
            expect(daily_spending).to_have_attribute("title", re.compile(r"일 순지출 35,000원$"))
            expect(page.locator('#spending-bars [data-sign="negative"]')).to_have_count(0)
            page.locator("#chart-calendar").press("Enter")
            expect(page.locator('[data-view="calendar"]')).to_be_focused()
            expect(page.get_by_role("button", name=re.compile("순지출 35,000원"))).to_have_count(1)
            page.locator('[data-view="list"]').click()
            page.get_by_role("searchbox", name="거래 검색").fill("35,000원")
            expect(page.locator("#filter-count")).to_have_text("거래 1건")
            expect(page.locator("#entry-list .entry-row")).to_contain_text("장보기")
            page.get_by_role("button", name="필터 지우기").click()
            expect(page.locator("#entry-list .entry-row")).to_have_count(2)
            expect(page.locator("#transfer-total")).to_have_text("100,000원")
            expect(page.locator("#out-total")).to_have_text("35,000원")
            page.locator("#members-nav").click()
            page.locator("#create-invite").click()
            expect(page.locator("#invite-code")).to_be_visible()
            token = page.locator("#invite-code").input_value()

            mobile = browser.new_context(viewport={"width": 375, "height": 812}, is_mobile=True,
                                         has_touch=True, locale="ko-KR", timezone_id="Asia/Seoul")
            phone = mobile.new_page()
            phone.on("pageerror", lambda error: errors.append(str(error)))
            phone.goto(base)
            register(phone, "둘째", "two@example.com", invite=token)
            expect(phone.locator("#out-total")).to_have_text("35,000원")
            expect(phone.locator(".edit")).to_have_count(0)
            assert phone.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            record(phone, "expense", 5000, "교통", "현금", memo="버스")
            expect(phone.locator("#out-total")).to_have_text("40,000원")
            phone.locator('[data-view="category"]').click()
            phone.locator(".category-row").filter(has_text="교통").click()
            expect(phone.locator(".entry-row")).to_have_count(1)
            expect(phone.locator(".entry-row")).to_contain_text("버스")
            phone.locator("#clear-date").click()
            phone.locator('[data-view="calendar"]').click()
            empty_day = phone.locator('.day-button').filter(has_not=phone.locator('small')).first
            selected_date = empty_day.locator("time").get_attribute("datetime")
            empty_day.click()
            expect(phone.locator('[data-view="calendar"]')).to_have_attribute("aria-pressed", "true")
            expect(phone.locator(".day-button[aria-pressed=true] time")).to_have_attribute("datetime", selected_date)
            phone.locator("#new-entry").click()
            expect(phone.locator("#entry-date")).to_have_value(selected_date)
            expect(phone.locator("#entry-kind")).to_have_value("expense")
            expect(phone.locator("#entry-amount")).to_be_focused()
            phone.locator("#close-dialog").click()
            phone.locator(".day-button").filter(has=phone.locator("small")).click()
            expect(phone.locator(".entry-row")).to_have_count(3)
            assert phone.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            phone.locator("#next-month").click()
            expect(phone.locator("#out-total")).to_have_text("0원")
            phone.locator("#current-month").click()
            expect(phone.locator("#out-total")).to_have_text("40,000원")

            page.locator("#ledger-nav").click()
            expect(page.locator("#out-total")).to_have_text("40,000원")
            page.get_by_role("button", name="장보기 수정").press("Enter")
            expect(page.locator("#entry-dialog")).to_be_visible()
            page.locator("#entry-amount").fill("30000")
            page.locator("#save-entry").click()
            expect(page.locator("#out-total")).to_have_text("35,000원")
            phone.locator("#refresh").click()
            expect(phone.locator("#out-total")).to_have_text("35,000원")
            phone.locator('[data-view="list"]').click()
            expect(phone.get_by_role("button", name="장보기 수정")).to_have_count(0)
            expect(phone.locator(".entry-row").filter(has_text="장보기")).to_be_visible()
            phone.get_by_role("button", name="버스 수정").tap()
            phone.once("dialog", lambda confirm: confirm.accept())
            phone.locator("#delete-entry").click()
            expect(phone.locator("#out-total")).to_have_text("30,000원")
            phone.locator("#logout").click()
            expect(phone.locator("#auth-submit")).to_be_visible()
            phone.get_by_label("이메일", exact=True).fill("two@example.com")
            phone.get_by_label("비밀번호", exact=True).fill("Test-only-password")
            phone.locator("#auth-submit").click()
            expect(phone.locator("#out-total")).to_have_text("30,000원")
            verify_category_detail(page, phone, base)
            page.locator("#tools-nav").click()
            expect(page.get_by_role("heading", name="엑셀 가져오기", exact=True)).to_be_visible()
            verify_exchange(page, phone)
            verify_planning(page, phone)
            verify_accounts(page, phone)
            verify_opening_balance_guidance(page, base)
            assert not errors, errors
        finally:
            browser.close()


def main(verifier=verify, description="ledger, Excel, planning, family access and recovery"):
    with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        fd = listener.fileno()
        base = "http://127.0.0.1:" + str(listener.getsockname()[1])
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "ledger.server:app", "--fd", str(fd), "--log-level", "warning"],
            cwd=ROOT, pass_fds=(fd,), env={**os.environ, "LEDGER_DB": directory + "/test.sqlite3", "LEDGER_INSECURE_DEV": "1", "LEDGER_PUBLIC_ORIGIN": base},
        )
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("The test server exited.")
                try:
                    with urlopen(base + "/", timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)
            verifier(base)
            print(f"PASS: Chromium desktop and mobile with real API ({description})")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
