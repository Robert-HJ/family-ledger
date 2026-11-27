"""Measure month close with synthetic entries, local Uvicorn, and headless Chromium.

Run from the repository root after installing requirements-test.txt and Playwright.
Set CHROMIUM to a local executable when Chromium is not on PATH.
"""

import argparse
from collections import Counter
from contextlib import closing, contextmanager
import json
from math import ceil
import os
from pathlib import Path
import platform
import shutil
import socket
import sqlite3
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import fastapi
import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ledger.storage import DetailedEntryFields, insert_entry, open_db

MONTH = "2025-12"
CUTOFF = MONTH + "-31"
QUERY = f"/api/month-close?month={MONTH}&as_of={CUTOFF}"
PAGE = f"/?month={MONTH}"
CARD = "측정 카드"
BANK = "측정 계좌"

# Running this in the page excludes Playwright transport and polling time.
# A second animation callback gives the browser an intervening paint opportunity.
MEASURE = """
({target, visible, rows}) => {
  window.monthCloseSample = new Promise((resolve, reject) => {
    let start = target ? null : 0;
    const check = () => {
      if (start === null) return;
      const element = document.querySelector(visible);
      if (!element || element.hidden || !element.textContent.trim()) return;
      if (rows !== null &&
          document.querySelectorAll("#month-close-entries .entry-row").length !== rows) return;
      observer.disconnect();
      clearTimeout(timeout);
      const committed = performance.now();
      const resource = performance.getEntriesByType("resource").find(
        item => new URL(item.name).pathname === "/api/month-close");
      requestAnimationFrame(() => requestAnimationFrame(() => resolve({
        dom_ms: committed - start,
        frame_ms: performance.now() - start,
        resource_ms: resource?.duration ?? null,
        after_response_dom_ms: resource ? committed - resource.responseEnd : null,
        detail_nodes: document.querySelectorAll("#month-close-entries *").length,
      })));
    };
    const observer = new MutationObserver(check);
    observer.observe(document, {childList: true, subtree: true, attributes: true});
    if (target) document.addEventListener("click", function onClick(event) {
      if (!event.target.closest(target)) return;
      document.removeEventListener("click", onClick, true);
      start = performance.now();
    }, true);
    const timeout = setTimeout(() => {
      observer.disconnect();
      const actual = document.querySelectorAll("#month-close-entries .entry-row").length;
      reject(new Error(`Waiting for ${visible} after ${target}: expected ${rows} rows, got ${actual}; `
                       + document.querySelector(visible)?.textContent.trim().slice(0, 120)));
    }, 10000);
    check();
  });
}
"""


@contextmanager
def native_server(db_path):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        fd = listener.fileno()
        base = f"http://127.0.0.1:{listener.getsockname()[1]}"
        process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "ledger.server:app", "--fd", str(fd),
             "--workers", "1", "--no-access-log", "--log-level", "warning"],
            cwd=ROOT, pass_fds=(fd,),
            env={**os.environ, "LEDGER_DB": str(db_path), "LEDGER_INSECURE_DEV": "1",
                 "LEDGER_PUBLIC_ORIGIN": base},
        )
        try:
            with httpx.Client(base_url=base, timeout=0.25, trust_env=False) as probe:
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError(f"Uvicorn exited with {process.returncode}")
                    try:
                        probe.get("/").raise_for_status()
                        break
                    except httpx.TransportError:
                        time.sleep(0.05)
                else:
                    raise RuntimeError("Uvicorn did not start")
            yield base
        finally:
            process.terminate()
            process.wait(timeout=10)


