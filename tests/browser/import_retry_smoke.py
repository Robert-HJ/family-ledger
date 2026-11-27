"""Retry selected workbook rows after confirmed and uncertain import attempts."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from web_smoke import exchange_workbook, main, open_exchange_workbook, register, submit_exchange


def open_import(page, base, workbook):
    page.goto(base + "/tools/#exchange")
    expect(page.locator("#import-history-refresh")).to_be_enabled()
    return open_exchange_workbook(page, workbook)


def select(rows, *indexes):
    for index in indexes:
        rows.nth(index).get_by_role("checkbox").check()


def preview_submission(page):
    return page.expect_request(lambda request: request.url.endswith("/api/exchange/preview") and request.method == "POST")


def commit_reply(page):
    return page.expect_response(lambda response: response.url.endswith("/api/exchange/commit") and
                                response.request.method == "POST")


def lose_commit_reply(route):
    response = route.fetch()
    assert response.ok and response.json()["added"] == 1, response.text()
    route.abort("connectionreset")


def verify_separate_retry(browser, base, *, lost_reply):
    with browser.new_context() as context:
        page = context.new_page()
        page.goto(base)
        register(page, "첫째", f"separate-retry-{lost_reply}@example.test")
        manual = page.request.post(base + "/api/entries", data={
            "client_id": "ordinary", "transaction_date": "2025-01-01", "kind": "expense",
            "amount_krw": 2000, "category": "식비", "account": "카드", "memo": "가상 식사",
        })
        assert manual.ok, manual.text()
        workbook = exchange_workbook(7300, "LOCAL_ONLY_UNSELECTED")
        rows = open_import(page, base, workbook)
        select(rows, 1)
        history_requests = []
        page.route("**/api/exchange/batches", lambda route: history_requests.append(route), times=1)
        with preview_submission(page) as original, page.expect_request("**/api/exchange/batches"):
            submit_exchange(page)
        expect(page.locator("#preview")).to_be_hidden()
        original_source = original.value.post_data_json["source"]

        # Start opening the workbook as soon as the post-commit history can resume.
        expect(page.get_by_label("엑셀 파일")).to_be_disabled()
        expect(page.get_by_role("button", name="미리보기", exact=True)).to_be_disabled()
        history_requests.pop().continue_()
        rows = open_exchange_workbook(page, workbook)
        expect(page.locator("#import-batches li")).to_have_count(1)
        select(rows, 0)
        submit_exchange(page)
        expect(rows.nth(0)).to_contain_text("중복 가능성")
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#separate-import").click()
        select(rows, 0)
        if lost_reply:
            page.route("**/api/exchange/commit", lose_commit_reply)
        else:
            page.route("**/api/exchange/commit", lambda route: route.continue_(
                post_data={**route.request.post_data_json, "preview_id": "00000000000000000000000000000000"}
            ))
        with preview_submission(page) as attempted:
            if lost_reply:
                submit_exchange(page)
            else:
                with commit_reply(page) as rejected:
                    submit_exchange(page)
                assert rejected.value.status == 404
        expected_notice = page.locator("#import-feedback" if lost_reply else "#notice")
        expect(expected_notice).to_contain_text("결과를 확인하지 못했습니다" if lost_reply else "미리보기가 만료")
        alternate = attempted.value.post_data_json
        assert alternate["separate"] and alternate["source"] != original_source
        assert [row["row"] for row in alternate["rows"]] == [2]
        assert "LOCAL_ONLY" not in attempted.value.post_data
        page.close()

        page = context.new_page()
        rows = open_import(page, base, workbook)
        select(rows, 0)
        with preview_submission(page) as recovery:
            submit_exchange(page)
        expect(rows.nth(0)).to_contain_text("가져온 거래" if lost_reply else "중복 가능성")
        assert recovery.value.post_data_json["source"] == (alternate["source"] if lost_reply else original_source)
        expect(rows.nth(0).get_by_role("checkbox")).not_to_be_checked()
        if lost_reply:
            expect(rows.nth(0).get_by_role("checkbox")).to_be_disabled()
        else:
            expect(rows.nth(0).get_by_role("checkbox")).to_be_enabled()

        # A separate attempt must leave the earlier workbook subset recognized.
        select(rows, 1)
        with preview_submission(page) as previous:
            submit_exchange(page)
        expect(rows.nth(1)).to_contain_text("가져온 거래")
        assert previous.value.post_data_json["source"] == original_source
        summary = page.request.get(base + "/api/summary?month=2025-01").json()
        assert (summary["transaction_count"], summary["net_expense_krw"]) == (
            (3, 11300) if lost_reply else (2, 9300)
        ), summary


def verify_regular_retry(browser, base):
    with browser.new_context() as context:
        page = context.new_page()
        page.goto(base)
        register(page, "첫째", "regular-retry@example.test")
        workbook = exchange_workbook(7300, "LOCAL_ONLY_UNSELECTED")
        rows = open_import(page, base, workbook)
        select(rows, 0)
        page.route("**/api/exchange/commit", lose_commit_reply)
        with preview_submission(page) as original:
            submit_exchange(page)
        expect(page.locator("#import-feedback")).to_contain_text("결과를 확인하지 못했습니다")
        page.close()

        page = context.new_page()
        rows = open_import(page, base, workbook)
        select(rows, 0, 1)
        with preview_submission(page) as recovery:
            submit_exchange(page)
        expect(rows.nth(0)).to_contain_text("가져온 거래")
        expect(rows.nth(0).get_by_role("checkbox")).to_be_disabled()
        expect(rows.nth(1).get_by_role("checkbox")).to_be_checked()
        assert recovery.value.post_data_json["source"] == original.value.post_data_json["source"]
        submit_exchange(page)
        expect(page.locator("#preview")).to_be_hidden()
        summary = page.request.get(base + "/api/summary?month=2025-01").json()
        assert (summary["transaction_count"], summary["net_expense_krw"]) == (2, 9300), summary


def verify(base):
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
        try:
            verify_separate_retry(browser, base, lost_reply=True)
            verify_separate_retry(browser, base, lost_reply=False)
            verify_regular_retry(browser, base)
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "offline Excel import retries and recognition of prior selections")
