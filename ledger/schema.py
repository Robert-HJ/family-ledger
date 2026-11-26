"""Check previously upgraded databases before any table can be recreated."""


def check_versioned_tables(db, version):
    if version != 2:
        return
    columns = {row[1] for row in db.execute("PRAGMA table_info(entry_details)")}
    required = {"entry_id", "payer_id", "merchant", "tags_json", "original_entry_id"}
    if not required.issubset(columns):
        raise ValueError("DB 버전 2의 거래 상세 테이블이 불완전합니다. 정상 백업을 확인하세요.")
    trigger = db.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='trigger' AND name='protect_refunded_expense' AND tbl_name='entries'"
    ).fetchone()
    if trigger is None:
        raise ValueError("DB 버전 2의 연결 환불 보호 규칙이 없습니다. 정상 백업을 확인하세요.")
