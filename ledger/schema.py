"""Check previously upgraded databases before any table can be recreated."""

SCHEMA_VERSION = 8
HOUSEHOLD_ARCHIVE_ID = int.from_bytes(b"FLHB", "big")


def check_versioned_tables(db, version):
    if version < 2:
        return
    # Missing shared records or revocations must not be silently re-created as empty tables.
    required_tables = {
        "households", "users", "revoked_members", "recovery_codes", "sessions", "invites", "auth_attempts",
        "entries", "entry_details", "asset_settings", "exchange_previews", "exchange_batches", "exchange_items",
        "planning_categories", "planning_category_paths", "planning_budgets", "planning_templates",
    }
    if version >= 5:
        required_tables.add("exchange_batch_receipts")
    if version >= 6:
        required_tables.update({"personal_ledgers", "personal_sessions"})
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if required_tables - tables:
        missing = ", ".join(sorted(required_tables - tables))
        raise ValueError(f"DB 버전 {version}의 필수 테이블 누락 ({missing}). 정상 백업을 확인하세요.")
    columns = {row[1] for row in db.execute("PRAGMA table_info(entry_details)")}
    required = {"entry_id", "payer_id", "merchant", "tags_json", "original_entry_id"}
    if not required.issubset(columns):
        raise ValueError(f"DB 버전 {version}의 거래 상세 테이블이 불완전합니다. 정상 백업을 확인하세요.")
    trigger = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='trigger' AND name='protect_refunded_expense' AND tbl_name='entries'"
    ).fetchone()
    if trigger is None:
        raise ValueError(f"DB 버전 {version}의 연결 환불 보호 규칙이 없습니다. 정상 백업을 확인하세요.")
    entries = {row[1] for row in db.execute("PRAGMA table_info(entries)")}
    if version >= 3 and "recorded_at" not in entries:
        raise ValueError(f"DB 버전 {version}의 거래 기록 시각 열이 없습니다. 정상 백업을 확인하세요.")
    if version >= 4:
        links = {row[1] for row in db.execute("PRAGMA table_info(debit_card_links)")}
        if "debit_bank_account" not in entries or not {"household_id", "name", "bank_account"} <= links:
            raise ValueError(f"DB 버전 {version}의 체크카드 연결 정보가 불완전합니다. 정상 백업을 확인하세요.")
    if version >= 5:
        receipts = {row[1] for row in db.execute("PRAGMA table_info(exchange_batch_receipts)")}
        if not {"batch_id", "first_date", "last_date", "recorded_at"} <= receipts:
            raise ValueError(f"DB 버전 {version}의 엑셀 가져오기 기록이 불완전합니다. 정상 백업을 확인하세요.")
    if version >= 6:
        for table, fields in (("personal_ledgers", {"user_id", "household_id"}), ("personal_sessions", {"digest"})):
            if not fields <= {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                raise ValueError(f"DB 버전 {version}의 개인 장부 정보가 불완전합니다 ({table}). 정상 백업을 확인하세요.")

    if version >= 7:
        for table, fields in (
            ("contribution_receipts", {"id", "household_id", "shared_account", "transaction_date", "amount_krw", "cancelled"}),
            ("personal_contributions", {"id", "household_id", "personal_account", "receipt_id", "revision"}),
            ("contribution_requests", {"household_id", "client_id", "request_hash", "contribution_id"}),
            ("card_statements", {"household_id", "card", "statement_date", "statement_amount_krw"}),
        ):
            if not fields <= {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                raise ValueError(f"DB 버전 {version}의 필수 테이블 또는 열이 없습니다 ({table}). 정상 백업을 확인하세요.")

    if version >= 8:
        for table, fields in (
            ("shopping_items", {"id", "household_id", "author_id", "client_id", "name", "list_name", "purchased_at"}),
            ("shopping_notifications", {"item_id", "recipient_id", "household_id", "read_at"}),
            ("shopping_push_devices", {"token", "session_digest"}),
            ("shopping_push_deliveries", {"item_id", "token", "retry_at"}),
        ):
            if not fields <= {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                raise ValueError(f"DB 버전 {version}의 장보기 테이블 또는 열이 없습니다 ({table}). 정상 백업을 확인하세요.")