def seed(base, db_path, count, months):
    with httpx.Client(base_url=base, trust_env=False) as client:
        user = client.post("/api/auth/register", json={
            "name": "측정 계정", "household_name": "가상 장부",
            "email": "benchmark@example.test", "password": "synthetic-only-password",
        }).raise_for_status().json()
        for name, kind in [(CARD, "credit_card"), ("두 번째 카드", "credit_card"),
                           (BANK, "bank"), ("현금", "cash")]:
            client.put("/api/assets", json={
                "name": name, "kind": kind, "opening_balance_krw": 0,
            }).raise_for_status()
        for category in ("", "식비", "생활용품"):
            client.put("/api/budgets", json={
                "month": MONTH, "category": category, "amount_krw": 2_000_000,
            }).raise_for_status()
        cookies = [
            {"name": item.name, "value": item.value, "url": base}
            for item in client.cookies.jar
        ]

    year, month = map(int, MONTH.split("-"))
    monthly_count, remainder = divmod(count, months)
    schedule = {}
    expected = Counter()
    with closing(open_db(db_path)) as db, db:
        for offset in range(months - 1, -1, -1):
            row_year, row_month = divmod(year * 12 + month - 1 - offset, 12)
            period = f"{row_year:04d}-{row_month + 1:02d}"
            planned = schedule[period] = monthly_count + int(offset < remainder)
            for index in range(planned):
                pattern = index % 20
                kind = "expense"
                category = ("식비", "생활용품", "미분류", "건강")[index % 4]
                account = CARD if pattern < 11 else "두 번째 카드" if pattern < 15 else "현금"
                counter = ""
                if pattern == 16:
                    kind, category, account = "income", "급여", BANK
                elif pattern == 17:
                    kind, category, account = "refund", "식비", CARD
                elif pattern == 18:
                    kind, category, account, counter = "card_payment", "이체", BANK, CARD
                elif pattern == 19:
                    kind, category, account, counter = "transfer", "이체", BANK, "현금"
                identifier = f"{period}-{index}"
                fields = DetailedEntryFields(
                    transaction_date=f"{period}-{1 + index % 28:02d}",
                    kind=kind, category=category, account=account, counter_account=counter,
                    amount_krw=1000 + index, memo=f"가상 거래 {identifier}",
                    merchant="가상 상점", tags=["측정", "가상"],
                )
                insert_entry(db, user, identifier, fields.model_dump(mode="json"))
                if period == MONTH:
                    expected["card"] += CARD in (account, counter)
                    expected["budget"] += kind in ("expense", "refund")
                    expected["uncategorized"] += category == "미분류"
    return cookies, schedule, expected


def summary(values):
    ordered = sorted(values)
    return {"n": len(ordered), "median": round(statistics.median(ordered), 2),
            "p95": round(ordered[ceil(0.95 * len(ordered)) - 1], 2)}


def summarized(samples):
    return {key: summary([sample[key] for sample in samples if sample[key] is not None])
            for key in samples[0] if any(sample[key] is not None for sample in samples)}


def http_sample(client, expected):
    start = time.perf_counter_ns()
    response = client.get(QUERY).raise_for_status()
    elapsed = (time.perf_counter_ns() - start) / 1_000_000
    body = response.json()
    assert len(body["entries"]) == expected
    assert len(body["budgets"]) == 3
    assert body["assets"]["as_of"] == CUTOFF
    return elapsed, len(response.content)


def browser_samples(base, cookies, entry_count, detail_counts, count, cold_count):
    from playwright.sync_api import sync_playwright

    chromium = os.environ.get("CHROMIUM") or shutil.which("chromium")
    options = {"executable_path": chromium} if chromium else {}
    net = "#month-close-net"
    detail = "#month-close-detail"
    close = "#month-close > summary"
    result = {key: [] for key in ("fresh_context_deep_link", "open_after_baseline",
                                  "budget", "card", "uncategorized")}

    def measure_click(page, target, visible, rows=None):
        page.evaluate(MEASURE, {"target": target.split(":has-text")[0], "visible": visible, "rows": rows})
        page.locator(target).click()
        sample = page.evaluate("window.monthCloseSample")
        if rows is not None:
            # Drilldown uses the existing snapshot; the original fetch is not part of its duration.
            del sample["resource_ms"], sample["after_response_dom_ms"]
        return sample

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(**options)
        for _ in range(cold_count):
            with browser.new_context(locale="ko-KR") as context:
                context.add_cookies(cookies)
                page = context.new_page()
                page.add_init_script(f"({MEASURE})({json.dumps({'target': None, 'visible': net, 'rows': None})})")
                page.goto(base + PAGE + "#month-close")
                result["fresh_context_deep_link"].append(page.evaluate("window.monthCloseSample"))

        with browser.new_context(locale="ko-KR") as context:
            context.add_cookies(cookies)
            page = context.new_page()
            for sample_index in range(count + 1):
                page.goto(base + PAGE)
                page.wait_for_function(
                    """count => document.querySelectorAll("#entry-list .entry-row").length === count
                       && document.querySelector("#ledger-balances").children.length > 0""",
                    arg=entry_count,
                )
                opened = measure_click(page, close, net)
                if sample_index == 0:
                    continue
                result["open_after_baseline"].append(opened)
                for label, target in {
                    "budget": "#month-close-budgets button:has-text('장부 전체')",
                    "card": "#month-close-cards button:has-text('측정 카드')",
                    "uncategorized": "#month-close-review-uncategorized",
                }.items():
                    result[label].append(measure_click(page, target, detail, detail_counts[label]))
        version = browser.version
        browser.close()
    return {
        "chromium": version,
        "viewport": "1280x720 headless desktop",
        **{key: summarized(values) for key, values in result.items()},
    }


