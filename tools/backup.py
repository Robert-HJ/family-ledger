"""Create or restore a verified SQLite ledger snapshot at a new path."""

import argparse
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ledger.schema import HOUSEHOLD_ARCHIVE_ID, SCHEMA_VERSION, check_versioned_tables


# Version 0 is the initial, unversioned schema. Extra application tables
# travel with the whole database, including imports and future settings.
SUPPORTED_SCHEMA_VERSIONS = range(SCHEMA_VERSION + 1)
REQUIRED_COLUMNS = {
    "households": {"id", "name"},
    "users": {"id", "household_id", "role", "password_hash"},
    "entries": {"id", "household_id", "transaction_date", "kind", "amount_krw"},
    "sessions": {"digest", "user_id", "expires_at"},
    "invites": {"digest", "household_id", "expires_at", "accepted_by"},
    "auth_attempts": {"source", "action", "recorded_at"},
}
# Explicit row and column scope. In particular, never copy the source schema or
# SQLite pages, which can retain discarded rows even after they were deleted.
HOUSEHOLD_TABLES = (
    ("households", "id,name", "id=?"),
    ("users", "id,household_id,email,name,role,password_hash", "household_id=?"),
    ("revoked_members", "user_id,revoked_at",
     "user_id IN (SELECT id FROM users WHERE household_id=?)"),
    ("shopping_items", "id,household_id,author_id,client_id,name,list_name,purchased_at", "household_id=?"),
    ("shopping_notifications", "item_id,recipient_id,household_id,read_at", "household_id=?"),
    ("entries", "id,household_id,author_id,client_id,request_hash,transaction_date,kind,"
     "amount_krw,category,account,counter_account,memo,deleted", "household_id=?"),
    ("entry_details", "entry_id,payer_id,merchant,tags_json,original_entry_id",
     "entry_id IN (SELECT id FROM entries WHERE household_id=?)"),
    ("asset_settings", "household_id,name,kind,opening_balance_krw", "household_id=?"),
    ("card_statements", "household_id,card,statement_date,statement_amount_krw", "household_id=?"),
    ("contribution_receipts", "id,household_id,shared_account,transaction_date,amount_krw,cancelled", "household_id=?"),
    ("debit_card_links", "household_id,name,bank_account", "household_id=?"),
    ("planning_categories", "id,household_id,kind,name,parent_id,path,archived", "household_id=?"),
    ("planning_category_paths", "household_id,kind,path,category_id", "household_id=?"),
    ("planning_budgets", "id,household_id,month,category_id,amount_krw", "household_id=?"),
    ("planning_templates", "id,household_id,author_id,client_id,data,mode,posted_count,removed", "household_id=?"),
    ("exchange_batches", "id,household_id,user_id,preview_id,selection,added,skipped,undone", "household_id=?"),
    ("exchange_batch_receipts", "batch_id,first_date,last_date,recorded_at",
     "batch_id IN (SELECT id FROM exchange_batches WHERE household_id=?)"),
    ("exchange_items", "household_id,source,row_number,batch_id,entry_id,changed", "household_id=?"),
)
EPHEMERAL_TABLES = (
    "sessions", "invites", "invite_rejoin_grants", "recovery_codes", "auth_attempts", "exchange_previews",
)
OPTIONAL_LEGACY_ENTRY_COLUMNS = ("recorded_at", "debit_bank_account")
ORDERED_TABLES = {"entries", "planning_templates", "exchange_batches", "shopping_items"}
SHOPPING_PUSH_TABLES = ("shopping_push_deliveries", "shopping_push_devices")


