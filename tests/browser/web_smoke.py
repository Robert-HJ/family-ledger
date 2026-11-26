"""Run the Korean web UI against a disposable local service using real Chromium."""

import os
from datetime import datetime
from io import BytesIO
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def register(page, name, email, invite=None):
    page.locator("#auth-switch").click()
    page.get_by_label("이메일", exact=True).fill(email)
    page.get_by_label("비밀번호", exact=True).fill("Test-only-password")
    page.get_by_label("내 이름").fill(name)
    if invite:
        page.locator("#join-type").select_option("invite")
        page.get_by_label("초대 코드", exact=True).fill(invite)
    else:
        page.get_by_label("가족 장부 이름").fill("예시 가족")
    page.locator("#auth-submit").click()
    expect(page.locator("#house-title")).to_have_text("예시 가족")


def record(page, kind, amount, category, account, *, counter=None, memo=""):
    page.get_by_role("button", name="거래 입력").click()
    page.locator("#entry-kind").select_option(kind)
    page.locator("#entry-amount").fill(str(amount))
    if category:
        page.locator("#entry-category").fill(category)
    page.locator("#entry-account").fill(account)
    if counter:
        page.locator("#entry-counter").fill(counter)
    page.locator("#entry-memo").fill(memo)
    page.locator("#save-entry").click()
    expect(page.locator("#entry-dialog")).not_to_be_visible()


def tools_tab(page, name):
    page.locator("#tabs").get_by_role("link", name=name, exact=True).click()


def verify_exchange(page):
    book = Workbook()
    book.active.title = "읽어주세요"
    sheet = book.create_sheet("가상 거래")
    sheet.append(["거래일", "구분", "자산", "분류", "지출원", "메모"])
    sheet.append(["2025-01-01", "지출", "카드", "식비", 2000, "간식"])
    sheet.append(["2025-01-02", "지출", "카드", "식비", 3000, "점심"])
    sheet.append(["2025-01-03", "지출", "카드", "식비", "=1+1", "수식"])
    data = BytesIO()
    book.save(data)
    page.locator("#preview-form input").set_input_files({
        "name": "example.xlsx", "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "buffer": data.getvalue(),
    })
    page.get_by_role("button", name="미리보기", exact=True).click()
    page.get_by_label("시트", exact=True).select_option("가상 거래")
    amount = page.get_by_role("combobox", name="금액(원)", exact=True)
    expect(amount.locator("option", has_text="지출원")).to_have_count(1)
    amount.select_option("지출원")
    page.get_by_role("button", name="이 연결로 다시 보기").click()
    rows = page.locator("#preview-rows tr")
    expect(rows).to_have_count(3)
    expect(rows.nth(2)).to_contain_text("수식")
    page.locator("#select-ready").click()
    rows.nth(1).get_by_role("checkbox").uncheck()
    page.once("dialog", lambda confirm: confirm.dismiss())
    page.locator("#commit-import").click()
    expect(page.locator("#preview")).to_be_visible()
    page.once("dialog", lambda confirm: confirm.accept())
    page.locator("#commit-import").click()
    expect(page.locator("#import-result")).to_contain_text("1건")
    for label, suffix in (("엑셀 다운로드", ".xlsx"), ("CSV 다운로드", ".csv")):
        with page.expect_download() as download:
            page.get_by_role("link", name=label).click()
        assert download.value.suggested_filename == "family-ledger" + suffix
        if suffix == ".csv":
            csv = download.value.path().read_text(encoding="utf-8-sig")
            assert "간식" in csv and "점심" not in csv
    page.get_by_role("link", name="가계부").click()
    page.locator("#tools-nav").click()
    expect(page.locator("#import-result")).to_contain_text("1건을 가져왔습니다")
    page.once("dialog", lambda confirm: confirm.accept())
    page.get_by_role("button", name="가져오기 되돌리기").click()
    expect(page.locator("#import-result")).to_contain_text("1건을 되돌렸습니다")


