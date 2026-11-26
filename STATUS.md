# 가족 가계부 인계 기록

2026-11-26 한국시간. 총괄 작업 큐는 `tasks.json`이다. 재개할 때 `python3 tools/queue.py`로 선행 조건을 만족하는 첫 작업과 대기 사유를 확인한다. 상태 수정은 주담당이 맡고 검증 근거와 함께 커밋한다. 아직 원격 저장소, 사용자 알림, 운영 배포는 연결 전이다.

## 확인한 출발점

- 가계부 개발·리뷰·사용자 확인 지침과 제품 결정 기록을 같은 저장소에 묶었다.
- Realbyte 편한가계부를 기본 기능 기준으로 자체 개발한다. 추가 기능 조사에서 공개 Sure v0.7.6의 가구 초대 사례를 참고했다. [초대 기능 참고 소스](https://github.com/we-promise/sure/blob/605d0028d80becc95f7f9ce3084ec0f00122d772/app/models/invitation.rb)
- `fixtures/household-example.xlsx`에는 가상 거래와 별도로 계산한 월별 기대값이 있다. 두 건의 동일 금액 장보기, 내부 이체, 카드대금 납부, 다음 달 부분 환불을 포함한다. 사용자의 실제 엑셀 서식은 미확인이다.

## 다음 실행

새 월별 집계 모듈은 가상 엑셀과 가구 구분 예시로 검증한다. 저장 및 접근 제어를 붙일 때는 인증된 사용자의 가구 권한을 먼저 검사한다. 새 체크아웃에서 `python3 -m pip install -r requirements-test.txt`, `python3 -m unittest discover -s tests -v`, `python3 tools/queue.py` 순서로 재개한다.

큐의 선행 조건은 `needs`, 완료 근거는 `evidence`, 보류 사유와 재개 조건은 `reason`에 기록한다. CI 설정은 월별 집계와 재개 규칙을 확인한다. GitHub 연결 후 첫 원격 실행 결과와 선택한 알림 수신을 별도로 확인한다.
