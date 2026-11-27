"""Reconcile three household members across Chromium, Swift LedgerCore and a temporary SQLite server.

Run from the repository root with Python test requirements, Chromium and swiftc installed.
Set SWIFTC to the compiler path if it is outside PATH.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from openpyxl import load_workbook
from playwright.sync_api import expect, sync_playwright

from web_smoke import ROOT, main, register, submit_exchange


OWNER = "groceries@example.test"
MEMBER = "transport@example.test"
OBSERVER = "observer@example.test"
OUTSIDER = "other-household@example.test"
MONTH, FOLLOWING_MONTH = "2025-11", "2025-12"
GROCERIES, TRANSPORT, TRANSFER, NEXT_MONTH = "가족 장보기", "가족 버스", "가족 저축", "다음 달 장보기"


def invite(owner):
    owner.locator("#members-nav").click()
    code = owner.locator("#invite-code")
    previous = code.input_value()
    owner.locator("#create-invite").click()
    expect(code).not_to_have_value(previous)
    return code.input_value()


def month(page, key):
    page.locator("#ledger-nav").click()
    page.locator("#month").fill(key)
    expect(page.locator("#month")).to_have_value(key)


def record(page, day, kind, amount, account, memo, *, category=None, destination=None):
    page.locator("#new-entry").click()
    page.locator("#entry-date").fill(day)
    page.locator("#entry-kind").select_option(kind)
    page.locator("#entry-amount").fill(str(amount))
    page.locator("#entry-account").fill(account)
    page.locator("#entry-memo").fill(memo)
    if category:
        page.locator("#entry-category").fill(category)
    if destination:
        page.locator("#entry-counter").fill(destination)
    page.locator("#save-entry").click()
    expect(page.locator("#entry-dialog")).not_to_be_visible()


def verify_imported_months(base, owner, observer, native):
    fixture = ROOT / "fixtures/household-example.xlsx"
    book = load_workbook(fixture, read_only=True, data_only=True)
    try:
        answers = list(book["월별정답"].values)[1:]
    finally:
        book.close()

    original_day, original_amount = "2026-11-03", 700
    original_month = original_day[:7]
    month(owner, original_month)
    record(owner, original_day, "expense", original_amount, "현금", "직접 기록한 간식", category="식비")
    owner.goto(base + "/tools/#exchange")
    owner.locator("#preview-form input").set_input_files(fixture)
    owner.get_by_role("button", name="미리보기", exact=True).click()
    owner.locator("#select-ready").click()
    expect(owner.locator("#selection-summary")).to_contain_text("거래 8건")
    submit_exchange(owner)
    batch = owner.locator("#import-batches").get_by_role("listitem").first
    expect(batch).to_contain_text("8건")

    def reconcile(key, count, income, expense, transfers):
        month(observer, key)
        expect(observer.locator("#in-total")).to_have_text(f"{income:,}원")
        expect(observer.locator("#out-total")).to_have_text(f"{expense:,}원")
        expect(observer.locator("#transfer-total")).to_have_text(f"{transfers:,}원")
        expect(observer.locator("#entry-list .entry-row")).to_have_count(count)
        displayed = native(OBSERVER, "month", key)
        assert (displayed["count"], displayed["income"], displayed["expense"], displayed["transfers"]) == (
            count, income, expense, transfers
        ), displayed
        assert len(displayed["transactions"]) == count
        return displayed

    for key, count, income, expense, transfers in answers:
        has_original = key == original_month
        displayed = reconcile(key, count + int(has_original), income,
                              expense + (original_amount if has_original else 0), transfers)
        observer.get_by_role("button", name="달력", exact=True).click()
        if has_original:
            purchases = [row for row in displayed["transactions"] if row["memo"] == "예시마트"]
            assert [row["amount"] for row in purchases] == [18500, 18500]
            day = "2026-11-05"
            day_label = "11월 5일 (목)"
            expected_amount, expected_count = 37000, 2
            assert displayed["days"]["2026-11-28"] == dict(count=1, income=0, expense=0, transfers=50000)
            observer.locator("#ledger-day-2026-11-28").click()
            expect(observer.locator("#entry-list .entry-row")).to_have_count(1)
            expect(observer.locator("#entry-list .card_payment .entry-value")).to_have_text("50,000원")
        else:
            day = "2026-12-02"
            day_label = "12월 2일 (수)"
            expected_amount, expected_count = -10000, 1
        assert displayed["days"][day] == dict(count=expected_count, income=0, expense=expected_amount, transfers=0)
        day_button = observer.locator("#ledger-day-" + day)
        expect(day_button).to_have_accessible_name(
            f"{day_label}, 거래 {expected_count}건, 순지출 {expected_amount:,}원"
        )
        kind = "expense" if expected_amount > 0 else "refund"
        expect(day_button.locator(f".{kind}")).to_have_text(f"{-expected_amount:+,}", use_inner_text=True)
        day_button.click()
        expect(observer.locator("#entry-list .entry-row")).to_have_count(expected_count)
        observer.get_by_role("button", name="일별", exact=True).click()

    owner.once("dialog", lambda dialog: dialog.accept())
    batch.get_by_role("button", name="가져오기 되돌리기").click()
    expect(batch).to_contain_text("되돌림")
    remaining = reconcile(original_month, 1, 0, original_amount, 0)
    assert [row["memo"] for row in remaining["transactions"]] == ["직접 기록한 간식"]
    assert set(remaining["days"]) == {original_day}
    assert reconcile("2026-12", 0, 0, 0, 0)["days"] == {}


def verify_three_member_flow(base, browser, swift_client):
    def native(email, *arguments):
        result = subprocess.run([swift_client, base, email, *arguments],
                                check=True, capture_output=True, text=True, timeout=30)
        return json.loads(result.stdout) if result.stdout else None

    def check_total(expected, count, transfers=0):
        observer.locator("#refresh").click()
        expect(observer.locator("#out-total")).to_have_text(f"{expected:,}원")
        expect(observer.locator("#transfer-total")).to_have_text(f"{transfers:,}원")
        expect(observer.locator("#entry-list .entry-row")).to_have_count(count)
        result = native(OBSERVER, "month", MONTH)
        assert (result["expense"], len(result["transactions"]), result["transfers"]) == (expected, count, transfers), result
        return result["transactions"]

    owner = browser.new_page()
    member = browser.new_page(viewport={"width": 390, "height": 842}, is_mobile=True, has_touch=True)
    observer = browser.new_page()
    outsider = browser.new_page()
    for page in (owner, member, observer, outsider):
        page.goto(base)
    register(owner, "첫째", OWNER)
    register(member, "둘째", MEMBER, invite=invite(owner))
    register(observer, "셋째", OBSERVER, invite=invite(owner))
    register(outsider, "다른 가구원", OUTSIDER)
    family = observer.request.get(base + "/api/members").json()
    assert {user["name"] for user in family} == {"첫째", "둘째", "셋째"}, family
    assert observer.request.get(base + "/api/me").json()["household_id"] != (
        outsider.request.get(base + "/api/me").json()["household_id"]
    )
    for page in (owner, member, observer, outsider):
        month(page, MONTH)

    native(OWNER, "expense", MONTH + "-20", "35000", "식비", "생활비 카드", GROCERIES)
    record(member, MONTH + "-21", "expense", 5000, "현금", TRANSPORT, category="교통")
    rows = check_total(40000, 2)
    assert {(row["memo"], row["author"], row["amount"]) for row in rows} == {
        (GROCERIES, "첫째", 35000), (TRANSPORT, "둘째", 5000),
    }, rows
    groceries = next(row for row in rows if row["memo"] == GROCERIES)
    assert (groceries["category"], groceries["account"]) == ("식비", "생활비 카드"), groceries
    grocery_id = groceries["id"]
    url = base + "/api/entries/" + grocery_id
    assert member.request.patch(url, data={"amount_krw": 1}).status == 403

    owner.locator("#refresh").click()
    owner.get_by_role("button", name=GROCERIES + " 수정", exact=True).click()
    owner.locator("#entry-memo").fill("영수증 확인")
    native(OWNER, "correct-amount", MONTH, grocery_id, "30000")
    with owner.expect_response(lambda response: response.url == url and response.request.method == "PATCH") as stale:
        owner.locator("#save-entry").click()
    assert stale.value.status == 412
    expect(owner.locator("#entry-conflict")).to_be_visible()
    expect(owner.locator("#entry-memo")).to_have_value("영수증 확인")
    owner.locator("#entry-dialog").press("Escape")
    expect(owner.locator("#entry-dialog")).to_be_hidden()
    owner.locator("#refresh").click()
    expect(owner.locator("#out-total")).to_have_text("35,000원")
    rows = check_total(35000, 2)
    assert any(row["id"] == grocery_id and row["amount"] == 30000 and row["memo"] == GROCERIES for row in rows), rows

    member.get_by_role("button", name=TRANSPORT + " 수정", exact=True).click()
    member.once("dialog", lambda dialog: dialog.accept())
    member.locator("#delete-entry").click()
    expect(member.locator("#out-total")).to_have_text("30,000원")
    check_total(30000, 1)

    record(owner, MONTH + "-30", "transfer", 100000, "생활비 통장", TRANSFER, destination="저축 통장")
    check_total(30000, 2, transfers=100000)
    assets = native(OBSERVER, "assets", MONTH + "-30")
    assert (assets["생활비 통장"], assets["저축 통장"]) == (-100000, 100000), assets

    native(OWNER, "expense", FOLLOWING_MONTH + "-01", "7000", "식비", "생활비 카드", NEXT_MONTH)
    check_total(30000, 2, transfers=100000)
    month(observer, FOLLOWING_MONTH)
    expect(observer.locator("#out-total")).to_have_text("7,000원")
    expect(observer.locator("#entry-list .entry-row")).to_have_count(1)
    following = native(OBSERVER, "month", FOLLOWING_MONTH)
    assert following["expense"] == 7000 and following["transfers"] == 0, following
    assert [row["date"] for row in following["transactions"]] == [FOLLOWING_MONTH + "-01"], following

    record(outsider, MONTH + "-18", "expense", 9000, "현금", "별도 가구 거래", category="식비")
    expect(outsider.locator("#out-total")).to_have_text("9,000원")
    outsider.get_by_role("searchbox", name="거래 검색").fill(GROCERIES)
    expect(outsider.locator("#entry-list .entry-row")).to_have_count(0)
    assert outsider.request.get(url).status == 404
    assert outsider.request.patch(url, data={"amount_krw": 1}).status == 404
    assert outsider.request.delete(url).status == 404
    export = outsider.request.get(base + "/api/exchange/export.csv")
    assert export.ok and "별도 가구 거래" in export.text() and GROCERIES not in export.text() and grocery_id not in export.text()
    unrelated = native(OUTSIDER, "month", MONTH)
    assert unrelated["expense"] == 9000, unrelated
    assert [row["memo"] for row in unrelated["transactions"]] == ["별도 가구 거래"], unrelated
    verify_imported_months(base, owner, observer, native)


def verify(base):
    with tempfile.TemporaryDirectory(prefix="three-member-swift-") as build:
        swift_client = str(Path(build) / "ledger-client")
        subprocess.run([
            os.environ.get("SWIFTC", "swiftc"), "-module-cache-path", build,
            str(ROOT / "ios/Core/LedgerAPI.swift"), str(ROOT / "ios/Core/LedgerModels.swift"),
            str(Path(__file__).with_name("ThreeMemberLedgerClient.swift")), "-o", swift_client,
        ], check=True, timeout=120)
        with sync_playwright() as playwright:
            options = {"headless": True}
            if chromium := os.environ.get("CHROMIUM") or shutil.which("chromium"):
                options["executable_path"] = chromium
            browser = playwright.chromium.launch(**options)
            try:
                verify_three_member_flow(base, browser, swift_client)
            finally:
                browser.close()


if __name__ == "__main__":
    main(verify, "three members, Swift and browser totals, Excel import and undo, month boundary and household isolation")