def check_snapshot(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(f"지원하지 않는 데이터베이스 버전입니다 ({version}).")
    check_versioned_tables(db, version)
    for table, required in REQUIRED_COLUMNS.items():
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if not required.issubset(columns):
            raise ValueError(f"가계부 필수 테이블 또는 열이 없습니다 ({table}).")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("데이터베이스 무결성 검사 실패")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("데이터베이스 관계 무결성 검사 실패")
    if version >= 7:
        check_contribution_targets(db)


def check_contribution_targets(db):
    # A household-only restore contains the shared receipt without its private source.
    # A cancelled receipt is historical and either bank may have changed kind since.
    if db.execute("""
        SELECT 1 FROM contribution_receipts r
        WHERE r.cancelled=0 AND NOT EXISTS (
            SELECT 1 FROM asset_settings a WHERE a.household_id=r.household_id
              AND a.name=r.shared_account AND a.kind='bank'
        )
        UNION ALL
        SELECT 1 FROM personal_contributions p JOIN contribution_receipts r ON r.id=p.receipt_id
        WHERE r.cancelled=0 AND NOT EXISTS (
            SELECT 1 FROM asset_settings a WHERE a.household_id=p.household_id
              AND a.name=p.personal_account AND a.kind='bank'
        ) LIMIT 1
    """).fetchone():
        raise ValueError("분담금에 연결된 자산이 은행 계좌가 아닙니다.")
    if db.execute("""
        SELECT 1 FROM contribution_receipts r JOIN personal_ledgers l ON l.household_id=r.household_id
        UNION ALL
        SELECT 1 FROM personal_contributions p JOIN contribution_receipts r ON r.id=p.receipt_id
        JOIN personal_ledgers l ON l.household_id=p.household_id JOIN users u ON u.id=l.user_id
        WHERE u.household_id!=r.household_id
        UNION ALL
        SELECT 1 FROM contribution_requests q JOIN personal_contributions p ON p.id=q.contribution_id
        WHERE q.household_id!=p.household_id LIMIT 1
    """).fetchone():
        raise ValueError("분담금의 개인 장부와 공동 장부 연결이 올바르지 않습니다.")


def check_destination(destination):
    if destination.name.endswith(("-wal", "-shm", "-journal")):
        raise ValueError("SQLite 보조 파일 이름을 대상으로 사용할 수 없습니다.")
    for suffix in ("", "-wal", "-shm", "-journal"):
        if os.path.lexists(str(destination) + suffix):
            raise FileExistsError(f"기존 파일을 보존했습니다: {destination}{suffix}")


@contextmanager
def new_snapshot(destination):
    destination = Path(destination).absolute()
    check_destination(destination)
    # Work next to the destination so publishing via link is both atomic
    # and no-clobber when another backup or restore starts concurrently.
    with tempfile.TemporaryDirectory(prefix=".ledger-copy-", dir=destination.parent) as stage:
        candidate = Path(stage) / "snapshot.sqlite3"
        candidate.touch(mode=0o600, exist_ok=False)
        yield candidate
        check_destination(destination)
        with candidate.open("rb") as file:
            os.fsync(file.fileno())
        os.link(candidate, destination)
        directory = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def open_source(source):
    source = Path(source).resolve(strict=True)
    return sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)


def copy_ledger(source, destination, *, restore=False):
    """Copy one committed snapshot atomically, preserving existing files."""
    with closing(open_source(source)) as src, new_snapshot(destination) as candidate:
        with closing(sqlite3.connect(candidate)) as dst:
            src.backup(dst, pages=256, sleep=0.05)
            dst.execute("PRAGMA journal_mode=DELETE")
            if dst.execute("PRAGMA application_id").fetchone()[0] == HOUSEHOLD_ARCHIVE_ID:
                raise ValueError("가구 백업 파일은 restore-household 명령으로 복원하세요.")
            check_snapshot(dst)
            has_shopping_push = dst.execute("PRAGMA user_version").fetchone()[0] >= 8
            if restore or has_shopping_push:
                dst.execute("PRAGMA secure_delete=ON")
                dst.execute("PRAGMA foreign_keys=ON")
                with dst:
                    if has_shopping_push:
                        for table in SHOPPING_PUSH_TABLES:
                            dst.execute(f"DELETE FROM {table}")
                    if restore:
                        # A snapshot may predate a logout or the use of an invite.
                        dst.execute("DELETE FROM sessions")
                        dst.execute("DELETE FROM invites WHERE accepted_by IS NULL")
            if has_shopping_push:
                # Remove residual tokens from devices deleted before this snapshot.
                dst.execute("VACUUM")


