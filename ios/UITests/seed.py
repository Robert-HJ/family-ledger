"""Populate the disposable loopback server with one synthetic household."""

import json
from datetime import datetime
from http.cookiejar import CookieJar
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from zoneinfo import ZoneInfo

ORIGIN = "http://127.0.0.1:8194"


def write(client, path, payload, method="POST"):
    request = Request(
        f"{ORIGIN}/api/{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Origin": ORIGIN},
        method=method,
    )
    with client.open(request, timeout=10) as response:
        return json.load(response)


def main():
    owner = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    peer = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    owner_user = write(owner, "auth/register", {
        "email": "owner@ledger-ui.example", "password": "fixture-ui-password",
        "name": "Fixture Owner", "household_name": "Fixture Household",
    })
    invite = write(owner, "invites", {})
    write(peer, "auth/register", {
        "email": "peer@ledger-ui.example", "password": "fixture-ui-password",
        "name": "Fixture Family Member", "invite_code": invite["code"],
    })
    with owner.open(f"{ORIGIN}/api/categories", timeout=10) as response:
        paths = {category["path"] for category in json.load(response)}
    assert {"식비 > 장보기", "식비 > 외식"} <= paths
    write(owner, "assets", {"name": "Fixture UI Cash", "kind": "cash", "opening_balance_krw": 0}, method="PUT")
    first = datetime.now(ZoneInfo("Asia/Seoul")).date().replace(day=1).isoformat()
    write(peer, "entries", {
        "client_id": "ui-fixture-family-expense", "transaction_date": first,
        "kind": "expense", "amount_krw": 3000, "category": "식비",
        "account": "Fixture Card", "merchant": "Fixture Family Grocery",
        "memo": "Fixture Grocery Memo", "payer_id": owner_user["id"], "tags": ["weekly"],
    })
    write(owner, "schedules", {
        "name": "Fixture Schedule", "mode": "installment", "start_date": first,
        "count": 2, "kind": "expense", "amount_krw": 5001,
        "category": "생활용품", "account": "Fixture Card", "memo": "Fixture Schedule Expense",
    })

    refresh_reader = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
    write(refresh_reader, "auth/register", {
        "email": "refresh-reader@ledger-ui.example", "password": "fixture-ui-password",
        "name": "Fixture Refresh Reader", "household_name": "Fixture Refresh Household",
    })
    refresh_invite = write(refresh_reader, "invites", {})
    write(build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar())), "auth/register", {
        "email": "refresh-author@ledger-ui.example", "password": "fixture-ui-password",
        "name": "Fixture Refresh Author", "invite_code": refresh_invite["code"],
    })


if __name__ == "__main__":
    main()
