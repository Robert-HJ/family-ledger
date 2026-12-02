"""Household ledger HTTP API and its same-origin web application."""

import importlib
import os
import re
import sqlite3
from calendar import monthrange
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from threading import Lock
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from ledger.auth import current_user, write_user
from ledger.auth import router as auth_router
from ledger.monthly import Entry, MonthlyTotals, monthly_totals
from ledger.shopping import router as shopping_router
from ledger.shopping_push import router as shopping_device_router, shopping_push_worker
from ledger.storage import (
    DETAIL_FIELDS,
    ENTRY_FIELDS,
    LINKED_REFUND_CONFLICT,
    PUBLIC_ENTRY,
    Amount,
    DetailedEntryFields,
    DetailID,
    Kind,
    Label,
    Note,
    Tags,
    connection,
    entry_json,
    initialize,
    insert_entry,
    public_entry,
    resolve_entry_details,
    save_entry_details,
)

ROOT = Path(__file__).resolve().parents[1]


class NewEntry(DetailedEntryFields):
    client_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ]


class EntryChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transaction_date: str | None = None
    kind: Kind | None = None
    amount_krw: Amount | None = None
    category: Label | None = None
    account: Label | None = None
    counter_account: Label | None = None
    memo: Note | None = None
    payer_id: DetailID | None = None
    merchant: Label | None = None
    tags: Tags | None = None
    original_entry_id: DetailID | None = None


def selected_month(month: str | None = None):
    if month is None:
        return datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m")
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month) or month.startswith("0000"):
        raise HTTPException(422, "월은 YYYY-MM 형식으로 입력하세요.")
    return month


def month_rows(db, household_id, month):
    return db.execute(
        PUBLIC_ENTRY
        + """
        WHERE e.household_id=? AND e.deleted=0
          AND e.transaction_date >= ? AND e.transaction_date < ?
        ORDER BY e.transaction_date DESC, e.rowid DESC
    """,
        (household_id, month + "-01", month + "-32"),
    ).fetchall()


def month_entries(db, household_id, month, paths):
    records = [entry_json(row) for row in month_rows(db, household_id, month)]
    for record in records:
        if record["kind"] in ("expense", "refund") and (resolved := paths.get(record["category"])):
            record["report_group"], record["report_category"] = resolved
    return records


def entry_to_change(db, user, entry_id, if_match):
    record = public_entry(db, user["household_id"], entry_id, include_debit_bank=True)
    if record["author_id"] != user["id"]:
        raise HTTPException(403, "작성자만 거래를 수정하거나 삭제할 수 있습니다.")
    if if_match is None:
        raise HTTPException(428, "거래 목록을 새로고침하거나 앱을 업데이트한 뒤 거래를 다시 열어 주세요.")
    if if_match != [f'"{record["revision"]}"']:
        raise HTTPException(412, "거래 내용이 바뀌었습니다. 최신 거래 내용을 다시 열어 확인해 주세요.")
    return record


@asynccontextmanager
async def lifespan(app):
    initialize(app)
    async with shopping_push_worker(app):
        yield


