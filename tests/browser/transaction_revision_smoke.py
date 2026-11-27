"""Protect an author's app edits and deletes against another device's newer save."""

import os
import re
import shutil
from datetime import date, timedelta
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import expect, sync_playwright

from web_smoke import main, record, register


def login(page, base):
    page.goto(base)
    page.get_by_label("이메일", exact=True).fill("owner@example.com")
    page.get_by_label("비밀번호", exact=True).fill("Test-only-password")
    page.locator("#auth-submit").click()
    expect(page.locator("#house-title")).to_have_text("예시 가족")


def open_expense(page, memo="장보기", amount="35000"):
    page.get_by_role("button", name=f"{memo} 수정").click()
    expect(page.locator("#entry-amount")).to_have_value(amount)


def save(page):
    with page.expect_response(lambda response: response.request.method == "PATCH") as info:
        page.locator("#save-entry").click()
    return info.value


def delete(page):
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_response(lambda response: response.request.method == "DELETE") as info:
        page.locator("#delete-entry").click()
    return info.value


def check_total(page, base, month, total):
    response = page.request.get(urljoin(base, f"/api/summary?month={month}"))
    assert response.ok, response.text()
    assert response.json()["net_expense_krw"] == total, response.text()


def verify_missing_snapshot_revision(desktop, mobile, base, month):
    # Simulate a list response from an older server. The writes and detail
    # reload, if sent, still go to the real service.
    def omit_revision(route):
        response = route.fetch()
        entries = response.json()
        for entry in entries:
            entry.pop("revision")
        route.fulfill(response=response, json=entries)

    def is_listing(url):
        return urlsplit(url).path == "/api/entries"

    writes = []

    def observe_write(request):
        if request.method in ("PATCH", "DELETE"):
            writes.append(request.method)

    mobile.on("request", observe_write)
    record(desktop, "expense", 25000, "식비", "생활비 카드", memo="버전 확인")
    mobile.route(is_listing, omit_revision)
    mobile.locator("#refresh").click()
    open_expense(mobile, "버전 확인", "25000")
    expect(mobile.locator("#entry-conflict")).to_be_visible()
    expect(mobile.locator("#delete-entry")).to_be_disabled()
    expect(mobile.locator("#save-entry")).to_be_disabled()
    mobile.locator("#entry-memo").fill("버전이 없는 목록으로 작성한 초안")
    mobile.evaluate("document.querySelector('#entry-form').requestSubmit()")
    check_total(mobile, base, month, 25000)
    assert not writes, writes
    mobile.unroute(is_listing, omit_revision)
    mobile.get_by_role("button", name="최신 거래 내용으로 바꾸기").click()
    expect(mobile.locator("#entry-memo")).to_have_value("버전 확인")
    expect(mobile.locator("#save-entry")).to_be_enabled()


