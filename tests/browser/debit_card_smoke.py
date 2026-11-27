"""Configure a debit card, record a purchase, relink it, and refund the purchase."""

from contextlib import contextmanager
import os
import shutil

from playwright.sync_api import expect, sync_playwright

from web_smoke import main, register


def add_asset(page, name, kind, *, opening=0, bank=None):
    page.get_by_role("button", name="자산 추가").click()
    page.get_by_label("자산 이름").fill(name)
    page.get_by_label("자산 종류").select_option(kind)
    if bank:
        expect(page.get_by_label("기초잔액 (원)")).to_be_hidden()
        page.get_by_label("연결 은행 계좌").select_option(bank)
    else:
        page.get_by_label("기초잔액 (원)").fill(str(opening))
    page.locator("#save-settings").click()
    expect(page.locator("#notice")).to_have_text("자산 설정을 저장했습니다.")
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()


def asset_row(page, name):
    return page.locator(".asset-row").filter(has=page.get_by_role("heading", name=name, exact=True))


def record_manual_account(member):
    member.get_by_role("button", name="거래 입력").click()
    member.locator("#entry-account").fill("직접 적은 계좌")
    member.locator("#entry-category").fill("식비")
    member.locator("#entry-amount").fill("1000")
    member.locator("#entry-memo").fill("수기 거래")
    member.locator("#save-entry").click()
    expect(member.locator("#out-total")).to_have_text("31,000원")


@contextmanager
def hold_asset_options(page):
    delayed = []

    def hold_first(route):
        if not delayed:
            # The page may discard the delayed body after sign-out. Keep the old API data in the fixture.
            response = route.fetch()
            assert response.ok, response.status
            delayed.append((route, response.json()))
        else:
            route.continue_()

    page.route("**/api/assets/options", hold_first)
    try:
        yield delayed
    finally:
        for route, _ in delayed:
            route.abort()
        page.unroute("**/api/assets/options", hold_first)


def asset_options_response(response):
    return response.url.endswith("/api/assets/options")


def release_options(page, delayed):
    with page.expect_response(asset_options_response):
        route, snapshot = delayed.pop()
        route.fulfill(json=snapshot)
    page.evaluate("""() => Promise.race([
      new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))),
      new Promise(resolve => setTimeout(resolve, 50)),
    ])""")
    return snapshot


def verify_saved_edit_race(owner, member):
    fresh_asset = "새 선택지 통장"
    with hold_asset_options(member) as delayed:
        with member.expect_request(asset_options_response):
            member.get_by_role("button", name="반찬 수정").click()
        expect(member.locator("#entry-dialog")).to_be_visible()
        member.locator("#close-dialog").click()
        add_asset(owner, fresh_asset, "bank")

        member.get_by_role("button", name="수기 거래 수정").click()
        source = member.locator("#entry-account")
        expect(source).to_have_value("직접 적은 계좌")
        source.fill("수정 중 계좌")
        option = member.locator(f'#accounts option[value="{fresh_asset}"]')
        expect(option).to_have_count(1)
        assert fresh_asset not in release_options(member, delayed)
        expect(option).to_have_count(1)
        expect(source).to_have_value("수정 중 계좌")
        member.locator("#close-dialog").click()


def verify_session_switch(member, old_asset):
    with hold_asset_options(member) as delayed:
        with member.expect_request(asset_options_response):
            member.get_by_role("button", name="거래 입력").click()
        member.locator("#close-dialog").click()
        member.locator("#logout").click()
        expect(member.locator("#auth-submit")).to_be_visible()
        expect(member.locator("#accounts option")).to_have_count(0)
        expect(member.locator("#counter-accounts option")).to_have_count(0)

        register(member, "다른 장부", "debit-other-household@example.test")
        with member.expect_response(asset_options_response) as fresh:
            member.get_by_role("button", name="거래 입력").click()
        assert fresh.value.json() == {}
        source = member.locator("#entry-account")
        source.fill("새 장부에 적는 이름")
        assert old_asset in release_options(member, delayed)
        expect(member.locator(f'#accounts option[value="{old_asset}"]')).to_have_count(0)
        expect(source).to_have_value("새 장부에 적는 이름")


