"""Verify personal and joint ledgers with real Chromium and synthetic records."""

import os
from pathlib import Path
import re
import shutil

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

from membership_smoke import invite
from web_smoke import XLSX_MIME, main, record, register, workbook_bytes


MONTH = "2025-03"
SHARED_MEMO = "공동 장보기"
PERSONAL_MEMO = "개인 엑셀 거래"
STALE_MEMO = "이전 장부에 열어 둔 거래"
JOINT_BANK = "공동 생활비 통장"
DEBIT_CARD = "생활비 체크카드"


def capture(page, name):
    directory = os.environ.get("LEDGER_SCOPE_SCREENSHOT_DIR")
    if directory:
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=target / name, full_page=True)


def select_scope(page, name):
    button = page.get_by_role("button", name=name, exact=True)
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")


def assert_month(page, expense):
    expect(page.locator("#month")).to_have_value(MONTH)
    expect(page.locator("#out-total")).to_have_text(f"{expense:,}원")


def configure_joint_account(owner, base):
    profile = owner.request.get(base + "/api/me").json()
    headers = {"Origin": base, "X-Ledger-Context": f"{profile['id']}/{profile['household_id']}"}
    bank = {"name": JOINT_BANK, "kind": "bank", "opening_balance_krw": 100000}
    debit = {"name": DEBIT_CARD, "kind": "debit_card", "opening_balance_krw": 0, "linked_bank_account": JOINT_BANK}
    for asset in (bank, debit):
        response = owner.request.put(base + "/api/assets", headers=headers, data=asset)
        assert response.ok, response.text()


def assert_other_scope(page, base, previous, new_scope):
    response = page.request.post(
        base + "/api/me/ledger",
        headers={"Origin": base, "X-Ledger-Context": f"{previous['id']}/{previous['household_id']}"},
        data={"scope": new_scope},
    )
    assert response.ok, response.text()
    selected = response.json()
    assert selected["id"] == previous["id"] and selected["household_id"] != previous["household_id"], selected
    assert selected["ledger_scope"] == new_scope
    old = page.request.get(
        base + "/api/entries?month=" + MONTH,
        headers={"X-Ledger-Context": f"{previous['id']}/{previous['household_id']}"},
    )
    assert old.status == 409 and old.headers["x-ledger-context-changed"] == "1", old.text()


def select_workbook(page):
    book = Workbook()
    sheet = book.active
    sheet.append(["날짜", "종류", "분류", "결제수단", "메모", "금액"])
    sheet.append(["2024-12-12", "지출", "식비", "현금", "이전 달 엑셀 거래", 1350])
    sheet.append([f"{MONTH}-21", "지출", "식비", "현금", PERSONAL_MEMO, 2300])
    page.locator("#preview-form input[type=file]").set_input_files(
        {"name": "synthetic.xlsx", "mimeType": XLSX_MIME, "buffer": workbook_bytes(book)}
    )
    page.get_by_role("button", name="미리보기", exact=True).click()
    expect(page.locator("#preview-rows")).to_contain_text(PERSONAL_MEMO)
    page.locator("#select-ready").click()
    expect(page.locator("#selection-summary")).to_contain_text("내 장부에 가져올 거래 2건")


