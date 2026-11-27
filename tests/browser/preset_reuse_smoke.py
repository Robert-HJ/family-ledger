"""Save and reuse a favorite on a selected calendar day in Chromium."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from web_smoke import main, register


FIRST = "2025-11-01"
SECOND = "2025-11-02"


def select_day(page, date, *, touch=False):
    day = page.locator(f"#ledger-day-{date}")
    if touch:
        day.tap()
    else:
        day.press("Enter")
    expect(day).to_have_attribute("aria-pressed", "true")


def lose_first_response(page, endpoint):
    posts = []

    def handle(route):
        if route.request.method != "POST":
            route.continue_()
            return
        posts.append(route.request.post_data_json)
        if len(posts) == 1:
            response = route.fetch()
            assert response.status == 201, response.text()
            route.abort()
        else:
            route.continue_()

    page.route(f"**/api/{endpoint}", handle)
    return posts


def verify(base):
    with sync_playwright() as playwright:
        config = {"headless": True}
        if chromium := (os.environ.get("CHROMIUM") or shutil.which("chromium")):
            config["executable_path"] = chromium
        browser = playwright.chromium.launch(**config)
        try:
            owner = browser.new_page(viewport={"width": 1200, "height": 850})
            member = browser.new_page(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True)
            errors = []
            for page in owner, member:
                page.set_default_timeout(7000)
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base)
            register(owner, "첫째", "preset-owner@example.com")
            owner.locator("#members-nav").click()
            owner.locator("#create-invite").click()
            expect(owner.locator("#invite-code")).not_to_be_empty()
            register(member, "둘째", "preset-member@example.com", invite=owner.locator("#invite-code").input_value())
            owner.locator("#ledger-nav").click()
            owner.locator("#month").fill(FIRST[:7])
            expect(owner.locator("#out-total")).to_have_text("0원")
            owner.locator('[data-view="calendar"]').press("Enter")
            select_day(owner, FIRST)
            owner.locator("#new-entry").press("Enter")
            expect(owner.locator("#entry-date")).to_have_value(FIRST)
            owner.locator("#entry-amount").fill("35000")
            owner.locator("#entry-category").fill("식비")
            owner.locator("#entry-account").fill("생활비 카드")
            owner.locator("#entry-memo").fill("장보기")
            owner.locator("#entry-extra summary").click()
            owner.locator("#entry-merchant").fill("마트")
            owner.locator("#entry-payer").select_option(label="둘째")
            owner.locator("#entry-tag").fill("주간 장보기")
            owner.locator("#save-entry").click()
            expect(owner.locator("#out-total")).to_have_text("35,000원")

            favorite_posts = lose_first_response(owner, "presets")
            owner.get_by_role("button", name="장보기 수정").press("Enter")
            owner.get_by_text("자주 쓰는 거래로 저장", exact=True).click()
            expect(owner.get_by_label("항목 이름")).to_have_value("마트")
            owner.get_by_role("button", name="항목 저장", exact=True).click()
            expect(owner.locator("#preset-save-error")).to_be_in_viewport()
            owner.locator("#close-dialog").press("Enter")
            owner.get_by_role("button", name="장보기 수정").press("Enter")
            owner.get_by_text("자주 쓰는 거래로 저장", exact=True).click()
            owner.get_by_label("항목 이름").press("Enter")
            expect(owner.get_by_text("자주 쓰는 거래에 저장했습니다.", exact=True)).to_be_visible()
            assert len(favorite_posts) == 2 and favorite_posts[0] == favorite_posts[1], favorite_posts
            assert {"transaction_date", "payer_id", "original_entry_id"}.isdisjoint(favorite_posts[0]), favorite_posts
            saved = owner.request.get(base + "/api/presets").json()
            assert len(saved) == 1, saved
            assert saved[0]["merchant"] == "마트" and saved[0]["tags"] == ["주간 장보기"], saved

            member.locator("#month").fill(SECOND[:7])
            expect(member.locator("#out-total")).to_have_text("35,000원")
            member.locator('[data-view="calendar"]').tap()
            select_day(member, SECOND, touch=True)
            member.locator("#new-entry").tap()
            expect(member.locator("#entry-date")).to_have_value(SECOND)
            member.get_by_text("자주 쓰는 거래 불러오기", exact=True).tap()
            picker = member.get_by_role("combobox", name="자주 쓰는 거래 선택")
            expect(picker.locator("option")).to_have_count(2)
            picker.select_option(saved[0]["id"])
            expect(member.locator("#entry-date")).to_have_value(SECOND)
            expect(member.locator("#entry-amount")).to_have_value("35000")
            expect(member.locator("#entry-amount")).to_be_focused()
            expect(member.locator("#entry-category")).to_have_value("식비")
            expect(member.locator("#entry-account")).to_have_value("생활비 카드")
            expect(member.locator("#entry-payer")).to_have_value("")
            expect(member.locator("#entry-merchant")).to_have_value("마트")
            expect(member.locator("#entry-tags")).to_contain_text("#주간 장보기")
            expect(member.locator("#save-entry")).to_be_in_viewport()

            entry_posts = lose_first_response(member, "entries")
            member.locator("#entry-amount").fill("28000")
            member.locator("#save-entry").tap()
            expect(member.locator("#entry-error")).to_be_visible()
            member.locator("#save-entry").tap()
            expect(member.locator("#out-total")).to_have_text("63,000원")
            assert len(entry_posts) == 2 and entry_posts[0] == entry_posts[1], entry_posts
            assert {"payer_id", "original_entry_id"}.isdisjoint(entry_posts[0]), entry_posts
            expect(member.locator(f"#ledger-day-{SECOND}")).to_have_attribute("aria-pressed", "true")
            expect(member.locator(".entry-value")).to_have_text("28,000원")

            owner.locator("#close-dialog").click()
            owner.locator("#refresh").press("Enter")
            expect(owner.locator("#out-total")).to_have_text("63,000원")
            expect(owner.locator(".entry-value")).to_have_text("35,000원")
            select_day(owner, SECOND)
            expect(owner.locator(".entry-value")).to_have_text("28,000원")
            owner.locator('[data-view="category"]').press("Enter")
            expect(owner.get_by_role("button", name="식비 63,000원")).to_be_visible()
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "favorite reuse on a selected day with idempotent saves")
