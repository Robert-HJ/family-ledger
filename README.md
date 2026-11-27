# 가족 가계부

여러 가구원이 로그인해 각자의 거래를 입력하고 웹과 아이폰에서 같은 장부를 보는 한국어 가계부다. 기본 기능과 입력 흐름은 편한가계부를 참고해 자체 개발한다. Sure는 추가 기능을 검토할 때 참고한다.

[기능 목록과 직접 해보기](docs/features.md)

## 개인 장부와 공동 생활비

로그인하면 **공동 생활비**에서 가구원이 함께 입력한 거래와 공동 자산을 확인할 수 있다. **내 장부**를 선택하면 같은 계정으로 본인만 조회하는 거래·자산·예산·이관 기록을 연다. 개인 자료는 **내 장부 → 엑셀 가져오기**에서 파일을 선택하고 대상과 기간을 확인한다. 기존 가구 거래는 공동 장부에 남는다.

[혁준·소진 체험 사례](fixtures/two-member-household.json)는 기초잔액 600,000원에서 두 사람이 각각 기록한 생활비 지출 네 건을 대사하는 가상 사례다. 계좌의 잔액은 441,700원이다. 개인 엑셀 원본과 거래 내용은 이 저장소에 포함하지 않는다.

장부에서 **월말 점검**을 열면 그달 미분류 지출·환불, 기준일의 카드 미납액, 예산 사용액을 확인하고 해당 거래로 들어갈 수 있다. 카드 미납액에는 이전 달 잔액이 포함된다. **장부 관리 → 반복·할부**에서는 다음 예정일과 이미 장부에 기록된 회차를 확인한다. 기록된 거래를 수정하거나 삭제해도 일정이 그 회차를 다시 만들어내지 않는다.

정식 웹은 FastAPI가 제공하는 웹 화면과 HTTP API를 사용한다. iPhone 앱도 같은 HTTPS 서버에 접속해 계정·장부의 권한과 거래를 확인한다. 별도 비공개 웹 미리보기에서만 Python과 장부를 브라우저 안에서 실행한다. 운영 서버 준비 및 기기 설치 조건은 [운영 안내](docs/operations.md), 출시 전 우선순위와 인수 사례는 [독립 제품기획 리뷰](docs/household-product-review.md)에 있다.

## 웹 실행

Python 3.12에서 다음 명령을 실행한 뒤 브라우저에서 http://127.0.0.1:3000 을 연다. 가입할 때 가상 가족을 만들고, 가족 메뉴에서 다른 구성원을 초대할 수 있다. 아래 개발용 서버는 이 컴퓨터에서만 접속할 수 있다.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
mkdir -p .local
LEDGER_DB="$PWD/.local/development.sqlite3" LEDGER_INSECURE_DEV=1 python -m uvicorn ledger.server:app --host 127.0.0.1 --port 3000
```

[가상 엑셀 장부](fixtures/household-example.xlsx)로 이관과 월별 합계를 확인할 수 있다. 개발·자동 검사에는 가상 거래를 쓴다. 개인 원본 장부를 저장소에 포함하지 않는다.

편한가계부 파일을 **장부 관리 → 엑셀 이관**에서 열고 **미리보기**를 누른다. 화면에 **편한가계부 형식입니다**가 표시되면 열 연결은 고정된다. 선택한 거래의 **내용**은 가족이 볼 수 있는 메모가 되고, **KRW**는 원화 금액이 된다. 확인 창에서 가구 이름·날짜·건수·합계를 대조하고 공유할 행만 가져온다. [가상 장부로 본 선택 화면](docs/previews/realbyte-import.png)

직접 열을 연결하는 엑셀에 **대분류**와 **소분류**가 있으면 미리보기에서 ‘식비 > 장보기’처럼 연결된 값을 확인한다. 대분류만 공유하려면 소분류를 **연결 안 함**으로 바꾸고 **이 연결로 다시 보기**를 누른다. 이전에 가져와서 금액이나 날짜를 고친 거래가 중복 후보로 표시되면, 실제로 별개인 구매만 다시 선택한다.

엑셀을 가져온 뒤 탭이 닫히거나 응답이 끊기면 같은 계정으로 로그인해 **장부 관리 → 엑셀 이관 → 엑셀 가져오기 기록**을 연다. 거래 기간과 건수로 반영 여부를 확인하고 해당 묶음을 되돌릴 수 있다. 가져온 거래를 수정했거나 환불이 연결돼 있으면 장부에서 먼저 그 거래를 확인한다. [가져오기 기록 화면](docs/previews/import-history.png)

## 개발과 검증

```sh
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
python tools/queue.py
```

실제 웹 화면 검사는 Playwright와 Chromium을 사용한다. `python -m pip install playwright`, `python -m playwright install chromium` 후 `python tests/browser/web_smoke.py`를 실행한다. 결제자·원거래 환불의 웹 검사는 `python tests/browser/entry_details_smoke.py`로 실행한다. 이전 버전 커밋을 포함한 전체 Git 체크아웃에서는 `python tests/upgrade_smoke.py`로 업그레이드와 복원을 확인한다. iOS 공통 코드는 `swift test --package-path ios`로 검사한다. 설치형 앱은 macOS의 Xcode에서 `ios/HouseholdLedger.xcodeproj`의 HouseholdLedger 스킴을 선택해 빌드한다.

전체 Git 기록과 위 테스트 의존성, Chromium, `swiftc`가 있는 Linux에서는 CI와 같은 명령으로 후보를 검증한다. `swiftc`의 경로는 `SWIFTC`로 지정할 수 있다.

```sh
python tools/verify_candidate.py --report .local/candidate-verification.json
```

이 명령은 Python 단위 검사, 이전 버전 업그레이드와 복원, 작업 큐, 모든 브라우저 검사를 실행한다. 브라우저 검사에는 웹과 Swift 공통 클라이언트가 각각 입력하는 세 구성원 시나리오가 포함된다. JSON은 Git 커밋, 작업 트리 변경 여부, 검사별 명령과 종료 상태를 실행 중에도 기록한다. 중단된 뒤에는 같은 명령으로 처음부터 검사할 수 있다.

각 검사의 기본 제한은 15분이다. `--timeout-seconds 600`처럼 변경할 수 있다. 시간을 넘긴 검사는 JSON에 `timed_out`으로 기록되고, 나머지 검사를 마친 뒤 명령은 실패 상태로 종료한다.

후보 검증에 전체 Swift 패키지 검사와 임시 로컬 API 통합 검사를 추가하려면 `--swift`를 지정한다.

```sh
python tools/verify_candidate.py --swift --report .local/candidate-verification.json
```

`swift`는 `SWIFT`로 지정할 수 있다. `SWIFTC`로 지정한 컴파일러 옆이나 `PATH`에서도 찾는다. Swift 패키지 검사는 JSON의 `swift_package` 항목에 기록된다. Apple SDK·시뮬레이터, 실제 iPhone 설치·업데이트, 운영 배포는 별도로 확인한다.

제품 범위와 판단 근거는 [결정 기록](DECISIONS.md), 검증된 기능과 남은 일은 [진행 기록](STATUS.md), 컨테이너 운영과 가구 데이터 복원 방법은 [운영 문서](docs/operations.md)에 있다.
