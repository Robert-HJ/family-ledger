# 가족 가계부 운영

## 로컬 실행

```sh
python3 -m pip install -r requirements.txt
dev_dir=$(mktemp -d)
LEDGER_DB="$dev_dir/ledger.sqlite3" LEDGER_INSECURE_DEV=1 \
  python3 -m uvicorn ledger.server:app --host 127.0.0.1 --port 8000
```

[로컬 가계부](http://127.0.0.1:8000)에서 가상 장부로 확인한다. `LEDGER_INSECURE_DEV=1`은 HTTP에서 개발용 로그인 쿠키를 발급할 때만 사용한다.

### 월말 점검 성능 재현

```sh
python3 -m pip install -r requirements-test.txt playwright
python3 -m playwright install chromium
python3 tools/measure_month_close.py
```

이 명령은 임시 SQLite DB에 가상 공동 장부 하나와 거래 2,100건을 만든다. 31개월에 분산한 장부의 조회 대상 달에는 68건이 있고, 집중 사례에는 같은 달에 2,100건이 있다. 로컬 Chromium이 있으면 `CHROMIUM=/경로/chromium`으로 지정할 수 있다. HTTP만 재측정하려면 `--browser-samples 0`을 붙인다.

Debian 13, Python 3.12.14, SQLite 3.53.1, Uvicorn 단일 프로세스에서 같은 DB와 인증 세션으로 `/api/month-close`의 변경 전후 응답 바이트가 일치했다. 다음 값은 로컬 응답 전체를 받는 시간의 중앙값/p95다. 첫 요청은 프로세스를 새로 시작하고 준비 상태를 확인한 뒤 보냈다. OS 캐시는 제어하지 않았다.

| 조회 대상 달 | 응답 크기 | 첫 보고서, 5회씩 | 연결 재사용, 30회씩 |
| --- | ---: | ---: | ---: |
| 68건 | 41,923 B | 18/23 → 19/23 ms | 51/69 → 33/57 ms |
| 2,100건 | 1,262,062 B | 135/190 → 71/86 ms | 86/247 → 42/74 ms |

Chromium 156 데스크톱(1280×720)에서는 일별 거래와 잔액이 표시된 뒤 월말 점검을 눌렀다. 68건 사례에서 클릭부터 그릴 기회까지의 중앙값/p95는 월말 점검 59/66 ms, 전체 예산 상세 29/35 ms(59건), 카드 상세 29/39 ms(47건), 미분류 상세 29/30 ms(14건)였다. 동작마다 12회 측정했다. 집중 사례에서는 전체 예산 상세 1,785건에 대해 271/836 ms가 걸렸다(별도 10회). 상세는 이미 받은 스냅숏에서 그려지므로 이 차이에는 브라우저에서 많은 거래 행을 배치하는 비용이 포함된다.

## GPT 체험판과 독립 서버를 대조하는 방법

개발 중에는 현재 비공개 체험판을 사용한다. GitHub의 검증된 커밋에서 웹 파일과 Python 원장을 반영한 뒤, 해당 저장소 루트에서 다음 명령을 실행한다.

```sh
python3 tools/verify_site_preview.py /workspace/sites/family-ledger-web/dist --ref HEAD
```

이 검사는 세 진입 화면의 체험판용 연결 코드·초기 안내를 고려해 웹 파일을 대조하고, 체험판 ZIP의 Python 코드와 가상 예제 파일을 바이트 단위로 확인한다. 체험판에는 브라우저 저장과 요청 전달을 위한 별도 코드가 있다. 독립 Uvicorn 서버, Swift HTTP 클라이언트, 배포된 HTTPS, 서명한 iPhone에서 같은 숫자와 권한을 확인할 검사는 [가족 사용 시나리오](household-acceptance.md)에 있다.

## 개인 계정의 외부 웹 체험

외부 서버가 없는 가족은 alwaysdata의 개인용 Free 플랜을 합성 장부로 시험할 수 있다. 계정 소유자가 Free를 선택하면 기본 웹 주소와 디스크 1GB, 메모리 256MB가 제공된다. 무료 계정은 가입 첫해에 120일마다 관리자 화면에 로그인해야 한다. 가입 과정에서 별도 카드 확인을 요구할 수 있으므로 계정 소유자가 직접 처리한다. [요금과 제한](https://help.alwaysdata.com/en/docs/admin-billing/billing/public-cloud-prices/) · [휴면 계정 조건](https://help.alwaysdata.com/en/docs/admin-billing/profile/alerts-notifications/) · [공식 가입](https://www.alwaysdata.com/en/register/)

배포 권한을 받은 뒤 사이트 유형은 **User program**, 애플리케이션은 Python 3.12에서 저장소의 `ledger.server:app`과 `requirements.txt`를 사용한다. 웹 프로세스 한 개를 할당된 IP와 포트에 연결한다. `LEDGER_PUBLIC_ORIGIN`은 계정의 실제 HTTPS 주소, `LEDGER_DB`는 공개 파일 경로 밖의 영속 파일로 지정한다. 플랫폼 문서상 HTTP 서버는 로컬 디스크를 사용하고 SSH·예약 작업은 NFS에서 같은 파일에 접근한다. 실행 중인 WAL 원장의 온라인 백업은 HTTP 서버와 같은 호스트에서 수행할 경로를 검증해야 한다. [Python ASGI 실행](https://help.alwaysdata.com/en/docs/web-hosting/languages/python/configuration/) · [저장소 구조](https://help.alwaysdata.com/en/docs/technical-specifications/architecture/)

계정에 실제 연결한 뒤에는 HTTPS 쓰기·보안 쿠키, 두 가족 계정 사이의 거래 반영과 개인 내역 격리, 웹 프로세스 재시작, 백업에서 새 경로로 복원, 한국에서 탭 전환과 이관 시 메모리를 점검한다. 이 호스팅에서 통과한 기록과 운영용 복원 수단을 확보한 뒤 실데이터 이관을 별도로 결정한다.

## 운영 컨테이너

보유한 Linux 서버가 있으면 아래 구성을 그대로 사용할 수 있다. 새 서버가 필요할 때의 기본 제안은 Docker와 Caddy를 올릴 수 있는 Amazon Lightsail Linux 가상 서버다. 공식 요금표의 공인 IPv4·메모리 1GB·디스크 40GB 구성은 기본 월 7달러다. 도메인·별도 스냅샷·초과 전송·세금은 별도일 수 있다. 계정 소유자가 선택한 뒤 실제 리전의 결제 화면과 도메인을 확인하고 배포한다. [공식 요금표](https://aws.amazon.com/lightsail/pricing/)

운영과 검증 환경에는 각기 다른 주소, 데이터 디렉터리, 백업 디렉터리를 사용한다. SQLite DB와 WAL은 같은 호스트의 영속 볼륨에 두고 한 컨테이너에서 한 서버 프로세스로 실행한다. 호스트의 역방향 프록시가 HTTPS를 종료하고 `127.0.0.1:8000`으로 전달한다. 정상 접속에 쓸 실제 HTTPS 주소를 `LEDGER_PUBLIC_ORIGIN`으로 지정한다. 운영 쿠키에 Secure 속성이 적용되도록 `LEDGER_INSECURE_DEV`는 기본값을 사용한다.

```sh
docker build -t family-ledger:release .
ledger_root=/srv/family-ledger
ledger_origin=https://ledger.example.com
ledger_container=family-ledger
ledger_proxy_ip=$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')
sudo install -d -m 0700 -o 65532 -g 65532 "$ledger_root/data" "$ledger_root/backups"
docker run -d --name "$ledger_container" --restart unless-stopped \
  -p 127.0.0.1:8000:8000 \
  --mount "type=bind,src=$ledger_root/data,dst=/var/lib/family-ledger" \
  --mount "type=bind,src=$ledger_root/backups,dst=/backups" \
  -e "LEDGER_PUBLIC_ORIGIN=$ledger_origin" -e "FORWARDED_ALLOW_IPS=$ledger_proxy_ip" \
  -e LEDGER_DB=/var/lib/family-ledger/ledger.sqlite3 family-ledger:release
curl --fail --silent --show-error "$ledger_origin/" --output /dev/null
```

`/srv/family-ledger`와 HTTPS 주소는 배포 환경에 맞춘다. 예시는 일반 Linux Docker의 컨테이너 UID/GID `65532:65532`를 사용한다. 루트리스 Docker에서 호스트 바인드 마운트를 쓸 때는 매핑된 UID/GID로 소유권을 맞춘다.

Docker 관리 볼륨을 쓰는 경우에는 위 `docker run` 명령의 두 마운트를 아래 옵션으로 교체한다. 새 빈 볼륨은 이미지에서 전용 계정의 0700 디렉터리 권한을 이어받는다. 이후 백업·복원 명령에도 같은 볼륨 이름을 지정하고, 복원 시에는 백업 볼륨을 읽기 전용으로 연결한다.

```sh
--mount type=volume,src=family-ledger-data,dst=/var/lib/family-ledger
--mount type=volume,src=family-ledger-backups,dst=/backups
```

기존 볼륨을 다시 연결할 때는 운영 계정으로 `docker exec "$ledger_container" sh -c 'test -w /backups'`를 실행해 쓰기 권한을 확인한다.

[Caddy 설정 예시](../ops/proxy/Caddyfile)에서 `LEDGER_PROXY_HOST`에 가구의 실제 도메인을 지정해 호스트 Caddy 서비스 환경에 둔다. HTTPS 원본은 같은 호스트의 `LEDGER_PUBLIC_ORIGIN`과 일치해야 한다. 예시에서 공개 HTTPS는 Caddy가 제공하고, 원장은 루프백 포트 8000으로만 조작할 수 있다. 프록시가 다른 네트워크에 있으면 Uvicorn이 실제로 연결을 받는 신뢰된 프록시의 IP를 지정한다. 운영 연결 전 `docker build -t family-ledger:https-rehearsal .`과 `python3 tests/https_smoke.py --caddy caddy`로 로컬 HTTPS 로그인과 재시작 후 월 합계를 확인한다. 같은 검사에서 서비스 계정으로 일일 백업을 만든 뒤 별도 컨테이너에 복원한다. 가족이 다시 로그인해 백업 당시 금액을 확인하고, 원본에는 백업 이후의 거래가 남는지 대조한다. 이 검사는 Caddy 2, Docker와 개발용 테스트 의존성이 있는 컴퓨터에서 합성 장부만 쓴다.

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

## 가구 한 곳의 독립 백업과 복원

가구 한 곳만 격리 환경에서 복원하려면 운영 담당자가 가구 ID를 확인하고 두 명령에 같은 ID를 지정한다. 운영 컨테이너에서는 위 백업 명령과 같은 방식으로 실행할 수 있다. 백업 경로는 웹에서 제공하는 디렉터리 밖에 두고 원장과 동일하게 접근을 제한한다.

```sh
python3 tools/backup.py create-household "$source_db" "$household_backup" --household-id "$household_id"
python3 tools/backup.py restore-household "$household_backup" "$isolated_db" --household-id "$household_id"
```

백업에는 한 시점에 커밋된 선택 가구의 거래, 작성자·결제자, 연결 환불, 이체의 두 자산, 현재 체크카드 연결과 거래별 출금 통장, 자산 설정, 분류·예산·반복 설정 및 확정된 가져오기 이력이 들어 있다. 가구원의 ID, 역할, 비밀번호 해시와 접근 해제 이력은 재로그인과 과거 거래 권한을 위해 보존한다. 복원 후에는 다시 로그인하고 필요한 초대와 복구 코드를 새로 발급한다. 백업에는 임시 가져오기 미리보기, 세션, 초대, 복구 코드, 로그인 시도 기록이 들어가지 않는다.

가구 백업과 복원은 검증된 행을 새 SQLite 파일에 작성한다. 기존 DB나 SQLite 보조 파일이 있는 경로는 거절한다. 가구 백업은 `restore-household`로 검증한 새 DB에서 실행한다. 전체 DB 복원 명령이나 기존 DB에 병합하는 데 사용할 수 없다. 파일 권한은 `0600`이다. 선택 가구의 계정과 거래가 들어 있으므로 암호화된 운영 백업 저장소에 둔다.

개인 장부까지 복구하려면 전체 백업 및 전체 복원을 사용한다. 선택 가구 백업은 공동 자산·공동 거래만 포함하고 가구원의 개인 장부는 제외한다. 전체 복원 뒤 이전 세션은 만료된다. 공동 가구 탈퇴·권한 회수 뒤 이미 생성한 개인 장부는 본인이 다시 로그인해 접근할 수 있다. 공동 가구로 돌아가려면 해당 가구의 새 초대가 필요하다.

검증 서버의 `LEDGER_DB`를 새 복원 경로로 지정한 뒤 가구원 재로그인과 접근 해제 상태, 월별 거래 수와 수입·순지출·이체 합계, 이체의 출발·도착 자산과 환불 연결을 확인한다. 두 가구를 사용한 가상 원장 복원 검사는 `python3 -m unittest discover -s tests -p test_household_backup.py -v`로 반복할 수 있다. 서버 전체의 장애 복구와 버전 롤백에는 전체 DB 백업 절차를 사용한다.

## 예약 백업

Linux 운영 호스트에서 배포 승인을 받은 뒤 저장소의 systemd 단위를 설치한다. 타이머 인스턴스 이름은 서버 컨테이너 이름과 같아야 한다. 예약 시각은 매일 한국시간 오전 3시 10분이다. 호스트가 그 시각에 꺼져 있었다면 다음 기동 때 놓친 실행을 한 번 보충한다.

```sh
sudo install -m 0644 ops/systemd/family-ledger-backup@.service ops/systemd/family-ledger-backup@.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now "family-ledger-backup@$ledger_container.timer"
sudo systemctl start "family-ledger-backup@$ledger_container.service"
systemctl list-timers "family-ledger-backup@$ledger_container.timer"
journalctl -u "family-ledger-backup@$ledger_container.service" -n 15
```

`daily`는 검증된 새 스냅숏을 먼저 저장한 뒤 해당 전용 디렉터리에서 생성 시각이 30일을 넘긴 `daily-…Z.sqlite3` 예약본을 정리한다. 예약 백업 전용 볼륨은 한 배포에만 연결한다. 수동 백업이나 업데이트 직전 백업에는 다른 이름을 쓴다. 컨테이너 이름을 바꾸는 경우 새 인스턴스로 테스트 백업·복원을 확인한 후 기존 타이머를 정지한다. 운영 호스트에서 시작하기 전까지 예약 적용 상태는 대기다.

## 데이터베이스 업데이트와 되돌리기

현재 앱은 DB 버전 0~5를 버전 6으로 올린다. 버전 6은 사용자별 개인 장부 및 세션이 선택한 장부 범위를 저장한다. 이전 거래는 기존 가구의 공동 장부에 남는다. 버전 4에서 추가한 체크카드와 원래 출금 통장을 보존하고, 엑셀 가져오기 기록에 당시 거래 기간과 기록 시각을 저장한다. 이전 버전에서 이미 되돌렸거나 거래가 수정되어 당시 기간을 확인할 수 없는 경우 그 기간은 비워 둔다. 이전 가구 백업은 현재 명령으로 새 경로에 복원한다. 이전 앱으로 되돌아갈 때는 업데이트 전 백업을 사용한다.

서버 업데이트 전에 열어 둔 웹이나 이전 iPhone 앱에서 거래 수정·삭제 시 428이 나오면, 웹을 새로고침하거나 앱을 업데이트하고 거래를 다시 연다. API를 사용하는 도구는 사용자가 열어 본 거래의 `revision`을 큰따옴표로 감싸 `If-Match` 헤더에 보낸다. 412는 그 거래의 현재 내용이 달라졌다는 뜻이다. `GET /api/entries/{id}`로 최신 값을 보여 주고 작성자가 변경 내용을 다시 확인한 후 저장한다. 월을 옮긴 거래도 같은 ID로 조회할 수 있다.

가구원이 입력을 멈춘 시점에 기존 앱을 중지하고 최종 백업을 확보한다. 해당 백업에서 새 경로로 복원한 사본에 새 이미지를 연결한 뒤 로그인, 구성원, 월말 합계, 환불 연결, 실제 접근 권한을 비교한다. 문제가 생기면 업데이트 전 이미지와 업데이트 전 백업에서 별도 경로로 복원한 DB를 짝지어 실행한다. 새 버전에서 이미 거래를 기록했다면 그 기간의 신규·변경 거래를 보존하고 대사한 뒤 전환 시점을 정한다.

과거 버전 커밋을 포함하는 전체 Git 체크아웃에서 `python3 tests/upgrade_smoke.py`를 실행하면, 이전 앱의 가구 두 곳과 카드 지출을 작성한 뒤 최신 앱으로 업그레이드해 결제자와 요청 재시도, 익월 환불, 새 버전의 백업·복원, 과거 이미지의 버전 거부와 업데이트 전 상태 복원을 검증할 수 있다. 모든 입력과 파일은 임시 가상 장부를 쓴다.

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
    tables = [("households", "id"), ("users", "id"), ("entries", "id")]
    if snapshot.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='revoked_members'").fetchone():
        tables.append(("revoked_members", "user_id"))
    if snapshot.execute("PRAGMA user_version").fetchone()[0] >= 2:
        tables.append(("entry_details", "entry_id"))
    for table, key in tables:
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

## iPhone 장보기 푸시

공동 장부의 장보기 목록과 앱 안의 알림은 기본 서버에서 동작한다. 잠금 화면 알림을 켤 때는 앱과 일치하는 Apple Push Notification service(APNs) 인증서 및 개인 키를 서버 프로세스만 읽을 수 있도록 마운트한다.

| 환경 변수 | 값 |
| --- | --- |
| `LEDGER_APNS_CERT` | PEM 인증서 체인 파일 경로. 같은 파일에 개인 키가 있으면 키 경로는 생략한다. |
| `LEDGER_APNS_KEY` | 별도로 마운트한 PEM 개인 키 경로 |
| `LEDGER_APNS_TOPIC` | 서명한 앱의 번들 ID. 기본값은 `org.familyledger.ios` |
| `LEDGER_APNS_ENV` | 개발 프로파일은 `sandbox`, 배포 프로파일은 `production` |

서버를 재시작하고 가족 두 명이 공동 장부에 로그인한다. 한 사람이 iPhone에서 푸시를 허용한 뒤 앱을 닫고, 다른 사람이 웹에서 품목을 추가한다. 잠금 화면을 눌러 장보기 목록이 열리는지 확인한다. 잠금 화면에는 품목과 가족 이름을 표시하지 않는다. SQLite 백업에서 복원한 기기는 앱에 다시 로그인하면 푸시를 재등록한다.
