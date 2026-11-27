"""Check that the monthly header, list and calendar use the same ledger rows."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from entry_details_smoke import return_to_tab
from web_smoke import main, register


def record(page, base, day, kind, amount, memo, **fields):
    response = page.request.post(base + "/api/entries", data={
        "client_id": memo, "transaction_date": day, "kind": kind,
        "amount_krw": amount, "category": "식비", "account": "생활비 통장",
        "memo": memo, **fields,
    })
    assert response.ok, response.text()
    return response.json()


def verify_concurrent_correction(base, owner, observer):
    month = "2025-02"
    entry = record(owner, base, month + "-17", "expense", 35000, "식료품")
    saved = False
    pending_summaries = []

    def return_snapshot(route):
        nonlocal saved
        snapshot = route.fetch()
        assert snapshot.ok and snapshot.json()[0]["amount_krw"] == 35000
        correction = owner.request.patch(
            base + "/api/entries/" + entry["id"],
            headers={"If-Match": f'"{entry["revision"]}"'},
            data={"amount_krw": 30000},
        )
        assert correction.ok, correction.text()
        saved = True
        route.fulfill(response=snapshot)
        for summary in pending_summaries:
            summary.continue_()

    def wait_for_correction(route):
        # If a separate summary request is made, let it see the newer data.
        if saved:
            route.continue_()
        else:
            pending_summaries.append(route)

    observer.route(f"**/api/entries?month={month}&category_paths=true", return_snapshot, times=1)
    observer.route(f"**/api/summary?month={month}", wait_for_correction, times=1)
    observer.get_by_label("조회할 달").fill(month)
    row = observer.get_by_role("button", name="식료품 보기")
    expect(row).to_contain_text("35,000원")
    expect(observer.locator("#out-total")).to_have_text("35,000원")

    observer.get_by_role("button", name="새로고침").press("Enter")
    expect(row).to_contain_text("30,000원")
    expect(observer.locator("#out-total")).to_have_text("30,000원")


def verify_full_month_totals(base, page):
    month = "2025-03"
    day = month + "-17"
    record(page, base, day, "expense", 9_000_000_000_000_000, "지출 하나")
    record(page, base, day, "expense", 3_000_000_000_000_009, "지출 둘")
    record(page, base, day, "refund", 2, "환불")
    record(page, base, day, "income", 9_000_000_000_000_000, "수입 하나", category="급여")
    record(page, base, day, "income", 4_000_000_000_000_001, "수입 둘", category="급여")
    record(page, base, day, "transfer", 9_000_000_000_000_000, "저축 이체", counter_account="저축 통장")
    record(page, base, month + "-18", "card_payment", 3_000_000_000_000_001, "카드 납부", counter_account="공동 카드")

    expense = "12,000,000,000,000,007원"
    income = "13,000,000,000,000,001원"
    transfers = "12,000,000,000,000,001원"
    page.get_by_label("조회할 달").fill(month)
    rows = page.locator("#entry-list .entry-row")
    expect(rows).to_have_count(7)
    page.get_by_label("거래 종류 선택").select_option("income")
    page.get_by_label("거래 검색").fill("수입 둘")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text("수입 둘")
    expect(page.locator("#out-total")).to_have_text(expense)
    expect(page.locator("#in-total")).to_have_text(income)
    expect(page.locator("#transfer-total")).to_have_text(transfers)

    page.get_by_role("button", name="달력", exact=True).press("Enter")
    date = page.get_by_role("button", name=f"3월 17일 (월), 거래 6건, 수입 {income}, 순지출 {expense}")
    date.press("Enter")
    expect(date).to_be_focused()
    expect(date).to_have_attribute("aria-pressed", "true")
    expect(date.locator(".income")).to_have_text("+" + income.removesuffix("원"), use_inner_text=True)
    expect(date.locator(".expense")).to_have_text("-" + expense.removesuffix("원"), use_inner_text=True)
    expect(rows).to_have_count(6)
    expect(page.locator("#transfer-total")).to_have_text(transfers)

    page.get_by_role("button", name="분류별", exact=True).press("Enter")
    page.get_by_role("button", name=f"식비 {expense}").press("Enter")
    expect(rows).to_have_count(3)
    expect(page.locator("#category-subtotal")).to_have_text(expense)
    expect(page.locator("#in-total")).to_have_text(income)
    expect(page.locator("#transfer-total")).to_have_text(transfers)


def verify_quiet_refresh(base, owner, observer):
    observer.get_by_role("button", name="달력", exact=True).press("Enter")
    date = observer.locator("#ledger-day-2025-02-17")
    date.press("Enter")
    expect(date).to_be_focused()
    record(owner, base, "2025-02-17", "refund", 15000, "장보기 환불")
    delayed = []
    entries = "**/api/entries?month=2025-02&category_paths=true"

    # Keep the response in flight until the currently displayed view is checked.
    observer.route(entries, lambda route: delayed.append(route), times=1)
    with observer.expect_request(entries):
        return_to_tab(observer)
    expect(date).to_be_focused()
    expect(observer.locator("#out-total")).to_have_text("30,000원")
    expect(observer.get_by_role("button", name="식료품 보기")).to_be_visible()
    with observer.expect_response(entries):
        delayed.pop().continue_()
    expect(observer.locator("#out-total")).to_have_text("15,000원")
    expect(observer.get_by_role("button", name="식료품 보기")).to_contain_text("30,000원")
    expect(observer.locator("#entry-list .refund")).to_contain_text("15,000원")
    expect(date).to_have_accessible_name("2월 17일 (월), 거래 2건, 순지출 15,000원")
    expect(date).to_have_attribute("aria-pressed", "true")
    expect(date).to_be_focused()


def verify_superseded_month(observer):
    delayed = []
    april = "/api/entries?month=2025-04&category_paths=true"
    observer.route("**" + april, lambda route: delayed.append(route), times=1)
    month = observer.get_by_label("조회할 달")
    with observer.expect_request("**" + april):
        month.fill("2025-04")
    month.fill("2025-02")
    expect(observer.locator("#out-total")).to_have_text("15,000원")
    with observer.expect_request_finished(lambda request: request.url.endswith(april)):
        delayed.pop().continue_()
    observer.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    expect(month).to_have_value("2025-02")
    expect(observer.locator("#out-total")).to_have_text("15,000원")
    date = observer.locator("#ledger-day-2025-02-17")
    expect(date).to_have_accessible_name("2월 17일 (월), 거래 2건, 순지출 15,000원")
    expect(date.locator(".expense")).to_have_text("-1.5만", use_inner_text=True)

    month.fill("2025-04")
    for figure in ("#out-total", "#in-total", "#transfer-total"):
        expect(observer.locator(figure)).to_have_text("0원")
    expect(observer.locator("#ledger-day-2025-04-17")).to_have_accessible_name("4월 17일 (목), 거래 없음")


def verify(base):
    with sync_playwright() as playwright:
        options = {"headless": True}
        if chromium := (os.environ.get("CHROMIUM") or shutil.which("chromium")):
            options["executable_path"] = chromium
        browser = playwright.chromium.launch(**options)
        try:
            owner = browser.new_page(locale="ko-KR")
            observer = browser.new_page(viewport={"width": 390, "height": 844}, locale="ko-KR")
            owner.goto(base)
            register(owner, "첫째", "snapshot-owner@example.test")
            owner.get_by_role("button", name="가족", exact=True).click()
            owner.get_by_role("button", name="초대 코드 만들기").click()
            invite = owner.get_by_label("새 가족 구성원에게 전달할 초대 코드")
            expect(invite).not_to_be_empty()
            observer.goto(base)
            register(observer, "둘째", "snapshot-observer@example.test", invite=invite.input_value())
            verify_concurrent_correction(base, owner, observer)
            verify_quiet_refresh(base, owner, observer)
            verify_superseded_month(observer)
            owner.get_by_role("button", name="장부", exact=True).press("Enter")
            verify_full_month_totals(base, owner)
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "consistent monthly snapshots, exact won totals and quiet calendar refresh")
