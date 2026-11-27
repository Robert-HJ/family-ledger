"""Reconcile the web month close against a disposable three-member ledger."""

import os
from pathlib import Path
import shutil

from playwright.sync_api import expect, sync_playwright

from web_smoke import main, register


CARD = "공동 카드"
BANK = "공동 통장"
CARRYOVER_CARD = "이월 카드"
PRIVATE_CARD = "개인 전용 카드"
GROCERIES = "11월 장보기"
TRANSPORT = "11월 교통비"
PAYMENT = "11월 카드대금"
REFUND = "12월 장보기 부분 환불"
UNCATEGORIZED = "분류를 정할 간식"
PRIVATE = "공개하지 않을 결제"


def write(page, base, path, fields, method="POST"):
    profile = page.request.get(base + "/api/me").json()
    response = page.request.fetch(
        base + "/api/" + path, method=method, data=fields,
        headers={"Origin": base, "X-Ledger-Context": f"{profile['id']}/{profile['household_id']}"},
    )
    assert response.ok, response.text()
    return response.json()


def invite(page, base):
    return write(page, base, "invites", {})["code"]


def entry(page, base, day, kind, amount, account, memo, **fields):
    return write(page, base, "entries", {
        "client_id": memo, "transaction_date": day, "kind": kind,
        "amount_krw": amount, "account": account, "memo": memo, **fields,
    })


def configure_shared(owner, member, base):
    for name, kind, opening in [(BANK, "bank", 200000), (CARD, "credit_card", 0),
                                (CARRYOVER_CARD, "credit_card", -5000)]:
        write(owner, base, "assets", {"name": name, "kind": kind, "opening_balance_krw": opening}, method="PUT")
    for month, limit in [("2025-11", 30000), ("2025-12", 20000)]:
        write(owner, base, "budgets", {"month": month, "category": "식비", "amount_krw": limit}, method="PUT")

    grocery = entry(member, base, "2025-11-30", "expense", 35000, CARD, GROCERIES, category="식비")
    entry(owner, base, "2025-10-15", "expense", 2000, CARRYOVER_CARD, "이전 달 카드 결제", category="식비")
    entry(owner, base, "2025-11-28", "expense", 5000, CARD, TRANSPORT, category="교통")
    entry(owner, base, "2025-11-30", "card_payment", 40000, BANK, PAYMENT, counter_account=CARD)
    entry(owner, base, "2025-12-02", "refund", 5000, CARD, REFUND, original_entry_id=grocery["id"])
    entry(member, base, "2025-12-03", "expense", 1200, "현금", UNCATEGORIZED, category="미분류")
    entry(member, base, "2099-01-02", "expense", 1800, CARD, "기준일 이후 카드 결제", category="식비")


def open_close(page):
    summary = page.get_by_text("월말 점검", exact=True)
    if not page.locator("#month-close").evaluate("(node) => node.open"):
        summary.click()
    return page.locator("#month-close")


def check_entry(page, detail, memo, expected_amount):
    row = detail.get_by_role("button", name=f"{memo} 보기", exact=True)
    row.press("Enter")
    expect(page.locator("#entry-dialog")).to_be_visible()
    expect(page.locator("#entry-memo")).to_have_value(memo)
    expect(page.locator("#entry-amount")).to_have_value(str(expected_amount))
    expect(page.locator("#save-entry")).to_be_hidden()
    page.get_by_role("button", name="닫기", exact=True).click()
    expect(row).to_be_focused()


def capture(page, name):
    if directory := os.environ.get("LEDGER_MONTH_CLOSE_SCREENSHOT_DIR"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=target / name, full_page=True)


