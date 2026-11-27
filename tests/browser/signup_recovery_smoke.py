"""Exercise signup intent and uncertain signup outcomes in real Chromium."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from membership_smoke import invite
from web_smoke import main

PASSWORD = "Test-only-password"
REGISTER = "**/api/auth/register"


def signup(page, email, name, *, household=None, code=None):
    page.locator("#auth-switch").click()
    page.locator("#email").fill(email)
    page.locator("#password").fill(PASSWORD)
    page.locator("#person-name").fill(name)
    if code is None:
        page.locator("#house-name").fill(household)
    else:
        page.locator("#join-type").select_option("invite")
        page.locator("#join-code").fill(code)


def browser_auth_requests(page):
    requests = []
    page.on("request", lambda request: requests.append(request.url.rsplit("/", 1)[-1])
            if "/api/auth/" in request.url and request.method == "POST" else None)
    return requests


def enroll(page, household):
    page.locator("#auth-submit").click()
    expect(page.locator("#house-title")).to_have_text(household)


def open_login_confirmation(page, email, requests, *, use_enter=False):
    recovery = page.get_by_role("button", name="로그인으로 확인")
    expect(page.locator("#auth-error")).to_contain_text("결과를 확인하지 못했습니다")
    expect(recovery).to_be_visible()
    expect(recovery).to_have_class("primary full")
    expect(page.locator("#workspace")).to_be_hidden()
    before = list(requests)
    if use_enter:
        page.locator("#password").press("Enter")
    else:
        recovery.click()
    expect(page.locator("#auth-title")).to_have_text("로그인")
    expect(page.locator("#email")).to_have_value(email)
    expect(page.locator("#email")).to_have_attribute("readonly", "")
    expect(page.locator("#password")).to_be_focused()
    expect(page.locator("#password")).to_have_value(PASSWORD)
    assert requests == before


def submit_login(page, email):
    page.locator("#password").fill(PASSWORD)
    with page.expect_response("**/api/auth/login") as login:
        page.locator("#auth-submit").click()
    assert login.value.request.post_data_json["email"] == email
    return login.value.status


def drop_reply(route):
    page = route.request.frame.page
    for field in ("email", "password", "person-name", "join-type"):
        assert page.locator(f"#{field}").is_disabled(), field
    active_join_field = "join-code" if "invite_code" in route.request.post_data_json else "house-name"
    assert page.locator(f"#{active_join_field}").is_disabled(), active_join_field
    response = route.fetch(max_retries=0)
    assert response.status == 201
    route.abort("connectionreset")


def assert_members(page, base, expected):
    response = page.request.get(base + "/api/members")
    assert response.ok
    assert {(row["name"], row["role"]) for row in response.json()} == expected


def verify_blank_fields(browser, base):
    with browser.new_context() as context:
        page = context.new_page()
        requests = browser_auth_requests(page)
        page.goto(base)
        signup(page, "pending@example.test", "셋째", code=" \t  ")
        page.locator("#auth-submit").click()
        expect(page.locator("#join-code")).to_be_focused()
        expect(page.locator("#auth-error")).to_be_visible()
        expect(page.locator("#person-name")).to_have_value("셋째")
        expect(page.locator("#email")).to_have_value("pending@example.test")
        expect(page.locator("#password")).to_have_value(PASSWORD)
        assert requests == []

        page.locator("#join-type").select_option("new")
        page.locator("#person-name").fill(" ")
        page.locator("#house-name").fill(" ")
        for field, valid in (("person-name", "셋째"), ("house-name", "보류된 장부")):
            page.locator("#auth-submit").click()
            expect(page.locator(f"#{field}")).to_be_focused()
            expect(page.locator("#auth-error")).to_be_visible()
            assert requests == []
            page.locator(f"#{field}").fill(valid)


def verify_signup_flows(browser, base):
    with browser.new_page() as owner, browser.new_page() as other_owner:
        owner.goto(base)
        owner_email = "Owner@example.test"
        signup(owner, owner_email, "관리자", household="함께 쓰는 장부")
        owner_requests = browser_auth_requests(owner)
        owner.route(REGISTER, drop_reply, times=1)
        owner.locator("#auth-submit").click()
        open_login_confirmation(owner, owner_email, owner_requests, use_enter=True)
        # Autofill can programmatically change a read-only field. The request stays pinned.
        owner.locator("#email").evaluate("(field) => { field.value = 'unrelated@example.test'; }")
        assert submit_login(owner, owner_email) == 200
        expect(owner.locator("#house-title")).to_have_text("함께 쓰는 장부")
        assert owner_requests == ["register", "login"]

        other_owner.goto(base)
        signup(other_owner, "other-owner@example.test", "다른 관리자", household="다른 장부")
        enroll(other_owner, "다른 장부")
        used_code = invite(owner)
        owner.locator("#create-invite").click()
        expect(owner.locator("#invite-code")).not_to_have_value(used_code)
        unused_code = owner.locator("#invite-code").input_value()

        with browser.new_page(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True) as member:
            member.goto(base)
            email = "first-member@example.test"
            signup(member, email, "첫째", code=used_code)
            requests = browser_auth_requests(member)
            member.route(REGISTER, drop_reply, times=1)
            member.locator("#auth-submit").click()
            open_login_confirmation(member, email, requests)
            assert submit_login(member, email) == 200
            expect(member.locator("#house-title")).to_have_text("함께 쓰는 장부")
            expect(member.locator("#join-code")).to_have_value("")
            expect(member.locator("#person-name")).to_have_value("")
            assert requests == ["register", "login"]
            first_household = member.request.get(base + "/api/me").json()["household_id"]

        with browser.new_page() as member:
            member.goto(base)
            email = "second-member@example.test"
            signup(member, email, "둘째", code=used_code)
            requests = browser_auth_requests(member)

            with member.expect_response(REGISTER) as rejection:
                member.locator("#auth-submit").click()
            assert rejection.value.status == 410
            expect(member.locator("#auth-error")).to_contain_text("새 초대 코드")
            expect(member.locator("#join-code")).to_be_focused()
            expect(member.get_by_role("button", name="로그인으로 확인")).to_be_hidden()
            expect(member.locator("#workspace")).to_be_hidden()

            member.locator("#join-code").fill(unused_code)
            member.route(REGISTER, lambda route: route.abort("connectionreset"), times=1)
            member.locator("#auth-submit").click()
            open_login_confirmation(member, email, requests)
            assert submit_login(member, email) == 401
            member.locator("#email").evaluate("(field) => { field.value = 'unrelated@example.test'; }")
            member.locator("#auth-switch").click()
            expect(member.locator("#email")).to_be_editable()
            expect(member.locator("#join-type")).to_have_value("invite")
            expect(member.locator("#join-code")).to_have_value(unused_code)
            expect(member.locator("#person-name")).to_have_value("둘째")
            expect(member.locator("#email")).to_have_value(email)
            assert requests == ["register", "register", "login"]
            enroll(member, "함께 쓰는 장부")
            assert requests == ["register", "register", "login", "register"]
            assert member.request.get(base + "/api/me").json()["household_id"] == first_household

        assert_members(owner, base, {("관리자", "owner"), ("첫째", "member"), ("둘째", "member")})
        assert_members(other_owner, base, {("다른 관리자", "owner")})
        assert other_owner.request.get(base + "/api/me").json()["household_id"] != first_household


def malformed_signup_reply(route):
    response = route.fetch(max_retries=0)
    assert response.status == 201
    route.fulfill(response=response, json={**response.json(), "id": " "})


def verify_other_uncertain_responses(browser, base):
    with browser.new_page() as page:
        page.goto(base)
        email = "uncertain@example.test"
        signup(page, email, "확인하는 관리자", household="확인할 장부")
        requests = browser_auth_requests(page)
        page.route(REGISTER, lambda route: route.fulfill(status=502), times=1)
        page.locator("#auth-submit").click()
        expect(page.locator("#auth-error")).to_contain_text("결과를 확인하지 못했습니다")
        expect(page.get_by_role("button", name="로그인으로 확인")).to_be_visible()
        expect(page.locator("#workspace")).to_be_hidden()
        assert requests == ["register"]

        page.route(REGISTER, malformed_signup_reply, times=1)
        with page.expect_response(REGISTER):
            page.get_by_role("button", name="가입 다시 시도").click()
        session = page.request.get(base + "/api/me")
        assert session.ok
        open_login_confirmation(page, email, requests)

        malformed = {**session.json(), "household_id": "\t"}
        page.route("**/api/auth/login", lambda route: route.fulfill(status=200, json=malformed), times=1)
        assert submit_login(page, email) == 200
        expect(page.locator("#auth-error")).to_contain_text("로그인 결과를 확인하지 못했습니다")
        expect(page.locator("#workspace")).to_be_hidden()
        assert requests == ["register", "register", "login"]
        assert submit_login(page, email) == 200
        expect(page.locator("#house-title")).to_have_text("확인할 장부")
        assert requests == ["register", "register", "login", "login"]


def verify_stalled_response(browser, base):
    with browser.new_page() as page:
        page.clock.install()
        page.add_init_script("""
          const originalFetch = window.fetch;
          window.stalledAuthPosts = [];
          window.fetch = (path, options) => {
            const waitForAbort = fail => {
              options.signal?.addEventListener("abort", () => fail(options.signal.reason), {once: true});
            };
            if (path === "/api/auth/register") {
              window.stalledAuthPosts.push("register");
              const status = window.stalledAuthPosts.length === 1 ? 410 : 201;
              const body = new ReadableStream({
                start(stream) {
                  stream.enqueue(new TextEncoder().encode('{"detail":'));
                  waitForAbort(reason => stream.error(reason));
                }
              });
              return Promise.resolve(new Response(body, {status}));
            }
            if (path === "/api/auth/login") {
              window.stalledAuthPosts.push("login");
              return new Promise((resolve, reject) => waitForAbort(reject));
            }
            return originalFetch(path, options);
          };
        """)
        page.goto(base)
        email = "stalled@example.test"
        signup(page, email, "대기 중인 가족", code="synthetic-invite")
        page.locator("#auth-submit").click()
        page.wait_for_function("window.stalledAuthPosts.length === 1")
        page.clock.fast_forward(16_000)
        expect(page.locator("#auth-error")).to_contain_text("새 초대 코드")
        expect(page.locator("#join-code")).to_be_focused()
        expect(page.get_by_role("button", name="로그인으로 확인")).to_be_hidden()

        page.locator("#auth-submit").click()
        page.wait_for_function("window.stalledAuthPosts.length === 2")
        page.clock.fast_forward(16_000)
        open_login_confirmation(page, email, [])
        assert page.evaluate("window.stalledAuthPosts") == ["register", "register"]

        page.locator("#auth-submit").click()
        page.wait_for_function("window.stalledAuthPosts.length === 3")
        page.clock.fast_forward(16_000)
        expect(page.locator("#auth-error")).to_contain_text("로그인 결과를 확인하지 못했습니다")
        expect(page.locator("#auth-submit")).to_be_enabled()
        assert page.evaluate("window.stalledAuthPosts") == ["register", "register", "login"]


def verify(base):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
        try:
            verify_blank_fields(browser, base)
            verify_signup_flows(browser, base)
            verify_other_uncertain_responses(browser, base)
            verify_stalled_response(browser, base)
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "explicit signup intent, lost replies and credential-based recovery")
