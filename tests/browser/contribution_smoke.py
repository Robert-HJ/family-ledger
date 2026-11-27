"""Reconcile a contribution between two real scoped ledgers in Chromium."""

from csv import DictReader
from io import StringIO
import os
from pathlib import Path
import shutil

from playwright.sync_api import expect, sync_playwright

from debit_card_smoke import add_asset, asset_row
from membership_smoke import invite
from scope_smoke import assert_other_scope, select_scope
from web_smoke import main, register


MONTH = "2025-11"
CUTOFF = "2025-11-30"
BANK = "개인 비공개 통장"
JOINT = "함께 쓰는 생활비 통장"


def capture(page, name, *, full_page=True):
    if directory := os.environ.get("LEDGER_CONTRIBUTION_SCREENSHOT_DIR"):
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=target / name, full_page=full_page, scale="css")


def balance(page, bank, amount):
    expect(asset_row(page, bank).locator(".asset-total strong")).to_have_text(f"{amount:,}원")


def totals(page):
    for name in ("#in-total", "#out-total", "#transfer-total"):
        expect(page.locator(name)).to_have_text("0원")


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        owner_context = browser.new_context(base_url=base, locale="ko-KR", viewport={"width": 1440, "height": 900})
        owner = owner_context.new_page()
        member = browser.new_page(base_url=base, locale="ko-KR", **playwright.devices["iPhone 13"])
        owner.goto("/")
        register(owner, "첫째", "contribution-owner@example.test")
        invitation = invite(owner)
        owner.goto("/assets/")
        add_asset(owner, JOINT, "bank")
        member.goto("/")
        register(member, "둘째", "contribution-member@example.test", invitation)

        owner.goto(f"/?month={MONTH}")
        select_scope(owner, "내 장부")
        owner.get_by_role("link", name="자산", exact=True).click()
        expect(owner.locator("#as-of")).to_have_value(CUTOFF)
        add_asset(owner, BANK, "bank", opening=500000)
        add_asset(owner, "개인 신용카드", "credit_card")
        section = owner.get_by_role("region", name="공동 생활비 분담금")
        expect(section).to_be_visible()
        section.get_by_label("내 출금 통장").select_option(BANK)
        expect(section.get_by_label("내 출금 통장").get_by_role("option", name="개인 신용카드")).to_have_count(0)
        section.get_by_label("공동 입금 통장").select_option(JOINT)
        section.get_by_label("기록 날짜").fill(CUTOFF)
        section.get_by_label("금액 (원)").fill("300000")
        writes = []

        def lose_response_after_commit(route):
            if route.request.method != "POST":
                route.continue_()
                return
            writes.append(route.request.post_data_json)
            if len(writes) == 1:
                response = route.fetch()
                assert response.status == 201, response.text()
                route.abort("failed")
            else:
                route.continue_()

        owner.route("**/api/contributions", lose_response_after_commit)
        section.get_by_role("button", name="공개 내용 확인").click()
        review = owner.get_by_role("dialog", name="공동에 표시할 내용")
        for visible in ("예시 가족", JOINT, CUTOFF, "300,000원", "분담금"):
            expect(review.locator("#contribution-public")).to_contain_text(visible)
        expect(review.locator("#contribution-public")).not_to_contain_text(BANK)
        capture(owner, "joint-funding-confirmation-desktop.png", full_page=False)
        owner.set_viewport_size({"width": 390, "height": 844})
        assert owner.evaluate("document.documentElement.scrollWidth === innerWidth")
        capture(owner, "joint-funding-confirmation-mobile.png", full_page=False)
        owner.set_viewport_size({"width": 1440, "height": 900})
        review.get_by_role("button", name="돌아가기").click()
        assert not writes
        balance(owner, BANK, 500000)
        member.goto(f"/assets/?as_of={CUTOFF}#contributions")
        balance(member, JOINT, 0)

        section.get_by_role("button", name="공개 내용 확인").click()
        review.get_by_role("button", name="분담금 기록").click()
        expect(section.get_by_role("button", name="같은 요청 다시 확인")).to_be_visible()
        balance(owner, BANK, 500000)
        member.reload()
        balance(member, JOINT, 300000)
        expect(member.locator("#contribution-history")).to_contain_text("300,000원")
        owner.reload()
        section.get_by_role("button", name="같은 요청 다시 확인").click()
        expect(section.get_by_role("button", name="같은 요청 다시 확인")).to_be_hidden()
        balance(owner, BANK, 200000)
        assert len(writes) == 2 and writes[0] == writes[1] and writes[0]["confirmed"] is True, writes
        expect(section.locator("#contribution-history li")).to_have_count(1)
        expect(section.locator("#contribution-history")).to_contain_text(BANK)

        shared = member.get_by_role("region", name="공동 생활비 분담금")
        expect(shared).not_to_contain_text(BANK)
        expect(shared.get_by_role("button", name="정정")).to_have_count(0)
        expect(shared.get_by_label("내 출금 통장")).to_be_hidden()
        assert member.evaluate("document.documentElement.scrollWidth === innerWidth")
        capture(member, "joint-funding-shared-mobile.png")
        private = owner.request.get(f"/api/contributions?month={MONTH}").json()[0]
        receipt = member.request.get(f"/api/contributions?month={MONTH}").json()[0]
        assert set(receipt) == {"id", "transaction_date", "amount_krw", "shared_account"}, receipt
        assert private["id"] != receipt["id"]
        exported = member.request.get("/api/exchange/export.csv")
        assert exported.ok, exported.text()
        rows = list(DictReader(StringIO(exported.text().lstrip("\ufeff"))))
        assert len(rows) == 1 and {"공동 분담금", JOINT, "300000", CUTOFF} <= set(rows[0].values()), rows
        assert BANK not in exported.text() and private["id"] not in exported.text(), rows
        member.goto(f"/?month={MONTH}")
        totals(member)
        expect(member.locator("#entry-list")).not_to_contain_text(BANK)
        owner.goto(f"/?month={MONTH}")
        totals(owner)

        owner.goto(f"/assets/?as_of={CUTOFF}#contributions")
        section.get_by_role("button", name="정정").click()
        section.get_by_label("금액 (원)").fill("200000")
        section.get_by_label("기록 날짜").fill("2025-12-01")
        section.get_by_role("button", name="공개 내용 확인").click()
        expect(review.locator("#contribution-public")).to_contain_text("200,000원")
        review.get_by_role("button", name="정정 기록").click()
        expect(section.get_by_label("분담금 내역 월")).to_have_value("2025-12")
        balance(owner, BANK, 500000)
        member.goto(f"/assets/?as_of={CUTOFF}#contributions")
        balance(member, JOINT, 0)
        expect(member.locator("#contribution-history li")).to_have_count(0)
        member.goto("/assets/?as_of=2025-12-01#contributions")
        balance(member, JOINT, 200000)
        expect(member.locator("#contribution-history")).to_contain_text("200,000원")
        owner.goto("/assets/?as_of=2025-12-01#contributions")
        balance(owner, BANK, 300000)
        section.get_by_role("button", name="기록 취소").click()
        owner.get_by_role("dialog", name="공동 분담금 기록 취소").get_by_role("button", name="분담금 취소 확정").click()
        balance(owner, BANK, 500000)
        expect(section.locator("#contribution-history li")).to_have_count(0)
        member.reload()
        balance(member, JOINT, 0)
        expect(member.locator("#contribution-history li")).to_have_count(0)

        # Keeping a confirmation open while this session switches ledgers must never create a record.
        section.get_by_label("내 출금 통장").select_option(BANK)
        section.get_by_label("공동 입금 통장").select_option(JOINT)
        section.get_by_label("금액 (원)").fill("450000")
        section.get_by_role("button", name="공개 내용 확인").click()
        current = owner.request.get("/api/me").json()
        assert_other_scope(owner, base, current, "shared")
        review.get_by_role("button", name="분담금 기록").click()
        expect(owner.locator("#shared-scope")).to_have_attribute("aria-pressed", "true")
        expect(owner).to_have_url(base + "/")
        assert owner.request.get("/api/contributions?month=2025-12").json() == []
        select_scope(owner, "내 장부")
        owner.goto("/assets/?as_of=2025-12-01#contributions")
        balance(owner, BANK, 500000)
        expect(section.get_by_role("button", name="같은 요청 다시 확인")).to_be_hidden()
        browser.close()


if __name__ == "__main__":
    main(verify, "joint contribution disclosure, lost response, reconciliation, correction and cancellation")
