"""Verify category rollups and their transaction filters against real Chromium."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from web_smoke import main, register


MONTH = "2025-11"


def seed(page, base):
    def write(method, endpoint, payload):
        response = page.request.fetch(base + "/api/" + endpoint, method=method, data=payload)
        assert response.ok, response.text()
        return response.json()

    categories = page.request.get(base + "/api/categories").json()
    parent = next(item for item in categories if item["path"] == "식비" and item["kind"] == "expense")
    groceries = next(item for item in categories if item["path"] == "식비 > 장보기" and item["parent_id"] == parent["id"])

    def entry(key, kind, amount, **fields):
        return write("POST", "entries", {
            "client_id": key, "kind": kind, "transaction_date": MONTH + "-18", "amount_krw": amount, **fields,
        })

    entry("group-direct", "expense", 9000, category="식비", account="생활비 카드", memo="분류 직접 기록")
    purchase = entry("groceries-card", "expense", 35000, category="식비 > 장보기", account="생활비 카드", memo="마트")
    entry("groceries-cash", "expense", 4000, category="식비 > 장보기", account="현금", memo="시장 현금")
    entry("groceries-refund", "refund", 6000, original_entry_id=purchase["id"], memo="장보기 부분 환불")
    entry("dining", "expense", 7000, category="식비 > 외식", account="생활비 카드", memo="외식")
    entry("other-group", "expense", 5000, category="교통", account="생활비 카드", memo="버스")
    entry("unknown-path", "expense", 2000, category="식비 > 비등록", account="생활비 카드", memo="미등록 분류")
    entry("ignored-income", "income", 1000, category="식비 > 장보기", account="생활비 카드", memo="기타 수입")
    budget = write("PUT", "budgets", {"month": MONTH, "category": "식비", "amount_krw": 55000})
    assert budget["spent_krw"] == 49000 and budget["remaining_krw"] == 6000, budget
    return parent["id"], groceries["id"]


def open_report(page, base):
    page.goto(base)
    expect(page.locator("#house-title")).to_have_text("예시 가족")
    page.locator("#month").fill(MONTH)
    expect(page.locator("#out-total")).to_have_text("56,000원")
    page.get_by_role("button", name="분류별", exact=True).click()


def verify_report(page, base, activate, parent, child):
    open_report(page, base)
    parent_row = page.get_by_role("button", name=f"{parent} 49,000원", exact=True)
    groceries = page.get_by_role("button", name=f"{child} 33,000원", exact=True)
    expect(parent_row).to_be_visible()
    expect(groceries).to_be_visible()
    expect(page.get_by_role("button", name="외식 7,000원", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="식비 > 비등록 2,000원", exact=True)).to_be_visible()
    assert page.locator("#category-list progress").evaluate_all("(bars) => bars.map(bar => bar.value)") == [49000, 5000, 2000]
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")

    getattr(parent_row, activate)()
    entries = page.locator("#entry-list .entry-row")
    subtotal = page.locator("#category-subtotal")
    account = page.get_by_role("combobox", name="결제수단", exact=True)
    expect(subtotal).to_have_text("49,000원")
    expect(entries).to_have_count(5)
    account.select_option("생활비 카드")
    expect(subtotal).to_have_text("45,000원")
    expect(entries).to_have_count(4)
    expect(entries.filter(has_text="장보기 부분 환불")).to_be_visible()
    expect(entries.filter(has_text="미등록 분류")).to_have_count(0)

    getattr(page.get_by_role("button", name="분류별", exact=True), activate)()
    getattr(groceries, activate)()
    expect(account).to_have_value("")
    expect(subtotal).to_have_text("33,000원")
    expect(entries).to_have_count(3)
    account.select_option("생활비 카드")
    expect(subtotal).to_have_text("29,000원")
    expect(entries).to_have_count(2)
    expect(entries.filter(has_text="마트")).to_contain_text("식비 > 장보기")
    search = page.get_by_role("searchbox", name="거래 검색")
    for name in (child, "식비 > 장보기"):
        search.fill(name)
        expect(subtotal).to_have_text("29,000원")
        expect(entries).to_have_count(2)
    search.fill("부분 환불")
    expect(subtotal).to_have_text("-6,000원")
    expect(entries).to_have_count(1)
    search.clear()

    getattr(page.get_by_role("button", name="분류별", exact=True), activate)()
    getattr(page.get_by_role("button", name="대분류에 직접 기록 9,000원", exact=True), activate)()
    expect(subtotal).to_have_text("9,000원")
    expect(entries).to_have_count(1)
    expect(entries.first).to_contain_text("분류 직접 기록")


def verify_refreshed_picker(page):
    delayed = []

    def hold(route):
        delayed.append(route)

    page.route("**/api/categories", hold)
    try:
        with page.expect_request(lambda request: request.url.endswith("/api/categories")):
            page.get_by_role("button", name="거래 입력", exact=True).click()
        category = page.locator("#entry-category")
        category.fill("작성 중 분류")
        expect(page.locator('#categories option[value="식비 > 장보기"]')).to_have_count(1)
        delayed.pop().continue_()
        expect(page.locator('#categories option[value="먹거리 > 외식"]')).to_have_count(1)
        expect(page.locator('#categories option[value="먹거리 > 시장"]')).to_have_count(0)
        expect(page.locator('#categories option[value="식비 > 장보기"]')).to_have_count(0)
        expect(category).to_have_value("작성 중 분류")
        page.locator("#close-dialog").click()

        with page.expect_request(lambda request: request.url.endswith("/api/categories")):
            page.get_by_role("button", name="거래 입력", exact=True).click()
        category.fill("입력 계속")
        delayed.pop().abort()
        expect(page.locator('#categories option[value="먹거리 > 외식"]')).to_have_count(1)
        expect(category).to_have_value("입력 계속")
        expect(category).to_be_enabled()
        page.locator("#close-dialog").click()
    finally:
        for route in delayed:
            route.abort()
        page.unroute("**/api/categories", hold)


def verify(base):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
        try:
            page = browser.new_page(viewport={"width": 1200, "height": 850})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base)
            register(page, "분류 예시", "category-hierarchy@example.com")
            parent_id, child_id = seed(page, base)
            phone = browser.new_page(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True,
                                     storage_state=page.context.storage_state())
            phone.on("pageerror", lambda error: errors.append(str(error)))
            for client, activate in ((page, "click"), (phone, "tap")):
                verify_report(client, base, activate, "식비", "장보기")
                client.get_by_role("button", name="거래 입력", exact=True).click()
                expect(client.locator('#categories option[value="식비 > 장보기"]')).to_have_count(1)
                client.locator("#close-dialog").click()
                getattr(client.get_by_role("button", name="분류별", exact=True), activate)()
                review = "식비 49,000원" if client is page else "장보기 33,000원"
                getattr(client.get_by_role("button", name=review, exact=True), activate)()

            for category_id, payload in ((parent_id, {"name": "먹거리"}), (child_id, {"name": "시장", "archived": True})):
                response = page.request.patch(base + "/api/categories/" + category_id, data=payload)
                assert response.ok, response.text()
            renamed = page.request.get(base + "/api/budgets?month=" + MONTH).json()
            assert [(budget["category"], budget["spent_krw"]) for budget in renamed] == [("먹거리", 49000)], renamed
            for client, activate in ((page, "click"), (phone, "tap")):
                client.locator("#refresh").click()
                expect(client.locator("#category-review")).to_be_hidden()
            expect(phone.locator('#categories option[value="식비 > 장보기"]')).to_have_count(1)
            phone.get_by_role("button", name="마트 수정", exact=True).tap()
            expect(phone.locator('#categories option[value="먹거리 > 외식"]')).to_have_count(1)
            expect(phone.locator('#categories option[value="먹거리 > 시장"]')).to_have_count(0)
            expect(phone.locator("#entry-category")).to_have_value("식비 > 장보기")
            phone.locator("#close-dialog").click()
            verify_refreshed_picker(page)
            for client, activate in ((page, "click"), (phone, "tap")):
                verify_report(client, base, activate, "먹거리", "시장")

            page.locator("#clear-date").click()
            search = page.get_by_role("searchbox", name="거래 검색")
            search.fill("먹거리 > 시장")
            expect(page.locator("#entry-list .entry-row")).to_have_count(0)
            search.fill("식비 > 장보기")
            expect(page.locator("#entry-list .entry-row")).to_have_count(4)

            page.route("**/api/entries?*", lambda route: route.continue_(
                url=route.request.url.replace("&category_paths=true", "")
            ))
            open_report(page, base)
            expect(page.get_by_role("button", name="식비 9,000원", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="식비 > 장보기 33,000원", exact=True)).to_be_visible()
            expect(page.get_by_role("button", name="대분류에 직접 기록 9,000원", exact=True)).to_have_count(0)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "category rollups, archived history and financial reconciliation")
