"""Exercise entry metadata, cross-month partial refunds and foreground sync in Chromium."""

import os
import shutil
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from playwright.sync_api import expect, sync_playwright

from web_smoke import main, register


def ledger_requests(page):
    requests = []

    def track(request):
        path = urlsplit(request.url).path
        if request.method == "GET" and (path in ("/api/entries", "/api/summary") or path.startswith("/api/entries/")):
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
    before = ledger_requests(owner)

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
    assert before == ["/api/entries"], before


def verify_open_shared_entry_sync(owner, member, purchase_date, today):
    date = purchase_date.isoformat()
    member.locator("#new-entry").press("Enter")
    draft_amount = member.locator("#entry-amount")
    draft_amount.fill("1234")
    draft_amount.focus()

    owner.locator('[data-view="list"]').press("Enter")
    owner.locator("#new-entry").press("Enter")
    owner.locator("#entry-date").fill(date)
    owner.locator("#entry-amount").fill("2000")
    owner.locator("#entry-category").fill("식비")
    owner.locator("#entry-account").fill("현금")
    owner.locator("#entry-memo").fill("공동 간식")
    owner.locator("#save-entry").press("Enter")
    expect(owner.locator("#out-total")).to_have_text("10,000원")

    return_to_tab(member)
    expect(member.locator("#out-total")).to_have_text("10,000원")
    expect(draft_amount).to_have_value("1234")
    expect(draft_amount).to_be_focused()
    member.keyboard.press("Escape")
    expect(member.locator("#new-entry")).to_be_focused()
    member.get_by_role("button", name="공동 간식 보기").press("Enter")
    shared_entry = member.locator("#entry-dialog")
    expect(shared_entry.locator("#entry-amount")).to_have_value("2000")
    recorded = shared_entry.locator("#entry-recorded").inner_text()
    expect(shared_entry.locator("#entry-recorded")).to_contain_text("한국시간")
    shared_entry.get_by_text("자주 쓰는 거래로 저장", exact=True).press("Enter")
    favorite_name = shared_entry.locator("#favorite-name")
    favorite_name.fill("내 간식")
    favorite_name.focus()
    requests = ledger_requests(member)

    owner.get_by_role("button", name="공동 간식 수정").press("Enter")
    owner.locator("#entry-amount").fill("3500")
    owner.locator("#entry-memo").fill("공동 간식 정정")
    owner.locator("#save-entry").press("Enter")
    expect(owner.locator("#out-total")).to_have_text("11,500원")

    return_to_tab(member)
    expect(member.locator("#out-total")).to_have_text("11,500원")
    expect(shared_entry.locator("#entry-amount")).to_have_value("3500")
    expect(shared_entry.locator("#entry-memo")).to_have_value("공동 간식 정정")
    expect(shared_entry.locator("#entry-recorded")).to_have_text(recorded)
    expect(shared_entry.locator("#save-entry")).to_be_hidden()
    expect(shared_entry.locator("#delete-entry")).to_be_hidden()
    expect(favorite_name).to_have_value("내 간식")
    expect(favorite_name).to_be_focused()
    assert requests == ["/api/entries"], requests

    shared_entry.locator("#entry-refund").press("Enter")
    expect(shared_entry.locator("#entry-link")).to_contain_text("공동 간식 정정 · 3,500원")
    amount = shared_entry.locator("#entry-amount")
    amount.fill("1700")
    amount.focus()

    owner.get_by_role("button", name="공동 간식 정정 수정").press("Enter")
    owner.locator("#entry-amount").fill("4000")
    owner.locator("#save-entry").press("Enter")
    expect(owner.locator("#out-total")).to_have_text("12,000원")
    return_to_tab(member)
    expect(member.locator("#out-total")).to_have_text("12,000원")
    expect(amount).to_have_value("1700")
    expect(amount).to_be_focused()
    member.keyboard.press("Escape")
    shared_row = member.get_by_role("button", name="공동 간식 정정 보기")
    expect(shared_row).to_be_focused()
    shared_row.press("Enter")
    expect(shared_entry.locator("#entry-amount")).to_have_value("4000")

    refund = shared_entry.locator("#entry-refund")
    refund.focus()
    owner.get_by_role("button", name="공동 간식 정정 수정").press("Enter")
    owner.locator("#entry-kind").select_option("income")
    owner.locator("#entry-category").fill("기타")
    owner.locator("#save-entry").press("Enter")
    expect(owner.locator("#in-total")).to_have_text("4,000원")
    return_to_tab(member)
    expect(shared_entry.locator("#entry-kind")).to_have_value("income")
    expect(refund).to_be_hidden()
    expect(shared_entry.locator("#close-dialog")).to_be_focused()

    owner.get_by_role("button", name="공동 간식 정정 수정").press("Enter")
    owner.locator("#entry-kind").select_option("expense")
    owner.locator("#entry-category").fill("식비")
    owner.locator("#entry-date").fill(today.isoformat())
    owner.locator("#save-entry").press("Enter")
    expect(owner.locator("#month")).to_have_value(today.isoformat()[:7])

    member.route("**/api/entries?*", lambda route: route.fulfill(status=503), times=1)
    with member.expect_request_finished(lambda request: urlsplit(request.url).path == "/api/entries") as failed_refresh:
        return_to_tab(member)
    assert failed_refresh.value.response().status == 503
    expect(shared_entry).to_be_visible()
    expect(member.locator("#workspace-error")).to_be_hidden()

    return_to_tab(member)
    expect(member.locator("#out-total")).to_have_text("8,000원")
    expect(shared_entry).to_be_hidden()
    expect(member.locator("#notice")).to_contain_text("선택한 달에서 이 거래를 볼 수 없습니다")
    expect(member.locator('[data-view="list"]')).to_be_focused()
    expect(member.locator("#month")).to_have_value(date[:7])

    member.locator("#next-month").press("Enter")
    shared_row.press("Enter")
    expect(shared_entry.locator("#entry-recorded")).to_have_text(recorded)
    owner.get_by_role("button", name="공동 간식 정정 수정").press("Enter")
    owner.once("dialog", lambda confirm: confirm.accept())
    owner.locator("#delete-entry").press("Enter")
    expect(owner.locator("#out-total")).to_have_text("-7,000원")
    return_to_tab(member)
    expect(member.locator("#out-total")).to_have_text("-7,000원")
    expect(shared_row).to_have_count(0)
    expect(shared_entry).to_be_hidden()
    expect(member.locator("#notice")).to_contain_text("선택한 달에서 이 거래를 볼 수 없습니다")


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
            guest_requests = ledger_requests(owner)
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
            verify_open_shared_entry_sync(owner, member, purchase_date, today)
            verify_narrow_keyboard(member)
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "entry metadata, shared cross-month partial refunds and foreground sync")
