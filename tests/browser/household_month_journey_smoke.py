"""Reconcile a family card across two months after rejected writes and a read outage."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from debit_card_smoke import add_asset
from web_smoke import main, register


BANK = "생활비 통장"
CARD = "가족 신용카드"
GROCERIES = "월말 장보기"
SUPPLIES = "생활용품 구매"
PAYMENT = "11월 카드대금 일부 납부"
REFUND = "장보기 일부 반품"


def save_new_entry(page):
    with page.expect_response(lambda response: response.url.endswith("/api/entries") and
                              response.request.method == "POST") as submitted:
        page.get_by_role("button", name="저장", exact=True).click()
    assert submitted.value.ok, submitted.value.text()
    expect(page.locator("#entry-dialog")).to_be_hidden()
    return submitted.value.json()


def record(page, day, kind, amount, account, memo, *, category=None, counter=None):
    page.get_by_role("button", name="거래 입력").click()
    page.get_by_label("거래일").fill(day)
    page.get_by_label("거래 종류", exact=True).select_option(kind)
    page.get_by_label("금액 (원)").fill(str(amount))
    page.locator("#entry-account").fill(account)
    page.locator("#entry-memo").fill(memo)
    if category is not None:
        page.get_by_label("분류", exact=True).fill(category)
    if counter is not None:
        page.locator("#entry-counter").fill(counter)
    return save_new_entry(page)


def expect_totals(page, spending, payments):
    expect(page.locator("#in-total")).to_have_text("0원")
    expect(page.locator("#out-total")).to_have_text(spending)
    expect(page.locator("#transfer-total")).to_have_text(payments)


def expect_balances(page, *, bank, card, cutoff):
    balances = page.locator("#ledger-balances")
    expect(page.locator("#asset-cutoff")).to_have_attribute("datetime", cutoff)
    expect(balances.locator("div", has=page.get_by_text(BANK, exact=True)).locator("dd")).to_have_text(bank)
    expect(balances.locator("div", has=page.get_by_text(f"{CARD} 미납액", exact=True)).locator("dd")).to_have_text(card)


def setup(base, owner, member):
    owner.goto(base)
    register(owner, "첫째", "monthly-owner@example.test")
    owner.get_by_role("button", name="가족", exact=True).click()
    owner.get_by_role("button", name="초대 코드 만들기").click()
    invite = owner.get_by_label("새 가족 구성원에게 전달할 초대 코드")
    expect(invite).not_to_be_empty()
    member.goto(base)
    register(member, "둘째", "monthly-member@example.test", invite=invite.input_value())

    owner.get_by_role("button", name="장부", exact=True).click()
    owner.get_by_role("link", name="자산", exact=True).click()
    add_asset(owner, BANK, "bank", opening=120000)
    add_asset(owner, CARD, "credit_card")
    owner.get_by_role("link", name="장부 관리").click()
    owner.locator("#ledger-back").click()
    owner.get_by_label("조회할 달").fill("2025-11")
    owner.get_by_role("link", name="예산", exact=True).click()
    expect(owner.get_by_label("조회할 월")).to_have_value("2025-11")
    owner.get_by_label("지출 분류").fill("식비")
    owner.get_by_label("한도(원)").fill("32000")
    owner.get_by_role("button", name="예산 저장").click()
    expect(owner.locator("#budget-list")).to_contain_text("남음 32,000원")
    owner.locator("#ledger-back").click()


def record_family_activity(owner, member):
    purchase = record(member, "2025-11-29", "expense", 36000, CARD, GROCERIES, category="식비")
    record(owner, "2025-11-30", "expense", 12000, CARD, SUPPLIES, category="생활용품")
    expect_totals(owner, "48,000원", "0원")
    expect_balances(owner, bank="120,000원", card="48,000원", cutoff="2025-11-30")
    record(owner, "2025-11-30", "card_payment", 30000, BANK, PAYMENT, counter=CARD)
    expect_totals(owner, "48,000원", "30,000원")
    expect_balances(owner, bank="90,000원", card="18,000원", cutoff="2025-11-30")

    owner.get_by_role("button", name=f"{GROCERIES} 보기", exact=True).click()
    expect(owner.locator("#save-entry")).to_be_hidden()
    expect(owner.locator("#delete-entry")).to_be_hidden()
    owner.get_by_role("button", name="부분 환불 기록").click()
    expect(owner.locator("#entry-link")).to_contain_text(GROCERIES)
    owner.get_by_label("거래일").fill("2025-12-02")
    owner.get_by_label("금액 (원)").fill("6000")
    owner.locator("#entry-memo").fill(REFUND)
    refund = save_new_entry(owner)
    assert refund["original_entry_id"] == purchase["id"], refund
    expect_totals(owner, "-6,000원", "0원")
    expect_balances(owner, bank="90,000원", card="12,000원", cutoff="2025-12-31")
    return purchase["id"]


def verify_cancel_original_navigation(owner):
    owner.get_by_role("button", name=f"{REFUND} 수정", exact=True).click()
    expect(owner.locator("#entry-link")).to_have_text(f"원거래 2025-11-29 · {GROCERIES} · 36,000원")
    memo = owner.locator("#entry-memo")
    memo.fill("아직 저장하지 않은 반품 메모")
    owner.once("dialog", lambda dialog: dialog.dismiss())
    owner.get_by_role("button", name="원거래 보기", exact=True).click()
    expect(owner.locator("#entry-original")).not_to_have_attribute("aria-disabled", "true")
    expect(memo).to_have_value("아직 저장하지 않은 반품 메모")
    expect(owner.get_by_label("조회할 달")).to_have_value("2025-12")
    owner.locator("#close-dialog").click()


def verify_protected_purchase(member, purchase_id):
    member.get_by_role("button", name="새로고침", exact=True).click()
    expect_totals(member, "48,000원", "30,000원")
    original = member.get_by_role("button", name=f"{GROCERIES} 수정", exact=True)
    original.click()
    member.once("dialog", lambda dialog: dialog.accept())
    with member.expect_response(lambda response: response.url.endswith(f"/api/entries/{purchase_id}") and
                                response.request.method == "DELETE") as rejected:
        member.get_by_role("button", name="거래 삭제", exact=True).click()
    assert rejected.value.status == 409, rejected.value.text()
    expect(member.locator("#entry-error")).to_contain_text("연결 환불")
    expect(member.get_by_label("금액 (원)")).to_have_value("36000")
    member.locator("#close-dialog").click()
    expect(original).to_be_focused()
    expect_totals(member, "48,000원", "30,000원")


def verify_close_recovery(member, purchase_id):
    summary = member.get_by_text("월말 점검", exact=True)
    close = member.locator("#month-close")
    detail = close.locator("#month-close-detail")
    card = close.get_by_role("button", name=CARD, exact=True)
    net = close.locator("#month-close-net")
    endpoint = "**/api/month-close?month=2025-11&as_of=2025-11-30"
    member.route(endpoint, lambda route: route.fulfill(status=503), times=1)
    summary.click()
    expect(close.get_by_text("월말 점검을 불러오지 못했습니다.").first).to_be_visible()
    expect(net).to_be_hidden()
    expect_totals(member, "48,000원", "30,000원")
    member.get_by_role("button", name="새로고침", exact=True).click()
    expect(member.get_by_label("조회할 달")).to_have_value("2025-11")
    expect(member.get_by_role("button", name="공동 생활비", exact=True)).to_have_attribute("aria-pressed", "true")
    expect(net).to_have_text("선택한 달 순지출 48,000원")
    expect(card).to_contain_text("18,000원")
    food = close.get_by_role("button", name="식비", exact=True)
    expect(food).to_contain_text("한도 32,000원 · 사용 36,000원 · 초과 4,000원")
    food.click()
    expect(detail.locator(".entry-row")).to_have_count(1)
    expect(detail.get_by_role("button", name=f"{GROCERIES} 수정", exact=True)).to_be_visible()

    member.get_by_role("button", name="다음 달", exact=True).click()
    expect_totals(member, "-6,000원", "0원")
    expect(net).to_have_text("선택한 달 순지출 -6,000원")
    expect_balances(member, bank="90,000원", card="12,000원", cutoff="2025-12-31")
    expect(card).to_contain_text("12,000원")
    card.click()
    expect(detail.locator(".entry-row")).to_have_count(1)
    original_route = f"**/api/entries/{purchase_id}"
    member.route(original_route, lambda route: route.fulfill(status=404), times=1)
    detail.get_by_role("button", name=f"{REFUND} 보기", exact=True).click()
    expect(member.locator("#entry-link")).to_have_text("원거래를 볼 수 없습니다.")
    expect(member.get_by_label("금액 (원)")).to_have_value("6000")
    expect(member.locator("#save-entry")).to_be_hidden()
    expect(member.get_by_label("조회할 달")).to_have_value("2025-12")
    member.get_by_role("button", name="원거래 보기", exact=True).click()
    expect(member.get_by_label("조회할 달")).to_have_value("2025-11")
    expect(member.get_by_label("거래일")).to_have_value("2025-11-29")
    expect(member.get_by_label("금액 (원)")).to_have_value("36000")
    expect(member.locator("#entry-memo")).to_have_value(GROCERIES)
    expect_totals(member, "48,000원", "30,000원")


def verify_read_only_original(base, owner, observer, purchase_id):
    owner.get_by_role("button", name="가족", exact=True).click()
    owner.get_by_role("button", name="초대 코드 만들기").click()
    invite = owner.get_by_label("새 가족 구성원에게 전달할 초대 코드")
    expect(invite).not_to_be_empty()
    observer.goto(base)
    register(observer, "셋째", "monthly-observer@example.test", invite=invite.input_value())
    observer.get_by_label("조회할 달").fill("2025-12")
    refund = observer.get_by_role("button", name=f"{REFUND} 보기", exact=True)
    refund.click()
    expect(observer.locator("#entry-link")).to_have_text(f"원거래 2025-11-29 · {GROCERIES} · 36,000원")
    observer.get_by_role("button", name="원거래 보기", exact=True).click()
    expect(observer.get_by_label("조회할 달")).to_have_value("2025-11")
    expect(observer.locator("#entry-memo")).to_have_value(GROCERIES)
    expect(observer.locator("#save-entry")).to_be_hidden()
    expect(observer.locator("#delete-entry")).to_be_hidden()
    observer.locator("#close-dialog").click()
    expect(observer.get_by_role("button", name=f"{GROCERIES} 보기", exact=True)).to_be_focused()

    second_tab = observer.context.new_page()
    second_tab.goto(base)
    observer.get_by_label("조회할 달").fill("2025-12")
    original = observer.request.get(base + f"/api/entries/{purchase_id}")
    assert original.ok and original.json()["memo"] == GROCERIES, original.text()
    pending = []
    original_route = f"**/api/entries/{purchase_id}"
    observer.route(original_route, lambda route: pending.append(route), times=1)
    with observer.expect_request(original_route):
        refund.click()
    expect(observer.locator("#entry-link")).to_have_text("원거래를 불러오는 중…")
    second_tab.get_by_role("button", name="내 장부", exact=True).click()
    personal = observer.get_by_role("button", name="내 장부", exact=True)
    expect(personal).to_have_attribute("aria-pressed", "true")
    pending.pop().fulfill(response=original)
    expect(observer.locator("#entry-dialog")).to_be_hidden()
    expect(observer.locator("#entry-link")).to_be_empty()
    expect_totals(observer, "0원", "0원")
    assert observer.request.get(base + f"/api/entries/{purchase_id}").status == 404


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        try:
            owner = browser.new_page(viewport={"width": 1200, "height": 850}, locale="ko-KR")
            member = browser.new_page(**playwright.devices["iPhone 13"])
            observer = browser.new_context(viewport={"width": 1200, "height": 850}, locale="ko-KR").new_page()
            errors = []
            for page in (owner, member, observer):
                page.on("pageerror", lambda error: errors.append(str(error)))
            setup(base, owner, member)
            purchase_id = record_family_activity(owner, member)
            verify_cancel_original_navigation(owner)
            verify_protected_purchase(member, purchase_id)
            verify_close_recovery(member, purchase_id)
            verify_read_only_original(base, owner, observer, purchase_id)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "household card reconciliation, protected purchase, month-close retry and refund source navigation")
