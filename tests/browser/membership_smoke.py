"""Exercise confirmed self-service departure and rejoining in Chromium."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from web_smoke import main, record, register, tools_tab


def invite(page):
    page.locator("#members-nav").click()
    page.locator("#create-invite").click()
    code = page.locator("#invite-code")
    expect(code).not_to_be_empty()
    return code.input_value()


def verify(base):
    with sync_playwright() as playwright:
        options = {"headless": True}
        if chromium := (os.environ.get("CHROMIUM") or shutil.which("chromium")):
            options["executable_path"] = chromium
        browser = playwright.chromium.launch(**options)
        try:
            owner = browser.new_page(viewport={"width": 1200, "height": 850})
            member = browser.new_page(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True)
            second_session = browser.new_page()
            errors = []
            for page in (owner, member):
                page.set_default_timeout(7000)
                page.on("pageerror", lambda error: errors.append(str(error)))
            owner.goto(base)
            register(owner, "첫째", "one@example.com")
            join_code = invite(owner)
            member.goto(base)
            register(member, "둘째", "two@example.com", invite=join_code)
            record(member, "expense", 4000, "식비", "현금", memo="장보기")
            session = second_session.request.post(base + "/api/auth/login", data={
                "email": "two@example.com", "password": "Test-only-password",
            })
            assert session.ok

            owner.locator("#tools-nav").click()
            tools_tab(owner, "계정·가족")
            expect(owner.get_by_text("가구 관리자는 가구에서 나갈 수 없습니다.")).to_be_visible()
            expect(owner.get_by_role("button", name="이 가구 나가기")).to_have_count(0)

            member.locator("#tools-nav").click()
            tools_tab(member, "계정·가족")
            leave = member.locator("#leave-form")
            password = leave.get_by_label("현재 비밀번호")
            leave_button = leave.get_by_role("button", name="이 가구 나가기")
            password.fill("Test-only-password")
            member.once("dialog", lambda dialog: dialog.dismiss())
            leave_button.press("Enter")
            expect(leave).to_be_visible()
            assert second_session.request.get(base + "/api/me").ok

            password.fill("Wrong-password")
            member.once("dialog", lambda dialog: dialog.accept())
            leave_button.press("Enter")
            expect(member.locator("#notice")).to_contain_text("현재 비밀번호를 확인해 주세요")
            password.fill("Test-only-password")
            member.once("dialog", lambda dialog: dialog.accept())
            leave_button.press("Enter")
            expect(member.locator("#notice")).to_contain_text("가구에서 나왔습니다")
            expect(leave).to_be_hidden()
            assert second_session.request.get(base + "/api/me").status == 401

            owner.reload()
            expect(owner.locator("#members-list")).to_contain_text("첫째")
            expect(owner.locator("#members-list")).not_to_contain_text("둘째")
            owner.get_by_role("link", name="가계부").click()
            expect(owner.locator("#out-total")).to_have_text("4,000원")
            expect(owner.locator("#entry-list")).to_contain_text("둘째")
            fresh_code = invite(owner)
            member.get_by_role("link", name="가계부").click()
            register(member, "둘째", "two@example.com", invite=fresh_code)
            expect(member.locator("#out-total")).to_have_text("4,000원")
            expect(member.get_by_role("button", name="장보기 수정")).to_be_visible()
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "confirmed departure, session revocation and same-household rejoining")