def verify(base):
    with sync_playwright() as playwright:
        options = {"headless": True}
        if chromium := (os.environ.get("CHROMIUM") or shutil.which("chromium")):
            options["executable_path"] = chromium
        browser = playwright.chromium.launch(**options)
        try:
            desktop = browser.new_page(viewport={"width": 1200, "height": 850})
            mobile = browser.new_page(viewport={"width": 320, "height": 700}, is_mobile=True, has_touch=True)
            errors = []
            for page in (desktop, mobile):
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.set_default_timeout(7000)

            desktop.goto(base)
            register(desktop, "첫째", "owner@example.com")
            record(desktop, "expense", 35000, "식비", "생활비 카드", memo="장보기")
            login(mobile, base)
            open_expense(desktop)
            open_expense(mobile)
            original_date = date.fromisoformat(desktop.locator("#entry-date").input_value())
            original_month = original_date.isoformat()[:7]
            desktop.locator("#entry-amount").fill("30000")
            first = save(desktop)
            assert first.ok, first.text()
            mobile.locator("#entry-memo").fill("다른 기기의 메모 초안")
            stale = save(mobile)
            check_total(desktop, base, original_month, 30000)
            assert stale.status == 412, stale.text()
            token = first.request.header_value("if-match")
            assert re.fullmatch(r'"[0-9a-f]{64}"', token or ""), token
            assert stale.request.header_value("if-match") == token
            expect(mobile.locator("#entry-dialog")).to_be_visible()
            expect(mobile.locator("#entry-memo")).to_have_value("다른 기기의 메모 초안")
            expect(mobile.locator("#entry-amount")).to_have_value("35000")
            expect(mobile.locator("#entry-conflict")).to_be_visible()
            expect(mobile.locator("#save-entry")).to_be_disabled()
            expect(mobile.locator("#delete-entry")).to_be_disabled()
            expect(mobile.locator("#out-total")).to_have_text("30,000원")
            assert mobile.evaluate("document.documentElement.scrollWidth === window.innerWidth")

            latest = mobile.get_by_role("button", name="최신 거래 내용으로 바꾸기")
            latest.click()
            expect(mobile.locator("#entry-amount")).to_have_value("30000")
            expect(mobile.locator("#entry-memo")).to_have_value("장보기")
            mobile.locator("#entry-memo").fill("확인한 메모")
            corrected = save(mobile)
            assert corrected.ok, corrected.text()
            assert corrected.request.header_value("if-match") != token
            expect(mobile.locator("#entry-dialog")).to_be_hidden()
            check_total(desktop, base, original_month, 30000)

            desktop.locator("#refresh").click()
            open_expense(desktop, "확인한 메모", "30000")
            open_expense(mobile, "확인한 메모", "30000")
            moved_date = (original_date.replace(day=28) + timedelta(days=4)).replace(day=1).isoformat()
            desktop.locator("#entry-date").fill(moved_date)
            moved = save(desktop)
            assert moved.ok, moved.text()
            stale = delete(mobile)
            assert stale.status == 412, stale.text()
            assert stale.request.header_value("if-match") == moved.request.header_value("if-match")
            check_total(desktop, base, original_month, 0)
            check_total(desktop, base, moved_date[:7], 30000)
            expect(mobile.locator("#entry-date")).to_have_value(original_date.isoformat())

            def drop_reply(route):
                route.abort()

            details = urlsplit(moved.url).path
            mobile.route("**" + details, drop_reply, times=1)
            latest.click()
            expect(mobile.locator("#entry-error")).to_be_visible()
            expect(mobile.locator("#entry-date")).to_have_value(original_date.isoformat())
            expect(mobile.locator("#save-entry")).to_be_disabled()
            latest.click()
            expect(mobile.locator("#entry-date")).to_have_value(moved_date)
            expect(mobile.locator("#month")).to_have_value(moved_date[:7])
            expect(mobile.locator("#out-total")).to_have_text("30,000원")

            expect(desktop.locator("#entry-dialog")).to_be_hidden()
            open_expense(desktop, "확인한 메모", "30000")
            removed = delete(desktop)
            assert removed.status == 204, removed.text()
            mobile.locator("#entry-memo").fill("삭제 이후에도 남길 초안")
            stale = save(mobile)
            assert stale.status == 404 and urlsplit(stale.url).path == details, stale.text()
            expect(mobile.locator("#entry-conflict")).to_be_visible()
            expect(mobile.locator("#entry-memo")).to_have_value("삭제 이후에도 남길 초안")
            expect(mobile.locator("#save-entry")).to_be_disabled()
            expect(latest).to_be_hidden()
            expect(mobile.locator("#out-total")).to_have_text("0원")
            mobile.locator("#close-dialog").click()
            expect(mobile.get_by_role("button", name="확인한 메모 수정")).to_have_count(0)
            verify_missing_snapshot_revision(desktop, mobile, base, moved_date[:7])
            assert not errors, errors
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "stale transaction edits and deletes, draft preservation and explicit reload")
