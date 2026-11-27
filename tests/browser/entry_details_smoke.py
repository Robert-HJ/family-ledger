"""Exercise entry metadata and cross-month partial refunds in Chromium."""

import os
import shutil
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright

from web_smoke import main, register


def monthly_requests(page):
    requests = []

    def track(request):
        path = urlsplit(request.url).path
        if request.method == "GET" and path in ("/api/entries", "/api/summary"):
            requests.append(path)

    page.on("request", track)
    return requests


def return_to_tab(page):
    # Headless Chromium focus emulation differs by environment. Dispatch the lifecycle
    # signals while both independent browser sessions continue to use the real API.
    page.evaluate("""() => {
        window.dispatchEvent(new Event('blur'));
        document.dispatchEvent(new Event('visibilitychange'));
        window.dispatchEvent(new Event('focus'));
    }""")


def verify_foreground_sync(owner, member, purchase_date):
    owner.locator('[data-view="calendar"]').press("Enter")
    date = purchase_date.isoformat()
    owner.locator(".day-button").filter(has=owner.locator(f'time[datetime="{date}"]')).press("Enter")
    owner.get_by_role("button", name="반찬 구입 수정").press("Enter")
    owner.locator("#entry-memo").fill("작성 중인 메모")
    owner.locator("#entry-amount").fill("7890")
    owner.locator("#entry-amount").focus()
    before = monthly_requests(owner)

    member.get_by_role("button", name="거래 입력").press("Enter")
    member.locator("#entry-date").fill(date)
    member.locator("#entry-amount").fill("1000")
    member.locator("#entry-category").fill("생활용품")
    member.locator("#entry-account").fill("현금")
    member.locator("#entry-memo").fill("다른 기기에서 저장")
    member.locator("#save-entry").press("Enter")
    expect(member.locator("#out-total")).to_have_text("8,000원")
    expect(owner.locator("#out-total")).to_have_text("7,000원")

    return_to_tab(owner)
    expect(owner.locator("#out-total")).to_have_text("8,000원")
    expect(owner.locator("#month")).to_have_value(date[:7])
    expect(owner.locator(".day-button[aria-pressed=true] time")).to_have_attribute("datetime", date)
    expect(owner.locator("#entry-dialog")).to_be_visible()
    expect(owner.locator("#entry-date")).to_have_value(date)
    expect(owner.locator("#entry-memo")).to_have_value("작성 중인 메모")
    expect(owner.locator("#entry-amount")).to_have_value("7890")
    expect(owner.locator("#entry-amount")).to_be_focused()
    owner.keyboard.press("Escape")
    expect(owner.get_by_role("button", name="다른 기기에서 저장 보기")).to_be_visible()
    expect(owner.get_by_role("button", name="반찬 구입 수정")).to_be_focused()
    assert sorted(before) == ["/api/entries", "/api/summary"], before


def verify_narrow_keyboard(page):
    page.set_viewport_size({"width": 320, "height": 700})
    for target in ("#ledger-nav", "#members-nav", "#tools-nav", "#new-entry", "#logout"):
        box = page.locator(target).bounding_box()
        assert box and box["width"] >= 44 and box["height"] >= 44, (target, box)
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    page.locator("#members-nav").press("Space")
    expect(page.locator("#members")).to_contain_text("둘째")
    page.locator("#ledger-nav").press("Enter")
    expect(page.locator("#new-entry")).to_be_visible()
    page.locator("#new-entry").press("Enter")
    expect(page.locator("#entry-amount")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator("#new-entry")).to_be_focused()
    page.locator("#tools-nav").press("Enter")
    expect(page.get_by_role("heading", name="장부 관리")).to_be_visible()