def verify_transfer_picker(owner, member, source_name, recipient_name, card):
    member.get_by_role("button", name="거래 입력").click()
    kind = member.locator("#entry-kind")
    kind.select_option("transfer")
    source = member.locator("#entry-account")
    recipient = member.locator("#entry-counter")

    def option(field, name):
        target = field.get_attribute("list")
        return member.locator(f'#{target} option[value="{name}"]')

    assert source.get_attribute("list") != recipient.get_attribute("list")
    for account in (source_name, recipient_name, "직접 적은 계좌"):
        expect(option(source, account)).to_have_count(1)
        expect(option(recipient, account)).to_have_count(1)
    source.fill(" " + source_name + " ")
    expect(option(recipient, source_name)).to_have_count(0)
    expect(option(recipient, recipient_name)).to_have_count(1)
    recipient.fill(recipient_name)
    expect(option(source, recipient_name)).to_have_count(0)
    expect(option(source, source_name)).to_have_count(1)
    source.fill("직접 적은 계좌")
    expect(option(recipient, source_name)).to_have_count(1)
    expect(option(recipient, "직접 적은 계좌")).to_have_count(0)
    for ledger_kind in ("card_payment", "transfer"):
        kind.select_option(ledger_kind)
        expect(option(source, card)).to_have_count(0)
        expect(option(recipient, card)).to_have_count(0)
        expect(source).to_have_value("직접 적은 계좌")
        expect(recipient).to_have_value(recipient_name)

    source.fill(source_name)
    member.locator("#entry-amount").fill("20000")
    recipient.fill(source_name)
    member.locator("#save-entry").click()
    expect(member.locator("#entry-error")).to_contain_text("서로 다른 두 자산")
    recipient.fill(card)
    member.locator("#save-entry").click()
    expect(member.locator("#entry-error")).to_contain_text("체크카드")
    expect(source).to_have_value(source_name)
    expect(recipient).to_have_value(card)

    recipient.fill(recipient_name)
    member.locator("#entry-memo").fill("통장 이체")
    member.locator("#save-entry").click()
    expect(member.locator("#entry-dialog")).to_be_hidden()
    expect(member.locator("#transfer-total")).to_have_text("20,000원")
    expect(member.locator("#out-total")).to_have_text("31,000원")
    owner.reload()
    expect(asset_row(owner, source_name).locator(".asset-total strong")).to_have_text("50,000원")
    expect(asset_row(owner, recipient_name).locator(".asset-total strong")).to_have_text("110,000원")


def verify(base):
    first_bank = "가족 통장"
    second_bank = "새 통장"
    card = "가족 체크카드"
    with sync_playwright() as playwright:
        options = {"headless": True}
        if chromium := os.environ.get("CHROMIUM") or shutil.which("chromium"):
            options["executable_path"] = chromium
        browser = playwright.chromium.launch(**options)
        try:
            owner = browser.new_page(viewport={"width": 1130, "height": 820})
            owner.goto(base)
            register(owner, "첫째", "debit-owner@example.test")
            invite = owner.request.post(base + "/api/invites", data={})
            assert invite.ok, invite.text()

            owner.goto(base + "/assets/")
            add_asset(owner, first_bank, "bank", opening=100000)
            add_asset(owner, second_bank, "bank", opening=90000)
            add_asset(owner, card, "debit_card", bank=first_bank)
            expect(asset_row(owner, card)).to_contain_text("체크카드 · 연결 계좌 " + first_bank)
            expect(asset_row(owner, card).locator(".asset-total")).to_have_count(0)

            member = browser.new_page(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True)
            member.goto(base)
            register(member, "둘째", "debit-member@example.test", invite.json()["code"])
            member.get_by_role("button", name="거래 입력").click()
            option = member.locator(f'#accounts option[value="{card}"]')
            expect(option).to_have_count(1)
            for kind in ("income", "card_payment"):
                member.locator("#entry-kind").select_option(kind)
                expect(option).to_have_count(0)
            member.locator("#entry-kind").select_option("refund")
            expect(option).to_have_count(1)
            member.locator("#entry-kind").select_option("expense")
            expect(option).to_have_count(1)
            member.locator("#entry-account").fill(option.get_attribute("value"))
            member.locator("#entry-category").fill("식비")
            member.locator("#entry-amount").fill("35000")
            member.locator("#entry-memo").fill("반찬")
            member.locator("#save-entry").click()
            expect(member.locator("#out-total")).to_have_text("35,000원")
            expect(member.locator(".entry-row").filter(has_text="반찬")).to_contain_text(card)

            owner.reload()
            expect(asset_row(owner, first_bank).locator(".asset-total strong")).to_have_text("65,000원")
            asset_row(owner, card).get_by_role("button", name=card + " 설정").click()
            expect(owner.get_by_label("연결 은행 계좌")).to_have_value(first_bank)
            owner.get_by_label("연결 은행 계좌").select_option(second_bank)
            owner.locator("#save-settings").click()
            expect(asset_row(owner, card)).to_contain_text("체크카드 · 연결 계좌 " + second_bank)

            member.get_by_role("button", name="반찬 수정").click()
            member.locator("#entry-refund").click()
            expect(member.locator("#entry-account")).to_have_value(card)
            member.locator("#entry-amount").fill("5000")
            member.locator("#save-entry").click()
            expect(member.locator("#out-total")).to_have_text("30,000원")

            owner.reload()
            expect(asset_row(owner, first_bank).locator(".asset-total strong")).to_have_text("70,000원")
            expect(asset_row(owner, second_bank).locator(".asset-total strong")).to_have_text("90,000원")
            expect(asset_row(owner, card).locator(".asset-total")).to_have_count(0)
            record_manual_account(member)
            verify_saved_edit_race(owner, member)
            verify_transfer_picker(owner, member, first_bank, second_bank, card)
            verify_session_switch(member, first_bank)
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "debit card, transfer suggestions and cross-session asset isolation")