def verify_planning(page, phone):
    tools_tab(page, "분류")
    expect(page.locator("#category-list")).to_contain_text("식비")
    page.locator("#category-form").get_by_label("이름").fill("정원")
    page.get_by_role("button", name="분류 추가").click()
    category = page.locator("#category-list .item").filter(has_text="정원")
    expect(category).to_be_visible()
    page.once("dialog", lambda confirm: confirm.accept())
    category.get_by_role("button", name="보관", exact=True).click()
    category.get_by_role("button", name="복원", exact=True).click()
    expect(category.get_by_role("button", name="보관", exact=True)).to_be_visible()

    tools_tab(page, "예산")
    page.locator("#budget-form").get_by_label("한도(원)").fill("60000")
    page.get_by_role("button", name="예산 저장").click()
    expect(page.locator("#budget-list")).to_contain_text("사용 30,000원")
    expect(page.locator("#budget-list")).to_contain_text("남음 30,000원")

    tools_tab(page, "반복·할부")
    schedule = page.locator("#schedule-form")
    schedule.get_by_label("일정 이름").fill("가상 할부")
    schedule.get_by_label("방식").select_option("installment")
    schedule.get_by_label("처음 기록할 날짜").fill(datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-01"))
    schedule.get_by_label("횟수").fill("2")
    schedule.get_by_label("총금액(원)").fill("501")
    schedule.get_by_label("분류", exact=True).fill("생활용품")
    schedule.get_by_label("결제수단·출금 자산").fill("카드")
    schedule.get_by_role("button", name="일정 저장").click()
    upcoming = page.locator("#schedule-list .item").filter(has_text="가상 할부")
    expect(upcoming).to_contain_text("251원")
    page.once("dialog", lambda confirm: confirm.accept())
    upcoming.get_by_role("button", name="도래한 거래 기록").click()
    expect(upcoming).to_contain_text("250원")
    expect(upcoming.get_by_role("button", name="도래한 거래 기록")).to_have_count(0)

    tools_tab(page, "자주 쓰는 거래")
    preset = page.locator("#preset-form")
    preset.get_by_label("이름").fill("간식 즐겨찾기")
    preset.get_by_label("금액(원)").fill("1500")
    preset.get_by_label("분류", exact=True).fill("정원")
    preset.get_by_label("결제수단·출금 자산").fill("현금")
    preset.get_by_role("button", name="항목 저장").click()
    page.get_by_role("link", name="이 거래 입력").click()
    expect(page.locator("#entry-dialog")).to_be_visible()
    expect(page.locator("#entry-amount")).to_have_value("1500")
    expect(page.locator("#entry-category")).to_have_value("정원")
    page.keyboard.press("Escape")
    expect(page.locator("#out-total")).to_have_text("30,251원")

    phone.locator("#tools-nav").click()
    tools_tab(phone, "예산")
    expect(phone.locator("#budget-list")).to_contain_text("남음 29,749원")
    expect(phone.locator("#budget-form")).not_to_be_visible()
    tools_tab(phone, "반복·할부")
    expect(phone.locator("#schedule-list")).to_contain_text("가상 할부")
    expect(phone.locator("#schedule-list").get_by_role("button")).to_have_count(0)
    assert phone.evaluate("document.documentElement.scrollWidth === window.innerWidth")


def verify_accounts(page, phone):
    tools_tab(phone, "계정·가족")
    expect(phone.locator("#members-list")).to_contain_text("둘째")
    expect(phone.get_by_role("button", name="접근 해제")).to_have_count(0)
    phone.get_by_label("현재 비밀번호").fill("Test-only-password")
    phone.get_by_role("button", name="복구 코드 발급").click()
    expect(phone.locator("#new-code")).not_to_be_empty()
    code = phone.locator("#new-code").inner_text()
    phone.get_by_role("link", name="가계부").click()
    phone.locator("#logout").click()
    phone.get_by_role("link", name="비밀번호 복구").click()
    phone.get_by_label("이메일", exact=True).fill("two@example.com")
    phone.get_by_label("복구 코드", exact=True).fill(code)
    phone.get_by_label("새 비밀번호").fill("Reset-test-password")
    phone.get_by_role("button", name="비밀번호 재설정").click()
    expect(phone.locator("#notice")).to_contain_text("비밀번호를 재설정했습니다")
    phone.get_by_role("link", name="가계부").click()
    phone.get_by_label("이메일", exact=True).fill("two@example.com")
    phone.get_by_label("비밀번호", exact=True).fill("Reset-test-password")
    phone.locator("#auth-submit").click()
    expect(phone.locator("#house-title")).to_have_text("예시 가족")

    page.locator("#tools-nav").click()
    tools_tab(page, "계정·가족")
    member = page.locator("#members-list .item").filter(has_text="둘째")
    page.once("dialog", lambda confirm: confirm.accept())
    member.get_by_role("button", name="접근 해제").click()
    expect(member).to_have_count(0)
    phone.reload()
    expect(phone.locator("#auth-submit")).to_be_visible()


def verify(base):
    with sync_playwright() as playwright:
        config = {"headless": True}
        if chromium := (os.environ.get("CHROMIUM") or shutil.which("chromium")):
            config["executable_path"] = chromium
        browser = playwright.chromium.launch(**config)
        try:
            main = browser.new_context(viewport={"width": 1200, "height": 850})
            page = main.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(base)
            register(page, "첫째", "one@example.com")
            record(page, "expense", 35000, "식비", "생활비 카드", memo="장보기")
            expect(page.locator("#out-total")).to_have_text("35,000원")
            record(page, "transfer", 100000, None, "생활비", counter="저축")
            expect(page.locator("#transfer-total")).to_have_text("100,000원")
            expect(page.locator("#out-total")).to_have_text("35,000원")
            page.locator("#members-nav").click()
            page.locator("#create-invite").click()
            expect(page.locator("#invite-code")).to_be_visible()
            token = page.locator("#invite-code").input_value()

            mobile = browser.new_context(viewport={"width": 375, "height": 812}, is_mobile=True, has_touch=True)
            phone = mobile.new_page()
            phone.on("pageerror", lambda error: errors.append(str(error)))
            phone.goto(base)
            register(phone, "둘째", "two@example.com", invite=token)
            expect(phone.locator("#out-total")).to_have_text("35,000원")
            expect(phone.locator(".edit")).to_have_count(0)
            assert phone.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            record(phone, "expense", 5000, "교통", "현금", memo="버스")
            expect(phone.locator("#out-total")).to_have_text("40,000원")
            phone.locator('[data-view="category"]').click()
            phone.locator(".category-row").filter(has_text="교통").click()
            expect(phone.locator(".entry-row")).to_have_count(1)
            expect(phone.locator(".entry-row")).to_contain_text("버스")
            phone.locator("#clear-date").click()
            phone.locator('[data-view="calendar"]').click()
            empty_day = phone.locator('.day-button').filter(has_not=phone.locator('small')).first
            selected_date = empty_day.locator("time").get_attribute("datetime")
            empty_day.click()
            expect(phone.locator('[data-view="calendar"]')).to_have_attribute("aria-pressed", "true")
            expect(phone.locator(".day-button[aria-pressed=true] time")).to_have_attribute("datetime", selected_date)
            phone.locator("#new-entry").click()
            expect(phone.locator("#entry-date")).to_have_value(selected_date)
            expect(phone.locator("#entry-kind")).to_have_value("expense")
            expect(phone.locator("#entry-amount")).to_be_focused()
            phone.locator("#close-dialog").click()
            phone.locator(".day-button").filter(has=phone.locator("small")).click()
            expect(phone.locator(".entry-row")).to_have_count(3)
            assert phone.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            phone.locator("#next-month").click()
            expect(phone.locator("#out-total")).to_have_text("0원")
            phone.locator("#current-month").click()
            expect(phone.locator("#out-total")).to_have_text("40,000원")

            page.locator("#ledger-nav").click()
            expect(page.locator("#out-total")).to_have_text("40,000원")
            page.get_by_role("button", name="장보기 수정").press("Enter")
            expect(page.locator("#entry-dialog")).to_be_visible()
            page.locator("#entry-amount").fill("30000")
            page.locator("#save-entry").click()
            expect(page.locator("#out-total")).to_have_text("35,000원")
            phone.locator("#refresh").click()
            expect(phone.locator("#out-total")).to_have_text("35,000원")
            phone.locator('[data-view="list"]').click()
            expect(phone.get_by_role("button", name="장보기 수정")).to_have_count(0)
            expect(phone.locator(".entry-row").filter(has_text="장보기")).to_be_visible()
            phone.get_by_role("button", name="버스 수정").tap()
            phone.once("dialog", lambda confirm: confirm.accept())
            phone.locator("#delete-entry").click()
            expect(phone.locator("#out-total")).to_have_text("30,000원")
            phone.locator("#logout").click()
            expect(phone.locator("#auth-submit")).to_be_visible()
            phone.get_by_label("이메일", exact=True).fill("two@example.com")
            phone.get_by_label("비밀번호", exact=True).fill("Test-only-password")
            phone.locator("#auth-submit").click()
            expect(phone.locator("#out-total")).to_have_text("30,000원")
            page.locator("#tools-nav").click()
            expect(page.get_by_role("heading", name="엑셀 가져오기")).to_be_visible()
            verify_exchange(page)
            verify_planning(page, phone)
            verify_accounts(page, phone)
            assert not errors, errors
        finally:
            browser.close()


def main():
    with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        fd = listener.fileno()
        base = "http://127.0.0.1:" + str(listener.getsockname()[1])
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "ledger.server:app", "--fd", str(fd), "--log-level", "warning"],
            cwd=ROOT, pass_fds=(fd,), env={**os.environ, "LEDGER_DB": directory + "/test.sqlite3", "LEDGER_INSECURE_DEV": "1", "LEDGER_PUBLIC_ORIGIN": base},
        )
        try:
            for _ in range(100):
                if server.poll() is not None:
                    raise RuntimeError("The test server exited.")
                try:
                    with urlopen(base + "/", timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)
            verify(base)
            print("PASS: Chromium desktop and mobile with real API (ledger, Excel, planning, family access and recovery)")
        finally:
            server.terminate()
            server.wait(timeout=10)


if __name__ == "__main__":
    main()
