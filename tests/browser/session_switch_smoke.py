"""Exercise protected stale tabs against a shared browser cookie jar."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from web_smoke import main


FAMILY_A = "첫 번째 장부"
FAMILY_B = "두 번째 장부"
EMAIL_A = "first-context@example.test"
EMAIL_B = "second-context@example.test"
PASSWORD = "Test-only-password"
DRAFT = "이전 장부에 쓰던 초안"


def create_family(page, base, email, name):
    response = page.request.post(base + "/api/auth/register", data={
        "email": email, "password": PASSWORD, "name": name, "household_name": name,
    })
    assert response.status == 201, response.text()
    return response.json()


def cookie_login(page, base, email):
    response = page.request.post(base + "/api/auth/login", data={"email": email, "password": PASSWORD})
    assert response.ok, response.text()


def login_form(page, email):
    page.get_by_label("이메일", exact=True).fill(email)
    page.get_by_label("비밀번호", exact=True).fill(PASSWORD)
    page.locator("#auth-submit").click()


def open_ledger(tab, url, family):
    tab.goto(url)
    expect(tab.locator("#house-title")).to_have_text(family)
    expect(tab.locator("#out-total")).to_have_text("0원")


def draft_entry(tab, memo):
    tab.locator("#new-entry").click()
    tab.locator("#entry-account").fill("가상 계좌")
    tab.locator("#entry-category").fill("식비")
    tab.locator("#entry-amount").fill("2000")
    tab.locator("#entry-memo").fill(memo)


def verify_rejected_submit(browser, base, first_identity):
    with browser.new_context() as context:
        old_tab = context.new_page()
        # Simulate a suspended tab that has missed every notification before
        # attempting to submit. The authenticated endpoint must still reject it.
        old_tab.add_init_script("""
            const onWindow = window.addEventListener.bind(window);
            window.addEventListener = (type, ...args) => {
              if (!["storage", "focus", "pageshow"].includes(type)) onWindow(type, ...args);
            };
            const onDocument = document.addEventListener.bind(document);
            document.addEventListener = (type, ...args) => {
              if (type !== "visibilitychange") onDocument(type, ...args);
            };
        """)
        cookie_login(old_tab, base, EMAIL_A)
        open_ledger(old_tab, base, FAMILY_A)
        draft_entry(old_tab, DRAFT)
        month = old_tab.locator("#month").input_value()
        old_tab.evaluate("history.replaceState(null, '', '/?preset=old-household-shortcut')")

        second_tab = context.new_page()
        cookie_login(second_tab, base, EMAIL_B)
        expect(old_tab.locator("#house-title")).to_have_text(FAMILY_A)
        with old_tab.expect_response(lambda response: response.url.endswith("/api/entries") and
                                     response.request.method == "POST") as rejected:
            old_tab.locator("#save-entry").click()
        assert rejected.value.status == 409, rejected.value.text()
        assert rejected.value.headers.get("x-ledger-context-changed") == "1"
        assert rejected.value.request.header_value("x-ledger-context") == first_identity
        expect(old_tab).to_have_url(base + "/")
        expect(old_tab.locator("#house-title")).to_have_text(FAMILY_B)
        expect(old_tab.locator("#entry-dialog")).to_be_hidden()
        assert old_tab.request.get(base + "/api/entries?month=" + month).json() == []

        with browser.new_context() as original:
            first = original.new_page()
            cookie_login(first, base, EMAIL_A)
            assert first.request.get(base + "/api/entries?month=" + month).json() == []

        draft_entry(old_tab, "다시 확인하고 입력")
        with old_tab.expect_request(lambda request: request.url.endswith("/api/entries") and
                                    request.method == "POST") as saved:
            old_tab.locator("#save-entry").click()
        expect(old_tab.locator("#out-total")).to_have_text("2,000원")
        rows = old_tab.request.get(base + "/api/entries?month=" + month).json()
        assert [row["memo"] for row in rows] == ["다시 확인하고 입력"], rows

        def retry_with_changed_content(route):
            body = route.request.post_data_json
            body["client_id"] = saved.value.post_data_json["client_id"]
            route.continue_(post_data=body)

        old_tab.route("**/api/entries", retry_with_changed_content)
        draft_entry(old_tab, "일반 저장 충돌")
        with old_tab.expect_response(lambda response: response.url.endswith("/api/entries") and
                                     response.request.method == "POST") as conflict:
            old_tab.locator("#save-entry").click()
        assert conflict.value.status == 409 and "x-ledger-context-changed" not in conflict.value.headers
        expect(old_tab.locator("#entry-error")).to_be_visible()
        expect(old_tab.locator("#entry-memo")).to_have_value("일반 저장 충돌")
        expect(old_tab.locator("#house-title")).to_have_text(FAMILY_B)


def verify_broadcast(browser, base):
    with browser.new_context() as context:
        first = context.new_page()
        second = context.new_page()
        cookie_login(first, base, EMAIL_A)
        open_ledger(first, base, FAMILY_A)
        open_ledger(second, base, FAMILY_A)
        draft_entry(first, DRAFT)
        with first.expect_response(base + "/api/me") as unchanged:
            second.evaluate("async () => (await import('/session.js')).signalLedgerSessionChange()")
        assert unchanged.value.ok
        expect(first.locator("#entry-dialog")).to_be_visible()
        expect(first.locator("#entry-memo")).to_have_value(DRAFT)
        second.locator("#logout").click()
        expect(second.locator("#auth-submit")).to_be_visible()
        expect(first.locator("#entry-dialog")).to_be_hidden()
        login_form(second, EMAIL_B)
        expect(second.locator("#house-title")).to_have_text(FAMILY_B)
        expect(first.locator("#house-title")).to_have_text(FAMILY_B)
        expect(first.get_by_text(DRAFT, exact=True)).to_have_count(0)


def verify_restored_tab(browser, base):
    with browser.new_context() as context:
        first = context.new_page()
        second = context.new_page()
        cookie_login(first, base, EMAIL_A)
        open_ledger(first, base, FAMILY_A)
        draft_entry(first, DRAFT)
        restore = """dispatchEvent(new PageTransitionEvent("pageshow", {persisted: true}))"""
        held = []

        def hold(route):
            held.append(route)
            first.evaluate("(count) => { window.heldProfileRequests = count; }", len(held))

        first.route("**/api/me", hold)
        with first.expect_request(lambda request: request.url.endswith("/api/me")):
            first.evaluate(restore)
        expect(first.locator("#workspace")).to_be_hidden()
        expect(first.locator("#entry-dialog")).to_be_hidden()
        first.wait_for_function("window.heldProfileRequests === 1", polling=25, timeout=3000)
        held.pop().continue_()
        first.unroute("**/api/me", hold)
        expect(first.locator("#entry-dialog")).to_be_visible()
        expect(first.locator("#entry-memo")).to_have_value(DRAFT)

        def offline(route):
            route.abort("internetdisconnected")

        first.route("**/api/me", offline)
        first.evaluate("""dispatchEvent(new PageTransitionEvent("pagehide", {persisted: true}))""")
        expect(first.locator("#workspace")).to_be_hidden()
        expect(first.locator("#entry-dialog")).to_be_hidden()
        first.evaluate(restore)
        retry = first.get_by_role("button", name="다시 확인")
        expect(retry).to_be_enabled()
        expect(first.locator("#workspace")).to_be_hidden()
        expect(first.locator("#entry-dialog")).to_be_hidden()
        expect(first.locator("#entry-memo")).to_have_value(DRAFT)
        first.unroute("**/api/me", offline)
        retry.click()
        expect(first.locator("#entry-dialog")).to_be_visible()
        expect(first.locator("#entry-memo")).to_have_value(DRAFT)

        first.route("**/api/me", offline)
        first.evaluate(restore)
        expect(retry).to_be_enabled()
        first.unroute("**/api/me", offline)
        first.evaluate("""dispatchEvent(new Event("online"))""")
        expect(first.locator("#entry-dialog")).to_be_visible()
        expect(first.locator("#entry-memo")).to_have_value(DRAFT)

        # Hold an actual same-identity focus response so restoration has to
        # issue its own request with the cookie that replaced it.
        first.evaluate("""() => {
            const originalFetch = window.fetch.bind(window);
            let delayed = false;
            window.fetch = (path, options) => {
                const result = originalFetch(path, options);
                if (path !== "/api/me" || delayed) return result;
                delayed = true;
                return result.then(response => new Promise(() => {
                    window.heldFocusResponse = response.status;
                }));
            };
            Object.defineProperty(document, "visibilityState", {value: "hidden"});
            dispatchEvent(new Event("focus"));
        }""")
        first.wait_for_function("window.heldFocusResponse === 200", polling=25, timeout=3000)
        cookie_login(second, base, EMAIL_B)
        with first.expect_response(lambda response: response.url.endswith("/api/me") and
                                   response.headers.get("x-ledger-context-changed") == "1", timeout=3000):
            first.evaluate(restore)
        expect(first.locator("#house-title")).to_have_text(FAMILY_B)
        expect(first.locator("#entry-dialog")).to_be_hidden()


def verify(base):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
        try:
            with browser.new_context() as setup:
                page = setup.new_page()
                first = create_family(page, base, EMAIL_A, FAMILY_A)
                create_family(page, base, EMAIL_B, FAMILY_B)
            verify_rejected_submit(browser, base, first["id"] + "/" + first["household_id"])
            verify_broadcast(browser, base)
            verify_restored_tab(browser, base)
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "cross-tab identity, stale submission and suspended-page recovery")
