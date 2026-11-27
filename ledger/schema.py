"""Check previously upgraded databases before any table can be recreated."""

SCHEMA_VERSION = 3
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
    if version >= 3 and not any(row[1] == "recorded_at" for row in db.execute("PRAGMA table_info(entries)")):
        raise ValueError(f"DB 버전 {version}의 거래 기록 시각 열이 없습니다. 정상 백업을 확인하세요.")
