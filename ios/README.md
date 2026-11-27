# 가족 가계부 iPhone 앱

iOS 16 이상을 사용하는 iPhone에서 가족과 같은 장부를 엽니다. 앱에서 웹 가계부의 HTTPS 주소를 입력하고 로그인하거나 초대 코드로 가입할 수 있습니다. 월별 거래와 합계는 서버에서 불러오며, 직접 작성한 거래를 수정하거나 삭제할 수 있습니다. 앱은 새 거래를 요청하기 전에 대기 입력과 요청 ID를 기기에 저장합니다. 응답을 받지 못한 경우 같은 요청 ID로 다시 저장합니다.

장부에서 **일별**과 **달력**을 전환할 수 있습니다. 달력에서 날짜를 고른 뒤 **거래 입력**을 누르면 그날의 거래 유무와 상관없이 선택한 날짜가 입력됩니다. 날짜를 고르지 않으면 현재 달에서는 오늘, 다른 달에서는 그달 1일을 사용합니다. 달력에서 거래일을 변경해 저장하면 변경한 달과 날짜를 표시합니다.

앱으로 돌아오면 조회 중인 월의 거래와 합계를 다시 불러옵니다. 선택한 월과 날짜, 열어 둔 거래 입력은 유지됩니다.

거래를 입력하거나 수정할 때 결제자, 거래처, 태그를 기록할 수 있습니다. 결제자를 고르지 않으면 일반 거래는 작성자, 원거래에 연결된 환불은 원거래 결제자가 기본입니다. 거래처, 태그, 결제자는 장부의 검색 필드에서 찾을 수 있습니다.

결제수단과 이체·카드대금의 출금 및 입금 자산은 가구에 등록된 목록에서 선택하거나 이름을 직접 입력할 수 있습니다.

지출 행의 **더 보기**에서 **부분 환불 입력**을 선택하면 원거래의 분류와 자산이 자동으로 적용됩니다. 지난달 지출도 오늘 날짜의 환불로 기록할 수 있습니다. 가족이 작성한 지출에도 같은 방법을 적용할 수 있습니다.

장부 메뉴의 **자산**에서 기준일별 잔액과 신용카드 미납액을 볼 수 있습니다. **월 예산**에는 장부에서 보고 있던 달의 분류별 한도, 사용액, 남은 금액이 표시됩니다. 거래 입력의 **자주 쓰는 거래**로 웹에서 저장한 항목을 불러온 뒤 금액과 거래 내용을 수정해 저장할 수 있습니다. 자산, 예산, 자주 쓰는 거래의 설정은 웹에서 관리합니다.

일반 구성원은 **가족 및 계정 → 가구 나가기**에서 현재 비밀번호를 입력하고 확인해 가구에서 나갈 수 있습니다. 기존 거래와 작성자 기록은 가구에 남습니다. 다시 참여하려면 새 초대 코드와 현재 비밀번호가 필요합니다. HTTPS 서버에 연결한 경우 **계정 복구**에서 웹 복구 화면을 열 수 있습니다.

## Xcode에서 실행

1. Mac에서 Xcode 15 이상으로 `ios/HouseholdLedger.xcodeproj`를 엽니다.
2. `HouseholdLedger` 스킴과 iPhone 시뮬레이터를 선택한 뒤 Run을 누릅니다.
3. 실제 iPhone에서 실행하려면 대상의 Signing & Capabilities에서 팀을 선택합니다. 필요한 경우 기본 Bundle Identifier인 `org.familyledger.ios`를 팀에서 사용할 수 있는 값으로 바꾸고 iPhone을 대상으로 실행합니다.
4. 첫 화면에서 가족이 쓰는 HTTPS 서버 주소를 입력합니다. 같은 주소와 계정을 쓰면 웹과 앱에서 같은 가구 거래를 볼 수 있습니다.

Debug 시뮬레이터에서 Mac의 테스트 서버에 연결할 때는 `http://localhost:8000`를 입력합니다. 아래의 임시 서버 명령으로 실행할 수 있습니다. 실제 iPhone에서는 루프백 주소가 iPhone 자체를 가리킵니다.

## 검사

저장소 루트에서 다음 명령을 실행합니다.

```sh
swift test --package-path ios
xcodebuild -project ios/HouseholdLedger.xcodeproj -scheme HouseholdLedger \
  -configuration Debug -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```

Core 통합 테스트는 가상의 계정과 거래를 저장합니다. Python 서버 의존성과 Swift가 설치되어 있으면 저장소 루트에서 아래 명령으로 전체 Swift 패키지와 실제 로컬 API를 함께 검사할 수 있습니다. 명령이 빈 포트를 고르고 임시 장부와 빌드 경로를 사용합니다.

```sh
python3 tools/verify_swift.py
```

같은 검사를 후보 JSON에 남기려면 `python3 tools/verify_candidate.py --swift --report .local/candidate-verification.json`을 실행합니다. 별도 도구 경로는 `SWIFT` 또는 `SWIFTC`로 지정할 수 있습니다.

시뮬레이터에서 임시 테스트 서버에 직접 연결하려면 새 터미널에서 실행합니다.

```sh
test_db_dir="$(mktemp -d)"
LEDGER_DB="$test_db_dir/ledger.sqlite3" LEDGER_INSECURE_DEV=1 \
  python3 -m uvicorn ledger.server:app --host 127.0.0.1 --port 8000
```

이 서버에 Core 통합 테스트를 연결할 때는 다른 터미널의 저장소 루트에서 실행합니다.

```sh
LEDGER_IOS_TEST_ORIGIN=http://127.0.0.1:8000 swift test --package-path ios
```

테스트에서 로그인 쿠키, 가족 초대, 거래 재시도, 조회·수정·삭제와 작성자 권한, 가구 간 접근 격리, 결제자·거래처·태그, 부분 환불과 월별 합계, 기준일별 자산, 월 예산, 자주 쓰는 거래를 불러와 저장하는 흐름을 확인합니다.

### iPhone 시뮬레이터 화면 검사

Mac에서 Xcode와 iPhone 시뮬레이터 런타임을 설치한 뒤 저장소 루트에서 실행합니다. 테스트 서버가 사용하는 로컬 포트 `8194`를 비워 둡니다.

```sh
python3 -m pip install -r requirements.txt
result_dir="$(mktemp -d)"
bash ios/run-ui-tests.sh "$result_dir/HouseholdLedger-ui.xcresult"
```

스크립트는 사용 가능한 iPhone 시뮬레이터를 고르고, 임시 데이터베이스에 두 가상 가족 계정을 만든 뒤 서명 없이 `xcodebuild test`를 실행합니다. UI 테스트는 로그인 화면에서 시작해 가족이 쓴 3,000원 지출을 확인하고, 달력에서 같은 날에 5,500원을 추가한 뒤 월 순지출 8,500원과 거래 두 건을 확인합니다. 앱을 종료하고 다시 열어 로그인 세션과 거래가 유지되는지도 확인합니다.

테스트 결과는 지정한 `.xcresult` 경로에서 Xcode로 열 수 있습니다. GitHub의 **iPhone simulator checks** 워크플로는 수동 실행할 때만 동작하고 UI 실패 시 가상 장부의 결과 번들을 보관합니다. Linux에서는 소스와 프로젝트 구조를 확인할 수 있으며, 화면 검사는 macOS의 Xcode와 시뮬레이터에서 실행해야 합니다.