def measure(db_path, count, months, samples, cold_samples, browser_count):
    with native_server(db_path) as base:
        cookies, schedule, detail_counts = seed(base, db_path, count, months)

    entry_count = schedule[MONTH]
    raw_cookies = {cookie["name"]: cookie["value"] for cookie in cookies}
    cold = []
    for _ in range(cold_samples):
        with native_server(db_path) as base:
            with httpx.Client(base_url=base, cookies=raw_cookies, trust_env=False) as client:
                cold.append(http_sample(client, entry_count)[0])
    with native_server(db_path) as base:
        with httpx.Client(base_url=base, cookies=raw_cookies, trust_env=False) as client:
            _, payload_bytes = http_sample(client, entry_count)
            steady = [http_sample(client, entry_count)[0] for _ in range(samples)]
        for cookie in cookies:
            cookie["url"] = base
        browser = (
            browser_samples(base, cookies, entry_count, detail_counts, browser_count, cold_samples)
            if browser_count else None
        )
    return {
        "scope": "One shared household, one authenticated owner, disposable SQLite",
        "entries_by_month": schedule, "total_entries": count, "detail_rows": detail_counts,
        "response_bytes": payload_bytes, "http_first_report_ms": summary(cold),
        "http_repeated_keepalive_ms": summary(steady), "browser": browser,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shape", choices=["distributed", "concentrated", "both"], default="both")
    parser.add_argument("--api-samples", type=int, default=30)
    parser.add_argument("--browser-samples", type=int, default=20, help="0 measures HTTP only")
    parser.add_argument("--cold-samples", type=int, default=5)
    args = parser.parse_args()
    if min(args.api_samples, args.cold_samples) < 1 or args.browser_samples < 0:
        parser.error("API and cold samples must be positive, browser samples cannot be negative")

    result = {
        "environment": {"platform": platform.platform(), "python": platform.python_version(),
                        "sqlite": sqlite3.sqlite_version, "uvicorn": uvicorn.__version__,
                        "fastapi": fastapi.__version__},
        "definitions": {
            "http_first_report_ms": "First authenticated report on a fresh server after startup/static probe; OS caches uncontrolled",
            "http_repeated_keepalive_ms": "Full HTTP response on reused localhost connection after one report; excludes client JSON decode",
            "fresh_context_deep_link": "Navigation start to panel DOM and next paint opportunity, empty context cache, warm server",
            "open_after_baseline": "Trusted summary click to panel DOM and next paint opportunity; new page document per sample",
            "budget/card/uncategorized": "Trusted click to populated detail DOM and next paint opportunity on the loaded snapshot",
            "p95": "Nearest-rank percentile",
        },
    }
    shapes = {"distributed": 31, "concentrated": 1}
    if args.shape != "both":
        shapes = {args.shape: shapes[args.shape]}
    with TemporaryDirectory() as directory:
        for name, months in shapes.items():
            result[name] = measure(Path(directory) / f"{name}.sqlite3", 2100, months,
                                   args.api_samples, args.cold_samples, args.browser_samples)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
