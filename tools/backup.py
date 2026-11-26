"""Create or restore a verified SQLite ledger snapshot at a new path."""

import argparse
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path


# Version 0 is the initial, unversioned schema. Extra application tables
# travel with the whole database, including imports and future settings.
SUPPORTED_SCHEMA_VERSIONS = {0, 1}
REQUIRED_COLUMNS = {
    "households": {"id", "name"},
    "users": {"id", "household_id", "role", "password_hash"},
    "entries": {"id", "household_id", "transaction_date", "kind", "amount_krw"},
    "sessions": {"digest", "user_id", "expires_at"},
    "invites": {"digest", "household_id", "expires_at", "accepted_by"},
    "auth_attempts": {"source", "action", "recorded_at"},
}


def check_snapshot(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValueError(f"지원하지 않는 데이터베이스 버전입니다 ({version}).")
    for table, required in REQUIRED_COLUMNS.items():
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if not required.issubset(columns):
            raise ValueError(f"가계부 필수 테이블 또는 열이 없습니다 ({table}).")
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("데이터베이스 무결성 검사 실패")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("데이터베이스 관계 무결성 검사 실패")


def copy_ledger(source, destination, *, restore=False):
    """Copy one committed snapshot atomically, preserving existing files."""
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    if destination.name.endswith(("-wal", "-shm", "-journal")):
        raise ValueError("SQLite 보조 파일 이름을 대상으로 사용할 수 없습니다.")
    for suffix in ("", "-wal", "-shm", "-journal"):
        if os.path.lexists(str(destination) + suffix):
            raise FileExistsError(f"기존 파일을 보존했습니다: {destination}{suffix}")

    # Work next to the destination so publishing via link is both atomic
    # and no-clobber when another backup or restore starts concurrently.
    with tempfile.TemporaryDirectory(prefix=".ledger-copy-", dir=destination.parent) as stage:
        candidate = Path(stage) / "snapshot.sqlite3"
        candidate.touch(mode=0o600, exist_ok=False)
        uri = source.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(candidate)) as dst:
            src.backup(dst, pages=256, sleep=0.05)
            dst.execute("PRAGMA journal_mode=DELETE")
            check_snapshot(dst)
            if restore:
                # A snapshot may predate a logout or the use of an invite.
                dst.execute("PRAGMA secure_delete=ON")
                with dst:
                    dst.execute("DELETE FROM sessions")
                    dst.execute("DELETE FROM invites WHERE accepted_by IS NULL")
        with candidate.open("rb") as file:
            os.fsync(file.fileno())
        os.link(candidate, destination)
        directory = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "restore"])
    parser.add_argument("source", type=Path, help="원본 DB 또는 검증할 백업 파일")
    parser.add_argument("destination", type=Path, help="이미 생성된 폴더 안의 새 파일 경로")
    args = parser.parse_args()
    try:
        copy_ledger(args.source, args.destination, restore=args.action == "restore")
    except (OSError, ValueError, sqlite3.Error) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(f"{args.action} 완료: {args.destination}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