def reconcile_close(base, owner, member, observer):
    configure_shared(owner, member, base)
    owner.locator("#personal-scope").click()
    expect(owner.locator("#personal-scope")).to_have_attribute("aria-pressed", "true")
    write(owner, base, "assets", {"name": PRIVATE_CARD, "kind": "credit_card", "opening_balance_krw": 0}, method="PUT")
    private = entry(owner, base, "2025-11-10", "expense", 12300, PRIVATE_CARD, PRIVATE, category="미분류")
    owner.locator("#month").fill("2025-11")
    owner_close = open_close(owner)
    private_category = owner_close.get_by_role("button", name="미분류 거래 1건", exact=True)
    expect(private_category).to_be_visible()
    expect(owner_close.get_by_role("button", name=PRIVATE_CARD, exact=False)).to_contain_text("12,300원")
    private_category.click()
    author_row = owner_close.get_by_role("button", name=PRIVATE + " 수정", exact=True)
    expect(author_row).to_be_visible()
    capture(owner, "month-close-desktop.png")
    author_row.press("Enter")
    owner.locator("#entry-category").fill("식비")
    owner.locator("#save-entry").click()
    expect(owner.locator("#entry-dialog")).to_be_hidden()
    expect(owner_close.get_by_text("미분류 거래 0건", exact=True)).to_be_visible()

    observer.locator("#month").fill("2025-11")
    close = open_close(observer)
    expect(observer.locator("#out-total")).to_have_text("40,000원")
    expect(close.locator("#month-close-net")).to_have_text("선택한 달 순지출 40,000원")
    expect(observer.locator("#ledger-balances")).to_contain_text("160,000원")
    expect(close.get_by_text("미분류 거래 0건", exact=True)).to_be_visible()
    expect(close).not_to_contain_text(PRIVATE_CARD)
    assert observer.request.get(base + "/api/entries/" + private["id"]).status == 404

    detail = close.locator("#month-close-detail")
    food = close.get_by_role("button", name="식비", exact=False)
    expect(food).to_contain_text("사용 35,000원")
    expect(food).to_contain_text("초과 5,000원")
    food.press("Enter")
    expect(detail.locator(".entry-row")).to_have_count(1)
    check_entry(observer, detail, GROCERIES, 35000)

    paid = close.get_by_role("button", name=CARD, exact=False)
    expect(paid).to_contain_text("0원")
    paid.click()
    expect(detail).to_contain_text("2025-11-30")
    expect(detail.locator(".entry-row")).to_have_count(3)
    check_entry(observer, detail, PAYMENT, 40000)
    capture(observer, "month-close-mobile.png")

    carryover = close.get_by_role("button", name=CARRYOVER_CARD, exact=False)
    expect(carryover).to_contain_text("7,000원")
    carryover.click()
    expect(detail).to_contain_text("이전 달")
    expect(detail).to_contain_text("선택한 달에 기준일까지 기록된 카드 거래가 없습니다.")
    expect(detail.locator(".entry-row")).to_have_count(0)

    observer.locator("#month").fill("2025-12")
    expect(observer.locator("#out-total")).to_have_text("-3,800원")
    expect(food).to_contain_text("사용 -5,000원")
    expect(food).to_contain_text("남음 25,000원")
    food.click()
    expect(detail.locator(".entry-row")).to_have_count(1)
    check_entry(observer, detail, REFUND, 5000)
    uncategorized = close.get_by_role("button", name="미분류 거래 1건", exact=True)
    uncategorized.click()
    expect(detail.locator(".entry-row")).to_have_count(1)
    check_entry(observer, detail, UNCATEGORIZED, 1200)

    observer.locator("#month").fill("2099-01")
    expect(observer.locator("#out-total")).to_have_text("1,800원")
    paid.click()
    expect(detail).to_contain_text("기준일은 선택한 달이 시작되기 전입니다.")
    expect(detail).to_contain_text("선택한 달에 기준일까지 기록된 카드 거래가 없습니다.")
    expect(detail.locator(".entry-row")).to_have_count(0)

    observer.locator("#personal-scope").click()
    expect(observer.locator("#personal-scope")).to_have_attribute("aria-pressed", "true")
    open_close(observer)
    expect(close.get_by_text("미분류 거래 0건", exact=True)).to_be_visible()
    expect(close).not_to_contain_text(UNCATEGORIZED)
    expect(close).not_to_contain_text(PRIVATE_CARD)
    expect(close).not_to_contain_text(CARD)
    expect(detail).to_be_hidden()