def check_household_archive(db, household_id):
    if db.execute("SELECT id FROM households").fetchall() != [(household_id,)]:
        raise ValueError("백업 파일의 가구가 지정한 가구와 일치하지 않습니다.")
    if db.execute("PRAGMA user_version").fetchone()[0] >= 6:
        if db.execute("SELECT 1 FROM personal_ledgers LIMIT 1").fetchone() or db.execute(
            "SELECT 1 FROM personal_sessions LIMIT 1"
        ).fetchone():
            raise ValueError("가구 백업 파일에 개인 장부 정보가 있습니다.")
    if db.execute("PRAGMA user_version").fetchone()[0] >= 7:
        for table in ("personal_contributions", "contribution_requests"):
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise ValueError(f"가구 백업 파일에 개인 분담금 정보가 있습니다 ({table}).")
    if db.execute("PRAGMA user_version").fetchone()[0] >= 8:
        for table in SHOPPING_PUSH_TABLES:
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise ValueError(f"가구 백업 파일에 알림 전송 정보가 있습니다 ({table}).")
    for table in EPHEMERAL_TABLES:
        if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise ValueError(f"가구 백업 파일에 임시 기록이 있습니다 ({table}).")
    for table, parent, key in (
        ("exchange_batches", "users", "user_id"),
        ("planning_budgets", "planning_categories", "category_id"),
    ):
        # Exchange authors and per-category budgets have application-level
        # relations. The empty category denotes a whole-household budget.
        ignore = " AND child.category_id!=''" if table == "planning_budgets" else ""
        if db.execute(f"""
            SELECT 1 FROM {table} child
            WHERE NOT EXISTS (
                SELECT 1 FROM {parent} parent
                WHERE parent.id=child.{key} AND parent.household_id=child.household_id
            ){ignore} LIMIT 1
        """).fetchone():
            raise ValueError(f"가구 기록의 연결이 올바르지 않습니다 ({table}).")


def check_debit_bank_targets(db):
    for table, account_column in (("entries", "debit_bank_account"), ("debit_card_links", "bank_account")):
        if db.execute(f"""
            SELECT 1 FROM {table} AS child
            WHERE child.{account_column} IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM asset_settings AS bank
                WHERE bank.household_id=child.household_id AND bank.name=child.{account_column}
                  AND bank.kind='bank'
            ) LIMIT 1
        """).fetchone():
            raise ValueError(f"체크카드의 연결 통장이 올바르지 않습니다 ({table}).")


