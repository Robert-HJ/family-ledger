# 가족 가계부 운영

## 로컬 실행

```sh
python3 -m pip install -r requirements.txt
dev_dir=$(mktemp -d)
LEDGER_DB="$dev_dir/ledger.sqlite3" LEDGER_INSECURE_DEV=1 \
  python3 -m uvicorn ledger.server:app --host 127.0.0.1 --port 8000
```

[로컬 가계부](http://127.0.0.1:8000)에서 가상 장부로 확인한다. `LEDGER_INSECURE_DEV=1`은 HTTP에서 개발용 로그인 쿠키를 발급할 때만 사용한다.

## 운영 컨테이너

운영과 검증 환경에는 각기 다른 주소, 데이터 디렉터리, 백업 디렉터리를 사용한다. SQLite DB와 WAL은 같은 호스트의 영속 볼륨에 두고 한 컨테이너에서 한 서버 프로세스로 실행한다. 호스트의 역방향 프록시가 HTTPS를 종료하고 `127.0.0.1:8000`으로 전달한다. 정상 접속에 쓸 실제 HTTPS 주소를 `LEDGER_PUBLIC_ORIGIN`으로 지정한다. 운영 쿠키에 Secure 속성이 적용되도록 `LEDGER_INSECURE_DEV`는 기본값을 사용한다.

```sh
docker build -t family-ledger:release .
ledger_root=/srv/family-ledger
ledger_origin=https://ledger.example.com
ledger_container=family-ledger
sudo install -d -m 0700 -o 65532 -g 65532 "$ledger_root/data" "$ledger_root/backups"
docker run -d --name "$ledger_container" --restart unless-stopped \
  -p 127.0.0.1:8000:8000 \
  --mount "type=bind,src=$ledger_root/data,dst=/var/lib/family-ledger" \
  --mount "type=bind,src=$ledger_root/backups,dst=/backups" \
  -e "LEDGER_PUBLIC_ORIGIN=$ledger_origin" \
  -e LEDGER_DB=/var/lib/family-ledger/ledger.sqlite3 family-ledger:release
curl --fail --silent --show-error "$ledger_origin/" --output /dev/null
```

`/srv/family-ledger`와 HTTPS 주소는 배포 환경에 맞춘다. 예시는 일반 Linux Docker의 컨테이너 UID/GID `65532:65532`를 사용한다. 루트리스 Docker에서 호스트 바인드 마운트를 쓸 때는 매핑된 UID/GID로 소유권을 맞춘다. 쓰기 가능한 Docker 관리 볼륨도 사용할 수 있다.

서비스 업데이트 전에는 백업을 만든 뒤 격리 환경에서 후보 이미지로 복원과 로그인을 확인한다. 운영 프로세스를 중지한 상태에서 다음 버전으로 교체하고, 같은 DB 경로에서 기존 가구의 거래와 합계를 대조한다.

## 온라인 백업

매일 1회와 업데이트 직전에 실행한다. 보관 기본값은 30일이며 별도 저장소에 암호화 사본을 둔다. 백업 파일에는 원장, 계정 정보, 인증 기록이 들어 있으므로 보관 디렉터리와 저장소 접근을 운영 담당자로 제한한다.

```sh
stamp=$(date -u +%Y%m%dT%H%M%SZ)
backup="/backups/ledger-$stamp.sqlite3"
docker exec "$ledger_container" sh -c \
  'exec python tools/backup.py create "$LEDGER_DB" "$1"' sh "$backup"
```

SQLite 온라인 백업 API가 백업 실행 중 한 시점의 일관된 스냅숏을 만든다. 그 시점까지 WAL에 커밋된 변경을 포함한다. 도구는 데이터베이스와 외래 키 무결성을 검사한 뒤 권한이 `0600`인 파일을 공개한다. 실패하면 저장 공간, 경로 권한, 오류 로그를 확인한 뒤 새 파일명으로 재시도한다.

호스트에서 직접 실행할 때도 같은 도구를 쓸 수 있다. `python3 tools/backup.py create 원본_DB 새_백업_경로` 또는 `python3 tools/backup.py restore 백업_DB 새_복원_경로`를 실행한다.

## 새 경로로 복원

백업을 만든 버전의 이미지로 먼저 복원한다. 복원 경로는 기존 DB와 같은 볼륨의 새 파일로 정한다. 가구 데이터와 기존 로그인 자격은 백업 시점으로 돌아가며, 이전 세션과 미사용 초대는 복원본에서 무효화된다. 가구원 접근 해제, 비밀번호 변경, 복구 코드 갱신처럼 백업 이후에 적용한 인증 변경은 운영 전 별도로 확인해 다시 적용한다.

```sh
# backup에는 검증할 백업의 컨테이너 내 경로를 지정한다.
restore_db="/var/lib/family-ledger/recovery-$(date -u +%Y%m%dT%H%M%SZ).sqlite3"
docker run --rm \
  --mount "type=bind,src=$ledger_root/data,dst=/var/lib/family-ledger" \
  --mount "type=bind,src=$ledger_root/backups,dst=/backups,readonly" \
  family-ledger:release python tools/backup.py restore "$backup" "$restore_db"
```

복원 도구는 원본과 기존 대상 파일을 보존한다. 복원본에 서버를 붙이기 전에 가구 목록, 가구별 거래 수와 월별 합계, 구성원을 같은 백업 시점의 기록과 대조한다. 다음 명령은 백업과 복원본에서 가구, 사용자 접근 해제 기록, 거래 원본이 일치하는지 읽기 전용으로 확인한다.

```sh
docker run --rm -i \
  --mount "type=bind,src=$ledger_root/data,dst=/var/lib/family-ledger,readonly" \
  --mount "type=bind,src=$ledger_root/backups,dst=/backups,readonly" \
  family-ledger:release python - "$backup" "$restore_db" <<'PY'
import sqlite3
import sys
from contextlib import closing
from itertools import zip_longest
from pathlib import Path

source, restored = [Path(path).as_uri() + "?mode=ro" for path in sys.argv[1:]]
with closing(sqlite3.connect(source, uri=True)) as snapshot, closing(
    sqlite3.connect(restored, uri=True)
) as recovery:
    for table, key in (
        ("households", "id"), ("users", "id"), ("revoked_members", "user_id"), ("entries", "id")
    ):
        query = f"SELECT * FROM {table} ORDER BY {key}"
        if any(a != b for a, b in zip_longest(snapshot.execute(query), recovery.execute(query))):
            raise SystemExit(f"원본 불일치 ({table})")
    if recovery.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise SystemExit("무결성 검사 실패")
    if recovery.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise SystemExit("외래 키 검사 실패")
print("가구·구성원·거래 기록 일치, 무결성 검사 통과")
PY
```

격리된 환경에서 `LEDGER_DB`를 검증용 복원 경로로 설정한다. 가구원 재로그인, 가구 간 거래 접근 제한, 미사용 초대 거절을 확인하고 웹의 거래 건수와 월별 합계를 대조한다. 운영 전환 때는 기존 컨테이너를 중지하고 위 실행 명령에 새 `ledger_container` 이름과 `LEDGER_DB=$restore_db`를 적용한다. 다음 백업부터 새 컨테이너 이름을 사용한다. 전환이 완료될 때까지 기존 DB와 백업을 보관한다. 전환 이후 새 파일에 기록된 거래가 있다면 이전 DB로 돌아가기 전에 그 거래를 식별하고 보존한다.

처음 운영을 열기 전과 이후 매월 가상 장부로 백업·복원 절차를 반복한다. 기록에는 이미지 버전, 백업 시각, 복원 시각, 대조한 건수와 합계, 확인한 접근 권한을 남긴다.
