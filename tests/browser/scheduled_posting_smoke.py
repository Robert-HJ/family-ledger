"""A second device may only record schedule installments its user actually confirmed."""

import os
import shutil

from playwright.sync_api import expect, sync_playwright

from scope_smoke import capture
from web_smoke import main, register


def schedule(client, base, **values):
    response = client.post(base + "/api/schedules", data={
        "kind": "expense", "category": "생활용품", "account": "카드", **values,
    })
    assert response.ok, response.text()
    return response.json()["id"]


def approve(page, row, dialogs):
    def accept(dialog):
        dialogs.append(dialog.message)
        dialog.accept()
    page.once("dialog", accept)
    row.get_by_role("button", name="도래한 거래 기록").click()


def verify(base):
    with sync_playwright() as p:
        chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
        with p.chromium.launch(executable_path=chromium) as browser:
            with browser.new_context(viewport={"width": 390, "height": 844}) as context:
                owner = context.new_page()
                owner.goto(base)
                register(owner, "지윤", "installments-owner@example.test")
                backlog = schedule(owner.request, base, name="월 납부", mode="monthly", start_date="1900-01-31",
                                   amount_krw=8_999_999_999_999_999)
                schedule(owner.request, base, name="가구 할부", mode="installment", start_date="2024-01-31",
                         amount_krw=10_001, count=3)
                invite = owner.request.post(base + "/api/invites", data={}).json()["code"]
                member = browser.new_page(viewport={"width": 1200, "height": 800})
                member.goto(base)
                register(member, "둘째", "installments-member@example.test", invite=invite)
                member.goto(base + "/tools/#schedules")
                shared = member.locator("#schedule-list .item").filter(has_text="가구 할부")
                expect(shared).to_contain_text("할부 총액 10,001원")
                expect(shared).to_contain_text("다음 기록일 2024-01-31 · 3,334원")
                expect(shared).to_contain_text("장부에 저장됨 0회 / 전체 3회")
                expect(member.get_by_role("button", name="도래한 거래 기록")).to_have_count(0)
                member.goto(base + "/?month=2024-02")
                expect(member.locator("#out-total")).to_have_text("0원")
                stale = context.new_page()
                for page in (owner, stale):
                    page.goto(base + "/tools/#schedules")
                    expect(page.locator("#schedule-list")).to_contain_text("월 납부")
                def backlog_row(page):
                    return page.locator("#schedule-list .item").filter(has_text="월 납부")

                def drop_reply(route):
                    reply = route.fetch()
                    assert reply.ok and reply.json()["posted_count"] == 120
                    route.abort("connectionreset")

                path = f"**/api/schedules/{backlog}/post-*"
                owner.route(path, drop_reply)
                dialogs = []
                with owner.expect_event("requestfailed", predicate=lambda r: "/post-" in r.url):
                    approve(owner, backlog_row(owner), dialogs)
                # This other tab still displays the first 120 installments.
                with stale.expect_response(lambda r: "/post-" in r.url) as repeated:
                    approve(stale, backlog_row(stale), dialogs)
                assert repeated.value.ok, repeated.value.text()
                records = owner.request.get(base + "/api/schedules").json()
                actual = next(s for s in records if s["id"] == backlog)["posted_count"]
                assert actual == 120, f"Two confirmations for the first 120 installments posted {actual}"
                assert repeated.value.json()["posted_count"] == 0
                expect(stale.locator("#notice")).to_contain_text("이미 기록")
                expected = "1,079,999,999,999,999,880원"
                for message in dialogs:
                    assert "120" in message and "1900-01-31" in message and "1909-12-31" in message and expected in message, message
                owner.unroute(path)
                later = owner.request.get(base + "/api/summary?month=1910-01").json()
                assert later["transaction_count"] == 0, later
                installment = stale.locator("#schedule-list .item").filter(has_text="가구 할부")
                for month in ("2024-01", "2024-02", "2024-03"):
                    assert owner.request.get(base + "/api/summary?month=" + month).json()["net_expense_krw"] == 0
                approve(stale, installment, dialogs)
                expect(installment).to_contain_text("일정 완료")
                expect(installment).to_contain_text("최근 기록 2024-03-31 · 3,333원")
                for date, amount in (("2024-01-31", 3334), ("2024-02-29", 3334), ("2024-03-31", 3333)):
                    rows = owner.request.get(base + "/api/entries?month=" + date[:7]).json()
                    assert [(row["transaction_date"], row["amount_krw"]) for row in rows] == [(date, amount)]
                    member.goto(base + "/?month=" + date[:7])
                    expect(member.locator("#out-total")).to_have_text(f"{amount:,}원")
                assert "10,001원" in dialogs[-1] and "2024-03-31" in dialogs[-1]
                member.goto(base + "/tools/#schedules")
                expect(shared).to_contain_text("장부에 저장됨 3회 / 전체 3회")
                expect(shared).to_contain_text("최근 기록 2024-03-31 · 3,333원")
                capture(member, "schedules-shared-desktop.png")

                owner.goto(base + "/tools/?scope=personal#schedules")
                expect(owner.locator("#schedule-list")).to_contain_text("등록된 일정이 없습니다.")
                schedule(owner.request, base, name="개인 일정", mode="installment", start_date="2024-02-29",
                         amount_krw=5500, count=1)
                owner.reload()
                private = owner.locator("#schedule-list .item").filter(has_text="개인 일정")
                expect(owner.locator("#schedules-scope")).to_have_text("내 장부")
                expect(private).to_contain_text("다음 기록일 2024-02-29 · 5,500원")
                expect(private).to_contain_text("장부에 저장됨 0회 / 전체 1회")
                capture(owner, "schedules-personal-upcoming-mobile.png")
                approve(owner, private, dialogs)
                expect(private).to_contain_text("일정 완료")
                expect(private).to_contain_text("최근 기록 2024-02-29 · 5,500원")
                capture(owner, "schedules-personal-completed-mobile.png")
                assert owner.request.get(base + "/api/summary?month=2024-02").json()["net_expense_krw"] == 5500
                row = owner.request.get(base + "/api/entries?month=2024-02").json()[0]
                entry_url = base + "/api/entries/" + row["id"]
                edited = owner.request.patch(entry_url, headers={"If-Match": f'"{row["revision"]}"'},
                                             data={"transaction_date": "2024-03-05", "amount_krw": 6000})
                assert edited.ok, edited.text()
                owner.reload()
                expect(private).to_contain_text("최근 기록 2024-03-05 · 6,000원 (예정일 2024-02-29)")
                assert owner.request.get(base + "/api/summary?month=2024-02").json()["net_expense_krw"] == 0
                assert owner.request.get(base + "/api/summary?month=2024-03").json()["net_expense_krw"] == 6000
                revision = edited.json()["revision"]
                deleted = owner.request.delete(entry_url, headers={"If-Match": f'"{revision}"'})
                assert deleted.ok, deleted.text()
                owner.reload()
                expect(private).to_contain_text("일정 완료")
                expect(private).to_contain_text("장부에서 삭제됨 1회")
                expect(private).not_to_contain_text("최근 기록")
                assert owner.request.get(base + "/api/summary?month=2024-03").json()["net_expense_krw"] == 0
                member.reload()
                expect(shared).to_contain_text("일정 완료")
                expect(member.locator("#schedule-list")).not_to_contain_text("개인 일정")
                assert member.request.get(base + "/api/summary?month=2024-02").json()["net_expense_krw"] == 3334


if __name__ == "__main__":
    main(verify, "personal and shared schedule status, bounded replay, and month-end installments")