def copy_household(source, destination, household_id, *, restore=False):
    """Rebuild a single household from a committed snapshot using the current schema."""
    from ledger.exchange import save_batch_receipts
    from ledger.server import create_app
    from ledger.storage import initialize

    with closing(open_source(source)) as src, new_snapshot(destination) as candidate:
        src.execute("PRAGMA trusted_schema=OFF")
        src.execute("BEGIN")
        check_snapshot(src)
        is_archive = src.execute("PRAGMA application_id").fetchone()[0] == HOUSEHOLD_ARCHIVE_ID
        if restore != is_archive:
            raise ValueError("원본으로 사용할 데이터베이스 또는 가구 백업 파일의 종류가 올바르지 않습니다.")
        if not src.execute("SELECT 1 FROM households WHERE id=?", (household_id,)).fetchone():
            raise ValueError("지정한 가구를 찾을 수 없습니다.")
        if src.execute("PRAGMA user_version").fetchone()[0] >= 6 and src.execute(
            "SELECT 1 FROM personal_ledgers WHERE household_id=?", (household_id,)
        ).fetchone():
            raise ValueError("개인 장부를 보존하려면 전체 백업과 복원 명령을 사용하세요.")
        if restore:
            check_household_archive(src, household_id)
        tables = {row[0] for row in src.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        entry_columns = {row[1] for row in src.execute("PRAGMA table_info(entries)")}

        # Build the empty candidate through normal startup migrations.
        initialize(create_app(candidate))
        with closing(sqlite3.connect(candidate)) as dst:
            dst.execute("PRAGMA journal_mode=DELETE")
            dst.execute("PRAGMA foreign_keys=ON")
            with dst:
                dst.execute("BEGIN")
                dst.execute("PRAGMA defer_foreign_keys=ON")
                for table, columns, scope in HOUSEHOLD_TABLES:
                    if table not in tables:  # Legacy versions may lack some extension tables.
                        continue
                    if restore and src.execute(
                        f"SELECT 1 FROM {table} WHERE ({scope}) IS NOT TRUE LIMIT 1", (household_id,)
                    ).fetchone():
                        raise ValueError(f"백업 파일에 지정한 가구 밖의 기록이 있습니다 ({table}).")
                    order = " ORDER BY rowid" if table in ORDERED_TABLES else ""
                    source_columns = columns
                    if table == "entries":
                        columns += "," + ",".join(OPTIONAL_LEGACY_ENTRY_COLUMNS)
                        source_columns += "," + ",".join(
                            column if column in entry_columns else "NULL" for column in OPTIONAL_LEGACY_ENTRY_COLUMNS
                        )
                    values = src.execute(
                        f"SELECT {source_columns} FROM {table} WHERE {scope}{order}", (household_id,),
                    )
                    placeholders = ",".join("?" for _ in values.description)
                    dst.executemany(f"INSERT INTO {table}({columns}) VALUES({placeholders})", values)
                if "exchange_batch_receipts" not in tables:
                    save_batch_receipts(dst)
                if not restore:
                    dst.execute(f"PRAGMA application_id={HOUSEHOLD_ARCHIVE_ID}")
                check_household_archive(dst, household_id)
                check_debit_bank_targets(dst)
                check_snapshot(dst)


def daily_backup(source, directory, *, now=None):
    """Publish a new snapshot before expiring this job's files in its dedicated directory."""
    timestamp = now or datetime.now(timezone.utc)
    stamp_format = "%Y%m%dT%H%M%S%fZ"
    directory = Path(directory)
    source = Path(source).resolve(strict=True)
    destination = directory / ("daily-" + timestamp.strftime(stamp_format) + ".sqlite3")
    copy_ledger(source, destination)
    cutoff = timestamp - timedelta(days=30)
    for candidate in directory.iterdir():
        match = re.fullmatch(r"daily-([0-9]{8}T[0-9]{12}Z)\.sqlite3", candidate.name)
        if not match or candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            created = datetime.strptime(match[1], stamp_format).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if created < cutoff and candidate.resolve() != source:
            candidate.unlink(missing_ok=True)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    household_actions = ("create-household", "restore-household")
    parser.add_argument("action", choices=["create", "restore", "daily", *household_actions])
    parser.add_argument("source", type=Path, help="원본 DB 또는 검증할 백업 파일")
    parser.add_argument("destination", type=Path, help="새 파일 경로 (daily는 예약 백업 전용 디렉터리)")
    parser.add_argument("--household-id", help="가구 백업이나 복원에 사용할 가구 ID")
    args = parser.parse_args()
    if args.action in household_actions and not args.household_id:
        parser.error("--household-id가 필요합니다.")
    if args.action not in household_actions and args.household_id is not None:
        parser.error("--household-id는 가구 백업이나 복원에서만 사용할 수 있습니다.")
    try:
        if args.action == "daily":
            output = daily_backup(args.source, args.destination)
        elif args.action in household_actions:
            output = args.destination
            copy_household(args.source, output, args.household_id, restore=args.action == "restore-household")
        else:
            output = args.destination
            copy_ledger(args.source, output, restore=args.action == "restore")
    except (OSError, ValueError, sqlite3.Error) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(f"{args.action} 완료: {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
