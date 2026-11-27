"""Reopen, correct, and cancel a reconciled card statement in Chromium."""

import os
import shutil
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from debit_card_smoke import add_asset
from web_smoke import main, register


CARD = "공동 신용카드"
BANK = "공동 통장"
INSTALLMENT_CARD = "할부 신용카드"
STATEMENTS = "/assets/?as_of=2025-11-30#card-statements"


def record(page, client_id, date, amount, memo, *, kind="expense", account=CARD, **fields):
    response = page.request.post("/api/entries", data={
        "client_id": client_id, "transaction_date": date, "kind": kind,
        "amount_krw": amount, "category": "식비", "account": account, "memo": memo, **fields,
    })
    assert response.status == 201, response.text()
    return response.json()


def expect_due(page, current, next_due, total):
    for key, expected in (("current_due_krw", current), ("next_due_krw", next_due), ("total_unpaid_krw", total)):
        expect(page.locator(f'[data-statement-total="{key}"]')).to_have_text(expected)


def save(page, amount):
    page.get_by_label("청구서 금액 (원)").fill(amount)
    page.get_by_role("button", name="청구서 저장", exact=True).click()
    expect(page.locator("#statement-status")).to_have_text("청구서를 저장했습니다.")


def capture(page, name):
    if directory := os.environ.get("LEDGER_CARD_STATEMENT_SCREENSHOT_DIR"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        page.locator("#card-statements").screenshot(path=target / name, scale="css")


def pay_from_ledger(page):
    tab = page.context.new_page()
    tab.goto("/?scope=shared&month=2025-11")
    tab.get_by_role("button", name="거래 입력").click()
    tab.locator("#entry-date").fill("2025-11-23")
    tab.locator("#entry-kind").select_option("card_payment")
    tab.locator("#entry-amount").fill("70000")
    tab.locator("#entry-account").fill(BANK)
    tab.locator("#entry-counter").fill(CARD)
    tab.locator("#entry-memo").fill("11월 카드대금 납부")
    with tab.expect_response(lambda response: response.url.endswith("/api/entries")
                             and response.request.method == "POST") as created:
        tab.locator("#save-entry").click()
    assert created.value.status == 201, created.value.text()
    payment = created.value.json()
    expect(tab.locator("#entry-dialog")).to_be_hidden()
    tab.close()
    return payment


def verify_installments(owner, member):
    add_asset(owner, INSTALLMENT_CARD, "credit_card")
    schedule = owner.request.post("/api/schedules", data={
        "name": "가전 할부", "mode": "installment", "count": 3, "start_date": "2025-09-15",
        "kind": "expense", "amount_krw": 100001, "category": "식비",
        "account": INSTALLMENT_CARD, "memo": "가전 할부",
    })
    assert schedule.status == 201, schedule.text()
    posted = owner.request.post(f"/api/schedules/{schedule.json()['id']}/post-through", data={"through_count": 3})
    assert posted.status == 200, posted.text()
    latest = next(row for row in owner.request.get("/api/entries?month=2025-11").json()
                  if row["account"] == INSTALLMENT_CARD)
    record(owner, "installment-refund", "2025-11-26", 10001, "할부 부분 환불",
           kind="refund", account=INSTALLMENT_CARD, original_entry_id=latest["id"])

    member.reload()
    member.get_by_label("대조할 신용카드").select_option(INSTALLMENT_CARD)
    member.get_by_label("청구 마감일").fill("2025-10-15")
    save(member, "66,668")
    expect_due(member, "66,668원", "23,332원", "90,000원")
    expect(member.locator("#statement-cohort-current").get_by_role("button", name="가전 할부")).to_have_count(2)
    expect(member.locator("#statement-cohort-later").get_by_role("button", name="가전 할부")).to_have_count(1)
    capture(member, "card-statement-desktop-installments.png")
    member.get_by_role("button", name="할부 부분 환불").click()
    member.get_by_role("button", name="원구매 열기").click()
    expect(member.get_by_role("dialog")).to_contain_text("33,333원")
    expect(member.get_by_role("dialog")).to_contain_text("2025-11-15")


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        mobile = browser.new_context(base_url=base, **playwright.devices["iPhone 13"])
        owner = mobile.new_page()
        owner.goto("/")
        register(owner, "첫째", "statement-owner@example.test")
        invite = owner.request.post("/api/invites", data={}).json()["code"]
        owner.goto(STATEMENTS)
        add_asset(owner, BANK, "bank", opening=200000)
        add_asset(owner, CARD, "credit_card")
        purchase = record(owner, "billed", "2025-11-15", 70000, "이번 청구 구매")
        later = record(owner, "later", "2025-11-17", 40000, "다음 회차 구매")
        owner.goto("/?scope=shared&month=2025-11")
        owner.locator("#month-close summary").click()
        owner.get_by_role("link", name="카드 청구서 대조").click()
        expect(owner.get_by_role("heading", name="카드 청구서 대조")).to_be_visible()
        owner.get_by_label("대조할 신용카드").select_option(CARD)
        owner.get_by_label("청구 마감일").fill("2025-11-15")
        save(owner, "70,000")
        expect_due(owner, "70,000원", "40,000원", "110,000원")
        capture(owner, "card-statement-mobile-before-payment.png")
        owner.get_by_role("button", name="이번 청구 구매", exact=True).click()
        expect(owner.get_by_role("dialog")).to_contain_text("70,000원")
        owner.get_by_role("button", name="거래 닫기").click()

        payment = pay_from_ledger(owner)
        owner.get_by_role("button", name="대조 새로고침").click()
        expect_due(owner, "0원", "40,000원", "40,000원")
        expect(owner.locator('[data-statement-total="payments_krw"]')).to_have_text("70,000원")
        assert owner.request.get("/api/summary?month=2025-11").json()["net_expense_krw"] == 110000

        member = browser.new_page(base_url=base, viewport={"width": 1200, "height": 850})
        member.goto("/")
        register(member, "둘째", "statement-member@example.test", invite)
        member.goto(STATEMENTS)
        member.get_by_role("button", name="공동 신용카드 · 2025-11-15 · 70,000원").click()
        expect_due(member, "0원", "40,000원", "40,000원")
        member.get_by_role("button", name="11월 카드대금 납부", exact=True).click()
        expect(member.get_by_role("dialog")).to_contain_text(BANK + " → " + CARD)
        member.get_by_role("button", name="거래 닫기").click()

        refund = record(owner, "later-refund", "2025-11-25", 10000, "다음 회차 부분 환불",
                        kind="refund", original_entry_id=later["id"])
        member.get_by_role("button", name="대조 새로고침").click()
        expect_due(member, "0원", "30,000원", "30,000원")
        member.get_by_role("button", name="다음 회차 부분 환불", exact=True).click()
        member.get_by_role("button", name="원구매 열기").click()
        expect(member.get_by_role("dialog")).to_contain_text("다음 회차 구매")
        member.get_by_role("button", name="거래 닫기").click()

        save(member, "75,000")
        expect_due(member, "5,000원", "30,000원", "30,000원")
        expect(member.locator('[data-statement-total="difference_krw"]')).to_have_text("5,000원")
        member.once("dialog", lambda dialog: dialog.accept())
        member.get_by_role("button", name="청구 대사 취소").click()
        expect(member.locator("#statement-status")).to_have_text("청구 대사를 취소했습니다.")
        expect(member.locator("#statement-result")).to_be_hidden()
        assert {row["id"] for row in member.request.get("/api/entries?month=2025-11").json()} == {
            purchase["id"], later["id"], payment["id"], refund["id"],
        }
        assert owner.evaluate("document.documentElement.scrollWidth === window.innerWidth")
        verify_installments(owner, member)
        browser.close()


if __name__ == "__main__":
    main(verify, "saved statement, next charges, payment transfer, linked refund and cancellation")
