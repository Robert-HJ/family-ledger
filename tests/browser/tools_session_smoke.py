"""Exercise household changes with several real tabs sharing one login cookie."""

from csv import DictReader
import os
import shutil

from playwright.sync_api import expect, sync_playwright

from web_smoke import exchange_workbook, main, open_exchange_workbook, register


def prepare_asset(page, name):
    page.get_by_role("button", name="자산 추가").click()
    page.get_by_label("자산 이름").fill(name)
    page.get_by_label("자산 종류").select_option("bank")
    page.get_by_label("기초잔액 (원)").fill("12000")


def check_stale_response(response, profile):
    assert response.status == 409, response.status
    assert response.headers.get("x-ledger-context-changed") == "1"
    assert response.request.header_value("x-ledger-context") == f"{profile['id']}/{profile['household_id']}"


def drop_background_probe(route):
    # Exercise the request's server guard even if Chromium focuses a test tab before the click.
    if route.request.header_value("x-ledger-context"):
        route.abort()
    else:
        route.continue_()


def restore_without_network(page, base):
    matching_probe = base + "/api/me"
    page.route(matching_probe, drop_background_probe)
    page.evaluate("dispatchEvent(new PageTransitionEvent('pagehide', {persisted: true}))")
    expect(page.locator("body > main")).to_be_hidden()
    with page.expect_event("requestfailed", predicate=lambda request: request.url == matching_probe):
        page.evaluate("dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
    expect(page.locator("#session-shield")).to_be_visible()
    expect(page.locator("body > main")).to_be_hidden()
    page.unroute(matching_probe, drop_background_probe)


def verify(base):
    with sync_playwright() as playwright:
        options = {"headless": True}
        if chromium := os.environ.get("CHROMIUM") or shutil.which("chromium"):
            options["executable_path"] = chromium
        browser = playwright.chromium.launch(**options)
        try:
            context = browser.new_context()
            control = context.new_page()
            control.goto(base)
            register(control, "첫째", "stale-tools-a@example.test")
            first = control.request.get(base + "/api/me").json()
            assets, importer, exporter, budgets, notified, resumed = [context.new_page() for _ in range(6)]
            assets.goto(base + "/assets/")
            prepare_asset(assets, "이전 가구 자산 초안")
            with assets.expect_response(base + "/api/me") as unchanged:
                assets.evaluate("window.dispatchEvent(new Event('focus'))")
            assert unchanged.value.ok
            expect(assets.get_by_label("자산 이름")).to_have_value("이전 가구 자산 초안")
            assets.evaluate("""() => {
              addEventListener('pagehide', () => {
                const cleared = !document.getElementById('settings').open &&
                  !document.getElementById('asset-name').value &&
                  !document.getElementById('asset-list').children.length;
                sessionStorage.setItem('test-cleared-asset', String(cleared));
              });
            }""")
            importer.goto(base + "/tools/")
            workbook = exchange_workbook(4800, "LOCAL_ONLY_STALE_HOUSEHOLD")
            open_exchange_workbook(importer, workbook)
            importer.locator("#select-ready").click()
            with importer.expect_response(base + "/api/me") as unchanged:
                importer.evaluate("window.dispatchEvent(new Event('focus'))")
            assert unchanged.value.ok
            expect(importer.locator("#commit-import")).to_be_enabled()
            restore_without_network(assets, base)
            expect(assets.locator("#settings")).to_be_hidden()
            expect(assets.locator("#asset-name")).to_have_value("이전 가구 자산 초안")
            assets.get_by_role("button", name="다시 확인").click()
            expect(assets.locator("#settings")).to_be_visible()
            expect(assets.get_by_label("자산 이름")).to_have_value("이전 가구 자산 초안")
            restore_without_network(importer, base)
            expect(importer.locator("#preview-rows")).not_to_be_empty()
            assert importer.locator('input[type="file"]').evaluate("(input) => input.files.length") == 1
            importer.evaluate("window.dispatchEvent(new Event('online'))")
            expect(importer.locator("#preview")).to_be_visible()
            expect(importer.locator("#commit-import")).to_be_enabled()
            importer.evaluate("""() => {
              addEventListener('pagehide', () => {
                const cleared = !document.querySelector('input[type=file]').files.length &&
                  document.getElementById('preview').hidden &&
                  !document.getElementById('preview-rows').textContent;
                sessionStorage.setItem('test-cleared-workbook', String(cleared));
              });
            }""")

            exporter.goto(base + "/tools/")
            expect(exporter.get_by_text("CSV 다운로드")).to_be_visible()
            budgets.goto(base + "/tools/#budgets")
            budgets.get_by_label("조회할 월").fill("2025-01")
            budgets.get_by_label("한도(원)").fill("51200")
            notified.goto(base + "/assets/")
            prepare_asset(notified, "탭 알림으로 지울 초안")
            resumed.goto(base + "/tools/#budgets")
            resumed.get_by_label("한도(원)").fill("54320")
            restore_without_network(resumed, base)
            for stale in (assets, importer, exporter, budgets):
                stale.route(base + "/api/me", drop_background_probe)
            # Suppress tab notifications until after checking the server fallback.
            changed = control.request.post(base + "/api/auth/register", data={
                "email": "stale-tools-b@example.test", "password": "Test-only-password",
                "name": "둘째", "household_name": "두 번째 가족",
            })
            assert changed.ok, changed.text()
            added = control.request.post(base + "/api/entries", data={
                "client_id": "second-household-marker", "kind": "expense", "transaction_date": "2025-01-01",
                "category": "식비", "account": "둘째 현금", "amount_krw": 6400, "memo": "둘째 가족만 볼 거래",
            })
            assert added.ok, added.text()
            with resumed.expect_response(base + "/api/me") as stale_restore:
                resumed.evaluate("window.dispatchEvent(new Event('online'))")
            check_stale_response(stale_restore.value, first)
            expect(resumed.locator("#house-title")).to_have_text("두 번째 가족")
            expect(assets.locator("#settings")).to_be_visible()

            with assets.expect_response(base + "/api/assets") as stale_asset:
                assets.locator("#save-settings").click()
            check_stale_response(stale_asset.value, first)
            expect(assets.locator("#house-title")).to_have_text("두 번째 가족")
            assert assets.evaluate("sessionStorage.getItem('test-cleared-asset')") == "true"
            current = control.request.get(base + "/api/assets").json()["assets"]
            assert all(asset["name"] != "이전 가구 자산 초안" for asset in current), current

            importer.once("dialog", lambda dialog: dialog.accept())
            posted = []
            importer.on("request", lambda request: (
                posted.append(request.url) if request.method == "POST" and "/api/exchange/" in request.url else None
            ))
            with importer.expect_response(base + "/api/exchange/sources") as stale_import:
                importer.locator("#commit-import").click()
            check_stale_response(stale_import.value, first)
            expect(importer.locator("#house-title")).to_have_text("두 번째 가족")
            assert importer.evaluate("sessionStorage.getItem('test-cleared-workbook')") == "true"
            assert not posted, posted
            total = control.request.get(base + "/api/summary?month=2025-01").json()
            assert total["transaction_count"] == 1 and total["net_expense_krw"] == 6400, total

            with budgets.expect_response(base + "/api/budgets") as stale_budget:
                budgets.get_by_role("button", name="예산 저장").click()
            check_stale_response(stale_budget.value, first)
            expect(budgets.locator("#house-title")).to_have_text("두 번째 가족")
            assert control.request.get(base + "/api/budgets?month=2025-01").json() == []

            downloads = []
            exporter.on("download", lambda download: downloads.append(download))
            with exporter.expect_response(base + "/api/exchange/export.csv") as stale_export:
                exporter.get_by_text("CSV 다운로드").click()
            check_stale_response(stale_export.value, first)
            expect(exporter.locator("#house-title")).to_have_text("두 번째 가족")
            assert not downloads, "A stale tab downloaded the new household's data"

            expect(notified.locator("#settings")).to_be_visible()
            control.evaluate("async () => (await import('/session.js')).signalLedgerSessionChange()")
            expect(notified.locator("#house-title")).to_have_text("두 번째 가족")

            exporter.unroute(base + "/api/me", drop_background_probe)
            exporter.goto(base + "/tools/")
            for label, suffix in (("CSV 다운로드", ".csv"), ("엑셀 다운로드", ".xlsx")):
                with exporter.expect_download() as pending:
                    exporter.get_by_role("button", name=label).click()
                download = pending.value
                assert download.suggested_filename == "family-ledger" + suffix
                if suffix == ".csv":
                    with download.path().open(encoding="utf-8-sig", newline="") as fd:
                        rows = list(DictReader(fd))
                    assert [row["메모"] for row in rows] == ["둘째 가족만 볼 거래"], rows

            restore_without_network(exporter, base)
            assert control.request.post(base + "/api/auth/logout", data={}).ok
            with exporter.expect_response(base + "/api/me") as expired:
                exporter.get_by_role("button", name="다시 확인").click()
            assert expired.value.status == 401
            expect(exporter.locator("#auth-submit")).to_be_visible()
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "two household logins, stale asset/import/export tabs and guarded downloads")
