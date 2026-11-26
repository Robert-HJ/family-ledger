# 가족 가계부 iPhone 앱

iOS 16 이상을 사용하는 iPhone에서 가족과 같은 장부를 엽니다. 앱에서 웹 가계부의 HTTPS 주소를 입력하고 로그인하거나 초대 코드로 가입할 수 있습니다. 월별 거래와 합계는 서버에서 불러오며, 직접 작성한 거래를 수정하거나 삭제할 수 있습니다. 앱은 새 거래를 요청하기 전에 대기 입력과 요청 ID를 기기에 저장합니다. 응답을 받지 못한 경우 같은 요청 ID로 다시 저장합니다.

장부에서 **일별**과 **달력**을 전환할 수 있습니다. 달력에서 날짜를 고른 뒤 **거래 입력**을 누르면 그날의 거래 유무와 상관없이 선택한 날짜가 입력됩니다. 날짜를 고르지 않으면 현재 달에서는 오늘, 다른 달에서는 그달 1일을 사용합니다. 달력에서 거래일을 변경해 저장하면 변경한 달과 날짜를 표시합니다.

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

Core 통합 테스트는 가상의 계정과 거래를 저장합니다. 먼저 새 터미널에서 임시 데이터베이스로 서버를 시작합니다.

```sh
test_db_dir="$(mktemp -d)"
LEDGER_DB="$test_db_dir/ledger.sqlite3" LEDGER_INSECURE_DEV=1 \
  python3 -m uvicorn ledger.server:app --host 127.0.0.1 --port 8000
```

다른 터미널의 저장소 루트에서 실행합니다.

```sh
LEDGER_IOS_TEST_ORIGIN=http://127.0.0.1:8000 swift test --package-path ios
```

테스트에서 로그인 쿠키, 가족 초대, 거래 재시도, 조회·수정·삭제와 작성자 권한, 가구 간 접근 격리를 확인합니다.