def verify(base):
    with sync_playwright() as playwright:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        browser = playwright.chromium.launch(**({"executable_path": chromium} if chromium else {}))
        owner_context = browser.new_context()
        owner = owner_context.new_page()
        member = browser.new_page(**playwright.devices["iPhone 13"])
        owner.goto(base)
        register(owner, "첫째", "owner@example.test")
        configure_joint_account(owner, base)
        invitation = invite(owner)
        owner.locator("#ledger-nav").click()
        owner.locator("#month").fill(MONTH)
        record(owner, "expense", 1800, "식비", DEBIT_CARD, memo=SHARED_MEMO)
        expect(owner.locator("#ledger-visibility")).to_have_text("가족 구성원 모두 볼 수 있어요.")
        assert_month(owner, 1800)
        balances = owner.locator("#ledger-balances")
        expect(balances).to_contain_text(JOINT_BANK)
        expect(balances).to_contain_text("98,200원")
        expect(balances.locator("dt")).to_have_count(1)
        expect(owner.locator("#asset-cutoff")).to_have_attribute("datetime", "2025-03-31")
        owner.get_by_role("link", name="자산", exact=True).click()
        expect(owner.locator("#as-of")).to_have_value("2025-03-31")
        expect(owner.locator("#asset-list")).to_contain_text("98,200원")
        owner.goto(base + f"/?month={MONTH}")
        owner.get_by_role("link", name="예산", exact=True).click()
        expect(owner.locator("#budget-month")).to_be_visible()
        expect(owner.locator("#budget-month")).to_have_value(MONTH)
        owner.goto(base + f"/?month={MONTH}")

        member.goto(base)
        register(member, "둘째", "member@example.test", invitation)
        member.locator("#month").fill(MONTH)
        assert_month(member, 1800)
        expect(member.locator("#entry-list")).to_contain_text(SHARED_MEMO)
        expect(member.locator("#ledger-balances")).to_contain_text("98,200원")
        capture(member, "shared-ledger-mobile.png")

        select_scope(owner, "내 장부")
        expect(owner.locator("#ledger-visibility")).to_have_text("나만 볼 수 있어요.")
        assert_month(owner, 0)
        expect(owner.locator("#ledger-balances")).to_be_hidden()
        expect(owner.locator("#asset-overview-status")).to_have_text("설정된 자산이 없습니다.")
        owner.reload()
        expect(owner.locator("#personal-scope")).to_have_attribute("aria-pressed", "true")
        assert_month(owner, 0)
        personal = owner.request.get(base + "/api/me").json()
        draft = owner_context.new_page()
        draft.goto(base + f"/?month={MONTH}")
        draft.locator("#new-entry").click()
        expect(draft.locator("#entry-visibility")).to_contain_text("내 장부")
        draft.locator("#entry-amount").fill("100")
        draft.locator("#entry-category").fill("식비")
        draft.locator("#entry-account").fill("현금")
        draft.locator("#entry-memo").fill(STALE_MEMO)
        assert_other_scope(owner, base, personal, "shared")
        draft.locator("#save-entry").click()
        expect(draft.locator("#shared-scope")).to_have_attribute("aria-pressed", "true")
        expect(draft.locator("#entry-dialog")).to_be_hidden()
        rows = draft.request.get(base + "/api/entries?month=" + MONTH).json()
        assert [row["memo"] for row in rows] == [SHARED_MEMO]

        select_scope(draft, "내 장부")
        draft.get_by_role("link", name="엑셀 가져오기").click()
        expect(draft).to_have_url(re.compile(r"/tools/\?scope=personal#exchange$"))
        expect(draft.locator("#destination")).to_have_text("가져올 장부 · 내 장부")
        expect(draft.locator("#destination-visibility")).to_have_text("나만 볼 수 있어요.")
        select_workbook(draft)
        switch = owner_context.new_page()
        switch.goto(base)
        select_scope(switch, "공동 생활비")
        expect(draft.locator("#shared-scope")).to_have_attribute("aria-pressed", "true")
        expect(draft.locator("#preview")).to_have_count(0)

        # A deliberate direct link selects its destination before the file can be chosen.
        draft.goto(base + "/tools/?scope=personal#exchange")
        select_workbook(draft)
        capture(draft, "personal-excel-import-desktop.png")
        confirmations = []

        def accept_import(dialog):
            confirmations.append(dialog.message)
            dialog.accept()

        draft.once("dialog", accept_import)
        draft.locator("#commit-import").click()
        assert confirmations and "내 장부" in confirmations[0] and "나만 볼 수 있어요." in confirmations[0]
        expect(draft.get_by_role("link", name="2024년 12월 장부 보기")).to_have_count(0)
        draft.get_by_role("link", name="2025년 3월 장부 보기").click()
        expect(draft.locator("#personal-scope")).to_have_attribute("aria-pressed", "true")
        assert_month(draft, 2300)
        expect(draft.locator("#entry-list")).to_contain_text(PERSONAL_MEMO)
        expect(draft.locator("#entry-list")).not_to_contain_text(STALE_MEMO)
        capture(draft, "personal-imported-month-desktop.png")

        assert_month(member, 1800)
        expect(member.locator("#entry-list")).not_to_contain_text(PERSONAL_MEMO)
        select_scope(member, "내 장부")
        assert_month(member, 0)
        expect(member.locator("#entry-list")).not_to_contain_text(PERSONAL_MEMO)
        record(member, "expense", 900, "식비", "현금", memo="둘째의 개인 거래")
        assert_month(member, 900)
        assert_month(draft, 2300)
        select_scope(member, "공동 생활비")
        assert_month(member, 1800)
        select_scope(draft, "공동 생활비")
        assert_month(draft, 1800)
        assert member.evaluate("document.documentElement.scrollWidth === innerWidth")

        member.goto(base + "/tools/#account")
        leave = member.locator("#leave-form")
        leave.get_by_label("현재 비밀번호").fill("Test-only-password")
        member.once("dialog", lambda dialog: dialog.accept())
        leave.get_by_role("button", name="이 가구 나가기").click()
        expect(member.locator("#notice")).to_contain_text("가구에서 나왔습니다.")
        member.goto(base)
        member.get_by_label("이메일", exact=True).fill("member@example.test")
        member.get_by_label("비밀번호", exact=True).fill("Test-only-password")
        member.locator("#auth-submit").click()
        expect(member.locator("#personal-scope")).to_have_attribute("aria-pressed", "true")
        expect(member.locator("#shared-scope")).to_be_hidden()
        member.locator("#month").fill(MONTH)
        assert_month(member, 900)
        expect(member.locator("#entry-list")).not_to_contain_text(SHARED_MEMO)
        browser.close()


if __name__ == "__main__":
    main(verify, "isolated personal and joint family ledgers, Excel import and stale draft protection")