def create_app(db_path=None, *, extra_routers=()):
    app = FastAPI(title="가족 가계부", lifespan=lifespan, docs_url=None, redoc_url=None)
    default_db = Path.home() / ".local" / "share" / "family-ledger" / "ledger.sqlite3"
    app.state.db_path = Path(db_path or os.environ.get("LEDGER_DB") or default_db)
    app.state.initialized = False
    app.state.shopping_push_enabled = False
    app.state.init_lock = Lock()
    app.state.secure_cookie = os.environ.get("LEDGER_INSECURE_DEV") != "1"
    configured_origin = os.environ.get("LEDGER_PUBLIC_ORIGIN", "").rstrip("/")
    try:
        extensions = importlib.import_module("ledger.extensions")
    except ModuleNotFoundError as exc:
        if exc.name != "ledger.extensions":
            raise
        extensions = None
    app.state.extension_init = getattr(extensions, "initialize", None)
    report_category_paths = getattr(extensions, "report_category_paths", None)

    @app.middleware("http")
    async def protect_browser_writes(request, call_next):
        api = request.url.path.startswith("/api/")
        if api and request.method not in ("HEAD", "GET", "OPTIONS"):
            origin = request.headers.get("origin")
            allowed_origin = configured_origin or str(request.base_url).rstrip("/")
            if (origin is not None and origin != allowed_origin) or request.headers.get(
                "sec-fetch-site"
            ) == "cross-site":
                return JSONResponse({"detail": "이 요청의 출처를 확인할 수 없습니다."}, 403)
            media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
            if request.method != "DELETE" and media_type != "application/json":
                return JSONResponse({"detail": "JSON 요청 형식이 필요합니다."}, 415)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        if api:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Never echo credentials or imported personal data back in validation output.
        errors = exc.errors()
        first = errors[0] if errors else {}
        loc = ".".join(str(x) for x in first.get("loc", ()) if x not in ("body", "query"))
        detail = f"입력값을 확인하세요 ({loc})." if loc else "입력값을 확인하세요."
        return JSONResponse({"detail": detail}, 422)

    @app.exception_handler(sqlite3.IntegrityError)
    async def integrity_error(request, exc):
        if str(exc) != LINKED_REFUND_CONFLICT:
            raise exc
        return JSONResponse({"detail": "연결 환불과 충돌합니다. 연결된 거래를 먼저 확인하세요."}, 409)

    app.include_router(auth_router)
    app.include_router(shopping_router)
    app.include_router(shopping_device_router)

    @app.get("/api/entries")
    def entries(
        category_paths: bool = False, month=Depends(selected_month), user=Depends(current_user), db=Depends(connection)
    ):
        household_id = user["household_id"]
        paths = {}
        if category_paths and report_category_paths is not None and app.state.extension_init is not None:
            paths = report_category_paths(db, household_id)
        return month_entries(db, household_id, month, paths)

    if extensions is not None:
        @app.get("/api/month-close")
        def month_close(
            as_of: str | None = None, month=Depends(selected_month),
            user=Depends(current_user), db=Depends(connection),
        ):
            family = user["household_id"]
            year, number = map(int, month.split("-"))
            end = date(year, number, monthrange(year, number)[1]).isoformat()
            cutoff = extensions.assets.cutoff_date(as_of)
            if as_of is not None and cutoff > end:
                raise HTTPException(422, "카드 잔액 기준일은 조회할 달의 마지막 날까지 선택하세요.")
            cutoff = min(end, cutoff)
            # Category seeding can write on a new ledger; finish it before the read transaction.
            extensions.planning.ensure_categories(db, family)
            with db:
                db.execute("BEGIN")
                paths = report_category_paths(db, family)
                snapshot = {
                    "month": month,
                    "entries": month_entries(db, family, month, paths),
                    "assets": extensions.assets.asset_snapshot(db, family, cutoff),
                    "budgets": extensions.planning.budget_results(db, family, month),
                }
            return JSONResponse(snapshot)

    @app.get("/api/summary")
    def summary(month=Depends(selected_month), user=Depends(current_user), db=Depends(connection)):
        household_id = user["household_id"]
        projected = (
            Entry(
                household_id, date.fromisoformat(r["transaction_date"]), r["kind"], r["amount_krw"]
            )
            for r in month_rows(db, household_id, month)
        )
        totals = monthly_totals(projected, household_id=household_id)
        return asdict(totals.get(month, MonthlyTotals()))

    @app.post("/api/entries", status_code=201)
    def add_entry(payload: NewEntry, user=Depends(write_user), db=Depends(connection)):
        fields = payload.model_dump(mode="json", exclude={"client_id"})
        with db:
            return insert_entry(db, user, payload.client_id, fields)

    @app.get("/api/entries/{entry_id}")
    def get_entry(entry_id: str, user=Depends(current_user), db=Depends(connection)):
        return public_entry(db, user["household_id"], entry_id)

    @app.patch("/api/entries/{entry_id}")
    def patch_entry(
        entry_id: str, payload: EntryChanges, user=Depends(write_user),
        if_match: Annotated[list[str] | None, Header()] = None, db=Depends(connection),
    ):
        changes = payload.model_dump(exclude_unset=True)
        with db:
            current = entry_to_change(db, user, entry_id, if_match)
            if not changes:
                raise HTTPException(422, "변경할 값을 입력하세요.")
            data = {key: current[key] for key in (*ENTRY_FIELDS, *DETAIL_FIELDS)}
            try:
                updated = DetailedEntryFields.model_validate(data | changes).model_dump(mode="json")
            except ValidationError:
                raise HTTPException(422, "변경할 거래의 날짜·금액·분류·자산을 확인하세요.")
            updated = resolve_entry_details(db, user, updated, current=current)
            values = [updated[key] for key in ENTRY_FIELDS]
            db.execute(
                """
               UPDATE entries SET transaction_date=?,kind=?,amount_krw=?,category=?,account=?,counter_account=?,memo=?,
                                  debit_bank_account=?
               WHERE id=? AND household_id=? AND author_id=? AND deleted=0
            """,
                (*values, updated["debit_bank_account"], entry_id, user["household_id"], user["id"]),
            )
            save_entry_details(db, entry_id, user["id"], updated)
            return public_entry(db, user["household_id"], entry_id)

    @app.delete("/api/entries/{entry_id}", status_code=204)
    def delete_entry(
        entry_id: str, user=Depends(write_user),
        if_match: Annotated[list[str] | None, Header()] = None, db=Depends(connection),
    ):
        with db:
            entry_to_change(db, user, entry_id, if_match)
            db.execute(
                "UPDATE entries SET deleted=1 WHERE id=? AND household_id=? AND author_id=?",
                (entry_id, user["household_id"], user["id"]),
            )
        return Response(status_code=204)

    for router in (*getattr(extensions, "routers", ()), *extra_routers):
        app.include_router(router)
    app.mount("/", StaticFiles(directory=ROOT / "web", html=True, check_dir=False), name="web")
    return app


app = create_app()
