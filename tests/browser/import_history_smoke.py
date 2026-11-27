"""Recover personal Excel import history from a fresh browser profile."""

import os
import shutil

from playwright.sync_api import Error, expect, sync_playwright

from excel_formats_smoke import fingerprint
from web_smoke import exchange_workbook, main, open_exchange_workbook, register, submit_exchange


OWNER_EMAIL = "import-history-owner@example.test"


def open_history(page, base):
    page.goto(base + "/tools/#exchange")
    return page.get_by_role("region", name="엑셀 가져오기 기록")


def create_imports(page, base):
    for day in range(1, 20):
        rows = [{"row": 2, "transaction_date": f"2025-02-{day:02d}", "kind": "expense", "account": "카드",
                 "category": "식비", "amount_krw": 1000, "counter_account": "", "memo": ""}]
        preview = page.request.post(base + "/api/exchange/preview", data={
            "source": fingerprint(rows), "rows": rows,
        })
        assert preview.ok, preview.text()
        commit = page.request.post(base + "/api/exchange/commit", data={
            "preview_id": preview.json()["preview_id"], "rows": [2],
        })
        assert commit.ok and commit.json()["added"] == 1, commit.text()


def verify_inflight_history(browser, base):
    with browser.new_context() as context:
        control = context.new_page()
        control.goto(base)
        register(control, "첫째", "import-history-tab-owner@example.test")
        control.locator("#members-nav").click()
        control.locator("#create-invite").click()
        expect(control.locator("#invite-code")).to_be_visible()
        token = control.locator("#invite-code").input_value()

        stale = context.new_page()
        history = open_history(stale, base)
        rows = open_exchange_workbook(stale, exchange_workbook(7300, "LOCAL_ONLY_STALE_TAB"))
        rows.nth(0).get_by_role("checkbox").check()
        submit_exchange(stale)
        expect(history.get_by_role("listitem")).to_have_count(1)

        history_url = base + "/api/exchange/batches"
        held_history = []

        def hold_history(route):
            held_history.append(route)
            stale.evaluate("window.heldHistory = true")

        stale.route(history_url, hold_history)
        history.get_by_role("button", name="기록 새로고침").click()
        stale.wait_for_function("window.heldHistory === true")
        route = held_history.pop()
        response = route.fetch()
        assert response.json()["batches"][0]["first_date"] == "2025-01-01"
        profile_url = base + "/api/me"
        held_profile = []
        stale.route(profile_url, lambda route: held_profile.append(route))

        with stale.expect_request(profile_url):
            control.locator("#logout").click()
        expect(control.locator("#auth-submit")).to_be_visible()
        shield = stale.get_by_role("dialog", name="가계부 로그인 확인")
        expect(shield).to_be_visible()
        with stale.expect_event("requestfailed", predicate=lambda request: request.url == profile_url):
            register(control, "둘째", "import-history-tab-member@example.test", invite=token)

        with stale.expect_response(history_url):
            route.fulfill(response=response)
        expect(shield).to_be_visible()
        expect(stale.locator("#import-batches")).to_be_hidden()
        expect(history).to_have_count(0)

        stale.unroute(profile_url)
        for probe in reversed(held_profile):
            try:
                probe.continue_()
            except Error:
                # A newer account signal may already have canceled this request.
                if probe.request.failure is None:
                    raise
        expect(stale.locator("#house-title")).to_have_text("예시 가족")
        stale.unroute(history_url)
        expect(open_history(stale, base)).to_contain_text("가져오기 기록이 없습니다")


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(executable_path=chromium)
        try:
            original = browser.new_context()
            page = original.new_page()
            page.goto(base)
            register(page, "첫째", OWNER_EMAIL)
            page.locator("#members-nav").click()
            page.locator("#create-invite").click()
            expect(page.locator("#invite-code")).to_be_visible()
            token = page.locator("#invite-code").input_value()

            page.goto(base + "/tools/#exchange")
            workbook = exchange_workbook(7300, "LOCAL_ONLY_UNSENT_MEMO")
            rows = open_exchange_workbook(page, workbook)
            rows.nth(0).get_by_role("checkbox").check()

            def lose_commit_response(route):
                response = route.fetch()
                assert response.ok and response.json()["added"] == 1, response.text()
                route.abort("connectionreset")

            page.route(base + "/api/exchange/commit", lose_commit_response)
            with page.expect_event("requestfailed", predicate=lambda request: request.url.endswith("/exchange/commit")):
                submit_exchange(page)
            expect(page.locator("#import-result")).to_contain_text("가져오기 결과를 확인하지 못했습니다")
            page.close()

            reopened = original.new_page()
            history = open_history(reopened, base)
            expect(history.get_by_role("listitem")).to_have_count(1)
            rows = open_exchange_workbook(reopened, workbook)
            reopened.locator("#select-ready").click()
            submit_exchange(reopened)
            expect(rows.nth(0)).to_contain_text("가져온 거래")
            expect(rows.nth(0).get_by_role("checkbox")).to_be_disabled()
            expect(rows.nth(1).get_by_role("checkbox")).to_be_checked()
            submit_exchange(reopened)
            expect(history.get_by_role("listitem")).to_have_count(2)
            original.close()

            fresh = browser.new_page(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True)
            fresh.goto(base)
            fresh.get_by_label("이메일", exact=True).fill(OWNER_EMAIL)
            fresh.get_by_label("비밀번호", exact=True).fill("Test-only-password")
            fresh.locator("#auth-submit").click()
            expect(fresh.locator("#house-title")).to_have_text("예시 가족")
            posted = []
            fresh.on("request", lambda request: posted.append(request.url) if request.method == "POST" else None)
            history = open_history(fresh, base)
            batches = history.get_by_role("listitem")
            expect(batches).to_have_count(2)
            expect(batches.nth(0)).to_contain_text("2025-01-02")
            expect(batches.nth(1)).to_contain_text("2025-01-01")
            assert not posted, "Reading history must not submit the workbook"
            assert fresh.locator('input[type="file"]').evaluate("(input) => input.files.length") == 0

            member = browser.new_page()
            member.goto(base)
            register(member, "둘째", "import-history-member@example.test", invite=token)
            member_history = open_history(member, base)
            expect(member_history).to_contain_text("가져오기 기록이 없습니다")
            expect(member_history.get_by_role("button", name="가져오기 되돌리기")).to_have_count(0)

            undo = batches.first.get_by_role("button", name="가져오기 되돌리기")
            fresh.once("dialog", lambda dialog: dialog.dismiss())
            undo.click()
            expect(undo).to_be_enabled()
            assert not posted, "Declining confirmation must not undo the batch"
            fresh.once("dialog", lambda dialog: dialog.accept())
            undo.click()
            expect(history).to_contain_text("1건을 되돌렸습니다")
            fresh.reload()
            expect(batches.first).to_contain_text("되돌림")
            expect(batches.first).to_contain_text("2025-01-02")
            expect(batches.first.get_by_role("button", name="가져오기 되돌리기")).to_have_count(0)
            expect(batches.nth(1).get_by_role("button", name="가져오기 되돌리기")).to_be_visible()
            summary = fresh.request.get(base + "/api/summary?month=2025-01").json()
            assert summary["transaction_count"] == 1 and summary["net_expense_krw"] == 2000, summary

            create_imports(fresh, base)
            fresh.route(base + "/api/exchange/batches", lambda route: route.abort(), times=1)
            refresh = history.get_by_role("button", name="기록 새로고침")
            refresh.click()
            expect(history).to_contain_text("가져오기 기록을 불러오지 못했습니다")
            expect(batches).to_have_count(2)
            refresh.click()
            expect(batches).to_have_count(20)
            expect(batches.last).to_contain_text("되돌림")
            more = history.get_by_role("button", name="이전 기록 더 보기")
            more.click()
            expect(batches).to_have_count(21)
            expect(batches.last).to_contain_text("2025-01-01")
            expect(more).to_be_hidden()
            verify_inflight_history(browser, base)
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "personal Excel import history after a lost reply and a fresh login")
