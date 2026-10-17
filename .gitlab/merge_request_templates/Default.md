## 무엇을·왜

- 요약:
- 관련 이슈 #N / 의존 MR !N:
- 병합: 작성자가 함 / 통과하면 병합해도 됨

## 검사

- 실행한 명령과 결과 (OS / Python):
- 합성 / 실데이터 구분:
- 남은 미구현·NOT_IMPLEMENTED·stub과 이유:

## AI 검토

- 검토할 AI·세션 (이 MR을 쓴 세션이 아닌 것):
- 결과: 문제가 없으면 MR 댓글 하나 `AI 검토: <누가> · <SHA8> · 문제 없음`(막지 않는 제안은 그 아래에 적는다). 고칠 것이 있으면 해결 가능한 thread 하나(Overview의 Start thread)에 `AI 검토: <누가> · <SHA8> · 고칠 것`과 목록.

## 알릴 역할

- @ (계약·공용 환경·lock·CI·검사 도구를 바꿨으면 영향받는 역할. 보호 집계·암호 코드(G4: FL_MODE=protected 보호 집계 코드, cryptography를 쓰는 코드, FL 보호 설정 기본값, g4 selfcheck)면 작성자와 다른 역할의 사람 한 명(C가 쓴 MR이면 A 또는 B)의 Approve도 받는다. D를 바꾸면 사람 각자의 Approve):

## 체크리스트

- [ ] 원자료·개인정보·판매자 DB·비밀값(.env, 토큰, 키)을 넣지 않았다.
- [ ] 모델은 `commerce/models/releases/<model_version>/` 아래에만 두고 출처 기록(provenance.json)을 함께 넣었다. Instacart 2017로 FL 학습한 공통 base만이다(Dunnhumby 모델·개인화 사본·개별 업데이트 없음).
- [ ] 새 합성 ID는 원자료 ID 범위 밖이다(예: `ic-p-990001`, `dh-p-990000001`). 원자료 값을 옮겨 적지 않았다.
- [ ] 원자료에서 나온 결과는 집계값만 있다(개별 행·실제 ID 없음).
- [ ] 실험실 FL 결과는 "비보호 FL 시뮬레이션"으로 적고 seed·판매자 수·라운드 수를 함께 적었다.
- [ ] 계약을 바꿨다면 schema·fixture·소비자 영향을 함께 적었다.
