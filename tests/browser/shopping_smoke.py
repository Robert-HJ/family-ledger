"""Exercise the shared shopping list with two real browser sessions."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from membership_smoke import invite
from web_smoke import main, register


def shopping_nav(page):
    return page.get_by_role("button", name="장보기", exact=True)


def add_item(page, name, list_name=None):
    if list_name is not None:
        page.get_by_label("목록 이름").fill(list_name)
    page.get_by_label("구매할 품목").fill(name)
    page.get_by_role("button", name="품목 추가").click()
    expect(page.get_by_label("구매할 품목")).to_be_empty()


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        try:
            owner = browser.new_page()
            member = browser.new_page(**playwright.devices["iPhone 13"])
            errors = []
            member_requests = []
            member.on("request", lambda request: member_requests.append(request.url))
            for page in (owner, member):
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base)
            register(owner, "첫째", "owner@example.test")
            register(member, "둘째", "member@example.test", invite(owner))
            expect(shopping_nav(owner)).to_be_visible()
            shopping_nav(owner).click()
            expect(owner.get_by_label("목록 이름")).to_have_value("장보기")
            add_item(owner, "우유")
            add_item(owner, "사과", "마트")
            add_item(owner, "비타민", "약국")

            notifications = member.get_by_role("region", name="장보기 알림")
            expect(notifications).to_contain_text("첫째", timeout=15000)
            expect(notifications).to_contain_text("사과", timeout=15000)
            expect(notifications).to_contain_text("비타민", timeout=15000)
            expect(member.locator("#ledger-section")).to_be_visible()
            assert base + "/api/shopping/items" not in member_requests
            expect(owner.get_by_role("region", name="장보기 알림")).to_be_hidden()
            notifications.get_by_role("button", name="알림 확인").click()
            expect(notifications).to_be_hidden()
            member.reload()
            shopping_nav(member).click()
            expect(member.get_by_role("region", name="장보기 목록", exact=True)).to_contain_text("우유")
            expect(member.get_by_role("region", name="마트", exact=True)).to_contain_text("사과")
            pharmacy = member.get_by_role("region", name="약국", exact=True)
            expect(pharmacy).to_contain_text("비타민")
            expect(notifications).to_be_hidden()
            assert member.evaluate("document.documentElement.scrollWidth === innerWidth")

            pharmacy.get_by_role("button", name="비타민 구매 완료").click()
            expect(pharmacy).to_be_hidden()
            expect(owner.get_by_role("region", name="약국", exact=True)).to_be_hidden(timeout=15000)
            add_item(owner, "요거트", "마트")
            expect(member.get_by_role("region", name="마트", exact=True)).to_contain_text("요거트", timeout=15000)

            member.get_by_role("button", name="내 장부", exact=True).click()
            expect(shopping_nav(member)).to_be_hidden()
            expect(notifications).to_be_hidden()
            expect(member.get_by_role("region", name="마트", exact=True)).to_be_hidden()
            member.get_by_role("button", name="공동 생활비", exact=True).click()
            expect(notifications).to_contain_text("요거트", timeout=15000)
            expect(member.locator("#out-total")).to_have_text("0원")
            entries = member.request.get(base + "/api/entries?month=" + member.locator("#month").input_value())
            assert entries.ok and entries.json() == [], entries.text()

            member.get_by_role("link", name="도구", exact=True).click()
            expect(member.get_by_role("heading", name="장부 관리")).to_be_visible()
            expect(notifications).to_contain_text("요거트")
            notifications.get_by_role("link", name="목록 보기").click()
            expect(member.get_by_role("region", name="마트", exact=True)).to_contain_text("요거트")
            notifications.get_by_role("button", name="알림 확인").click()
            expect(notifications).to_be_hidden()
            member.get_by_role("link", name="도구", exact=True).click()
            member.get_by_role("link", name="자산", exact=True).click()
            expect(member.get_by_role("heading", name="자산 잔액")).to_be_visible()
            add_item(owner, "제철 과일", "마트")
            expect(notifications).to_contain_text("제철 과일", timeout=15000)
            notifications.get_by_role("button", name="알림 확인").click()
            expect(notifications).to_be_hidden()
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "shared shopping groups, peer notifications, purchase, and personal-ledger isolation")
