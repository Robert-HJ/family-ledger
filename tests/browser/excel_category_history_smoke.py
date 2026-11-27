"""Reopen a selection imported by a browser that only understood the parent category."""

import os
import shutil

from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

from excel_formats_smoke import fingerprint
from web_smoke import XLSX_MIME, main, register, submit_exchange, workbook_bytes


def original_row(number, amount, memo):
    return dict(row=number, transaction_date="2026-11-05", kind="expense", account="가족 카드",
                counter_account="", category="식비", amount_krw=amount, memo=memo)


def verify(base):
    purchases = [
        original_row(2, 18500, "시장"), original_row(3, 2500, "간식"),
        original_row(4, 7000, "점심"), original_row(5, 1300, "LOCAL_ONLY_MEMO"),
    ]
    purchases[0]["category"] = "식비>장보기"
    book = Workbook()
    book.active.append(["날짜", "종류", "자산", "대분류", "소분류", "금액(원)", "메모"])
    for row, child in zip(purchases, ["장보기", "간식", "외식", "LOCAL_ONLY_CHILD"]):
        book.active.append([row["transaction_date"], "지출", row["account"], row["category"],
                            child, row["amount_krw"], row["memo"]])
    file = dict(name="LOCAL_ONLY_FILE.xlsx", mimeType=XLSX_MIME, buffer=workbook_bytes(book))
    previous = [purchases[0], purchases[2]]
    email = "excel-history@example.test"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM") or shutil.which("chromium"))
        try:
            owner = browser.new_page()
            owner.goto(base)
            register(owner, "첫째", email)
            body = dict(source=fingerprint(previous), rows=previous)
            preview = owner.request.post(base + "/api/exchange/preview", data=body)
            assert preview.ok, preview.text()
            commit = owner.request.post(base + "/api/exchange/commit", data={
                "preview_id": preview.json()["preview_id"], "rows": [2, 4],
            })
            assert commit.ok and commit.json()["added"] == 2
            entries_url = base + "/api/entries?month=2026-11"
            saved = next(row for row in owner.request.get(entries_url).json() if row["memo"] == "시장")
            result = owner.request.patch(base + "/api/entries/" + saved["id"],
                                         headers={"If-Match": f'"{saved["revision"]}"'},
                                         data={"amount_krw": 15000, "transaction_date": "2026-11-06",
                                               "account": "현금", "memo": "영수증 정정"})
            assert result.ok, result.text()

            def reopen(numbers):
                page = browser.new_page(viewport={"width": 390, "height": 844})
                login = page.request.post(base + "/api/auth/login",
                                          data={"email": email, "password": "Test-only-password"})
                assert login.ok
                page.goto(base + "/tools/#exchange")
                page.locator("#preview-form input").set_input_files(file)
                page.get_by_role("button", name="미리보기", exact=True).click()
                boxes = page.locator("#preview-rows input")
                expect(boxes).to_have_count(4)
                for n in numbers:
                    boxes.nth(n - 2).check()
                with page.expect_request("**/api/exchange/preview") as sent:
                    submit_exchange(page)
                packet = sent.value.post_data_json
                assert "LOCAL_ONLY" not in sent.value.post_data
                assert [r["row"] for r in packet["rows"]] == numbers
                assert packet.get("prior_categories") == {"2": "식비>장보기"}
                assert packet["rows"][0]["category"] == "식비 > 장보기"
                return page, boxes, packet

            exact, boxes, sent = reopen([2, 4])
            assert sent["source"] == fingerprint(previous), sent["source"]
            for number in (2, 4):
                expect(boxes.nth(number - 2)).to_have_attribute("data-status", "duplicate")
                expect(boxes.nth(number - 2)).to_be_disabled()
            exact.close()

            page, boxes, sent = reopen([2, 3, 4])
            assert sent["source"] == fingerprint(sent["rows"])
            for number in (2, 4):
                expect(boxes.nth(number - 2)).to_have_attribute("data-status", "overlap")
                expect(boxes.nth(number - 2)).not_to_be_checked()
            expect(boxes.nth(1)).to_be_checked()
            with page.expect_request("**/api/exchange/preview") as snack:
                submit_exchange(page)
            assert "prior_categories" not in snack.value.post_data_json
            batch = page.locator("#import-batches li").first
            expect(batch).to_contain_text("1건")
            rows = owner.request.get(entries_url).json()
            assert sorted((r["memo"], r["category"], r["amount_krw"]) for r in rows) == sorted([
                ("영수증 정정", "식비>장보기", 15000), ("점심", "식비", 7000), ("간식", "식비 > 간식", 2500),
            ]), rows
            page.once("dialog", lambda dialog: dialog.accept())
            batch.get_by_role("button", name="가져오기 되돌리기").click()
            expect(batch).to_contain_text("되돌림")
            assert sorted(r["amount_krw"] for r in owner.request.get(entries_url).json()) == [7000, 15000]
        finally:
            browser.close()


if __name__ == "__main__":
    main(verify, "previously imported subcategories, corrected purchases and new-device retry")
