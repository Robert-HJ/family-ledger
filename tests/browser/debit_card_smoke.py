"""Configure a debit card, record a purchase, relink it, and refund the purchase."""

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
            member.locator("#entry-kind").select_option("card_payment")
            expect(option).to_have_count(0)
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
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "debit card setup, member purchase and refund after relinking")