def verify_snapshot(base, writer, page):
    month = "2025-01"
    writer.locator("#shared-scope").click()
    expect(writer.locator("#shared-scope")).to_have_attribute("aria-pressed", "true")
    write(writer, base, "budgets", {"month": month, "category": "식비", "amount_krw": 10000}, method="PUT")
    original = entry(writer, base, month + "-14", "expense", 7000, CARD, "정정 전 거래", category="식비")
    corrected = []

    def return_prior_snapshot(route):
        snapshot = route.fetch()
        assert snapshot.ok, snapshot.text()
        response = writer.request.patch(
            base + "/api/entries/" + original["id"], data={"amount_krw": 6000},
            headers={"Origin": base, "If-Match": f'"{original["revision"]}"'},
        )
        assert response.ok, response.text()
        corrected.append(response.json())
        route.fulfill(response=snapshot)

    page.route(f"**/api/month-close?month={month}&as_of={month}-31", return_prior_snapshot, times=1)
    page.evaluate("""baseline => {
        const fetch = window.fetch;
        const ready = new Promise(resolve => { window.releaseBaseline = resolve; });
        window.fetch = async (path, options) => {
            if (path === baseline) await ready;
            return fetch(path, options);
        };
    }""", f"/api/entries?month={month}&category_paths=true")
    page.locator("#month").fill(month)
    assert not corrected, "The month-close request should wait until the panel opens."
    close = open_close(page)
    detail = close.locator("#month-close-detail")
    card = close.get_by_role("button", name=CARD, exact=True)
    budget = close.get_by_role("button", name="식비", exact=True)
    expect(card).to_contain_text("7,000원")
    assert corrected and corrected[0]["amount_krw"] == 6000
    expect(close.locator("#month-close-net")).to_have_text("선택한 달 순지출 7,000원")
    expect(budget).to_contain_text("사용 7,000원 · 남음 3,000원")
    for review in (card, budget):
        review.click()
        expect(detail.locator(".entry-value")).to_have_text("7,000원")

    detail.get_by_role("button", name="정정 전 거래 보기").click()
    expect(page.locator("#entry-amount")).to_have_value("7000")
    page.evaluate("window.releaseBaseline()")
    expect(page.locator("#out-total")).to_have_text("6,000원")
    expect(page.locator("#entry-amount")).to_have_value("7000")
    page.get_by_role("button", name="닫기", exact=True).click()

    page.locator("#refresh").click()
    expect(card).to_contain_text("6,000원")
    expect(close.locator("#month-close-net")).to_have_text("선택한 달 순지출 6,000원")
    expect(budget).to_contain_text("사용 6,000원 · 남음 4,000원")
    expect(detail.locator(".entry-value")).to_have_text("6,000원")


def verify_deep_link(base, page):
    delayed_assets = []
    assets_pattern = "**/api/assets?as_of=2025-12-31"
    page.route(assets_pattern, lambda route: delayed_assets.append(route), times=1)
    page.goto(base + "/?scope=shared&month=2025-12#month-close")
    expect(page.locator("#shared-scope")).to_have_attribute("aria-pressed", "true")
    close = page.locator("#month-close[open]")
    expect(close.get_by_role("button", name="식비", exact=True)).to_contain_text("사용 -5,000원")
    expect(page.locator("#entry-list")).to_contain_text(REFUND)
    expect(page.locator("#asset-overview-status")).to_have_text("잔액을 불러오는 중…")
    assert len(delayed_assets) == 1
    delayed_assets.pop().continue_()
    expect(page.locator("#ledger-balances")).to_contain_text(BANK)
    summary = page.locator("#month-close summary")
    expect(summary).to_be_focused()
    expect(summary).to_be_in_viewport(ratio=1)
    expect(close.locator("#month-close-net")).to_be_in_viewport(ratio=1)
    summary.click()
    expect(close).to_have_count(0)
    expect(summary).to_be_in_viewport(ratio=1)
    expect(page).to_have_url(base + "/?month=2025-12")
    page.reload()
    expect(page.locator("#out-total")).to_have_text("-3,800원")
    expect(close).to_have_count(0)


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        try:
            owner = browser.new_page(locale="ko-KR")
            member = browser.new_page(locale="ko-KR")
            observer = browser.new_page(**playwright.devices["iPhone 13"])
            errors = []
            for page in (owner, member, observer):
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base)
            register(owner, "첫째", "close-owner@example.test")
            register(member, "둘째", "close-member@example.test", invite=invite(owner, base))
            register(observer, "셋째", "close-observer@example.test", invite=invite(owner, base))
            reconcile_close(base, owner, member, observer)
            verify_snapshot(base, owner, member)
            verify_deep_link(base, observer)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "month close, historical card balance, linked refund and private-ledger isolation")