def verify(base):
    today = datetime.now(ZoneInfo("Asia/Seoul")).date()
    purchase_date = today.replace(day=1) - timedelta(days=1)
    with sync_playwright() as playwright:
        options = {"headless": True}
        if chromium := (os.environ.get("CHROMIUM") or shutil.which("chromium")):
            options["executable_path"] = chromium
        browser = playwright.chromium.launch(**options)
        try:
            owner = browser.new_page(viewport={"width": 1200, "height": 850})
            member = browser.new_page(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True)
            errors = []
            for page in (owner, member):
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.set_default_timeout(7000)
            owner.goto(base)
            guest_requests = monthly_requests(owner)
            expect(owner.locator("#auth-submit")).to_be_visible()
            return_to_tab(owner)
            owner.wait_for_timeout(300)
            assert not guest_requests, guest_requests
            register(owner, "첫째", "one@example.com")
            owner.locator("#members-nav").click()
            owner.locator("#create-invite").click()
            invite = owner.locator("#invite-code")
            expect(invite).not_to_be_empty()
            member.goto(base)
            member.set_viewport_size({"width": 320, "height": 700})
            expect(member.locator("#auth-submit")).to_be_visible()
            assert member.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            for target in ("#auth-submit", "#auth-switch", ".auth-recovery"):
                box = member.locator(target).bounding_box()
                assert box and box["height"] >= 44, (target, box)
            member.locator("#auth-switch").press("Enter")
            expect(member.locator("#auth-title")).to_have_text("계정 만들기")
            member.locator("#auth-switch").press("Enter")
            register(member, "둘째", "two@example.com", invite=invite.input_value())

            owner.locator("#ledger-nav").click()
            owner.get_by_role("button", name="거래 입력").click()
            entry = owner.locator("#entry-dialog")
            expect(entry.get_by_label("거래처")).not_to_be_visible()
            expect(entry.locator("#entry-recorded")).to_be_hidden()
            expect(owner.locator("#entry-amount")).to_be_focused()
            owner.locator("#entry-date").fill(purchase_date.isoformat())
            owner.locator("#entry-amount").fill("7000")
            owner.locator("#entry-category").fill("식비")
            owner.locator("#entry-account").fill("공동 카드")
            owner.locator("#entry-memo").fill("반찬 구입")
            entry.get_by_text("거래 상세", exact=True).click()
            entry.get_by_label("거래처").fill("동네 마트")
            entry.get_by_label("태그").fill("생필품, 간식")
            payer = entry.get_by_role("combobox", name="결제자")
            payer.select_option(label="둘째")
            owner.locator("#save-entry").click()
            expect(entry).not_to_be_visible()
            expect(owner.locator("#out-total")).to_have_text("7,000원")
            own_row = owner.get_by_role("button", name="반찬 구입 수정")
            expect(own_row).to_contain_text("동네 마트")
            expect(own_row).to_contain_text("#생필품")
            expect(own_row).to_contain_text("결제 둘째")
            own_row.click()
            expect(entry.get_by_label("거래일")).to_have_value(purchase_date.isoformat())
            expect(entry.locator("#entry-recorded")).to_contain_text("한국시간")
            recorded = entry.locator("#entry-recorded").inner_text()
            expect(payer).to_have_value(payer.locator("option", has_text="둘째").get_attribute("value"))
            entry.get_by_label("거래처").fill("두레 마트")
            owner.locator("#save-entry").click()
            expect(own_row).to_contain_text("두레 마트")

            for query in ("두레 마트", "#생필품", "둘째"):
                owner.get_by_role("searchbox").fill(query)
                expect(own_row).to_be_visible()
            owner.get_by_role("searchbox").fill("없는 가게")
            expect(own_row).to_have_count(0)
            owner.get_by_role("searchbox").fill("")
            own_row.click()
            expect(entry.locator("#entry-recorded")).to_have_text(recorded)
            payer.select_option(label="나 (첫째)")
            owner.locator("#save-entry").click()
            expect(entry).not_to_be_visible()
            expect(own_row).not_to_contain_text("결제 둘째")

            member.locator("#prev-month").click()
            shared_row = member.get_by_role("button", name="반찬 구입 보기")
            expect(member.get_by_role("button", name="반찬 구입 수정")).to_have_count(0)
            shared_row.tap()
            shared_entry = member.locator("#entry-dialog")
            expect(shared_entry).to_be_visible()
            expect(shared_entry.locator("#entry-recorded")).to_have_text(recorded)
            expect(member.locator("#save-entry")).to_be_hidden()
            expect(member.locator("#delete-entry")).to_be_hidden()
            shared_entry.get_by_role("button", name="부분 환불 기록").tap()
            expect(shared_entry.locator("#entry-recorded")).to_be_hidden()
            expect(member.locator("#entry-date")).to_have_value(today.isoformat())
            expect(member.locator("#entry-date")).to_have_attribute("min", purchase_date.isoformat())
            expect(member.locator("#entry-kind")).to_have_value("refund")
            expect(member.locator("#entry-category")).to_have_value("식비")
            expect(member.locator("#entry-account")).to_have_value("공동 카드")
            expect(member.locator("#entry-amount")).to_be_focused()
            member.locator("#entry-date").fill((purchase_date - timedelta(days=1)).isoformat())
            assert not member.locator("#entry-date").evaluate("element => element.validity.valid")
            member.locator("#entry-date").fill(today.isoformat())
            member.locator("#entry-amount").fill("2500")
            member.locator("#save-entry").click()
            expect(shared_entry).not_to_be_visible()
            expect(member.locator("#out-total")).to_have_text("-2,500원")
            expect(member.locator("#entry-list")).to_contain_text("연결 환불")
            expect(member.locator("#entry-list")).to_contain_text("결제 첫째")

            member.locator("#prev-month").click()
            expect(member.locator("#out-total")).to_have_text("7,000원")
            shared_row.tap()
            shared_entry.get_by_role("button", name="부분 환불 기록").tap()
            member.locator("#entry-amount").fill("4501")
            member.locator("#save-entry").click()
            expect(member.locator("#entry-error")).to_be_visible()
            expect(shared_entry).to_be_visible()
            member.locator("#entry-amount").fill("4500")
            member.locator("#save-entry").click()
            expect(shared_entry).not_to_be_visible()
            expect(member.locator("#out-total")).to_have_text("-7,000원")
            assert member.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            verify_foreground_sync(owner, member, purchase_date)
            verify_narrow_keyboard(member)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "entry metadata, shared cross-month partial refunds and foreground sync")
