# 구현 전에 확정할 항목

현행 검토에서 남은 항목만 모았다. 아래는 구현이 끝났다는 뜻도, 제안한 해결책이 이미 합의됐다는 뜻도 아니다. 담당자는 해당 구현 전에 코드/계약/검사를 함께 보완한다. 독립적인 작업은 계속할 수 있다.

'누가 정하나'에서 **담당**은 그 역할이 정하고 MR에 근거를 남긴다. **담당 합의**는 적힌 역할의 에이전트가 MR 댓글로 근거와 동의를 남긴다. 계약·D를 바꾸면 사람 결정이다(담당 항목도 같다). **사람**은 계약·보안 원칙·검사 정책을 바꾸는 항목이라 사람이 선택지와 영향을 보고 결정한다([Git 협업](../team/git-workflow.md) '누가 검토하나'). 결정은 [결정 요약](decisions.md)에 D 번호로 적고, 사람 각자가 그 MR의 Approve를 누른다. 이 분류는 git-workflow의 원칙을 항목별로 적용한 것이므로 팀이 바꿀 수 있다.

| ID | 담당·시점 | 누가 정하나 | 결정/검증할 내용 | 완료 증거 |
| --- | --- | --- | --- | --- |
| OQ11 | B 비용 측정, A/C 서비스 연결 · 소형 실행 후 | 담당 합의 | 판매자별 계산 예산·한 PC 순차 실행의 deadline·학습 중 서비스 자원 경합 | 장치·데이터 규모·설정을 기록한 추천/학습 시간·최대 메모리, 학습 유무의 주문/추천 응답 비교. 절차는 model-lab.md §5 |
| OQ15 | A · 판매자 주문 화면 전 | 사람 (개인정보 원칙) | 판매자 origin URL에 order_id를 넣어도 되는지. [아키텍처](architecture.md)는 고객·주문 ID를 URL·중앙 로그에 넣지 않는다고 하고, [인터페이스](interfaces.md) §1은 판매자 로컬에서 고객 ID만 금지한다 | 허용 범위 결정과 판매자 access log 확인 |
| OQ22 | B · D0037 v2 계약 뒤 | 담당 · 성능 수치는 측정값만 | D0036에 따라 장바구니에서 query를 만드는 방법, 학습 예제, 고객 이력 없이 나오는 성능. 지금 학습 예제는 한 고객의 앞 방문 3회 이상에서 만들므로(evaluation.md §1), 고객을 구분하지 않게 되면 어느 매장도 예제가 없다(마감 뒤 매장 개인화도 학습할 예제가 없다). 런타임이 `has_training_examples`(D0030)를 구현하면 매장은 OQ22 전까지 실데이터 보호 라운드에 출석하지 않는다. D0032의 "매장 안에서 자기 검증 고객으로 계산"도 OQ22 뒤에는 주문 단위가 된다 | 같은 split·후보로 잰 장바구니 기반 결과와 지금 고객 이력 기반 결과의 비교. 타깃은 같은 주문에서 일부를 담았을 때 나머지 메뉴이고, 매장 통계 기준선(같이 담긴 횟수)을 함께 잰다. query 구조가 바뀌면 D0024대로 새 `architecture_version`이다 |
| OQ23 | A · 키오스크 화면 정리 전 | 담당 합의 · 개인정보 범위를 바꾸면 사람 | D0036에 따라 키오스크와 POS·사장님 화면의 포인트 적립·회원·회원 예측·고객별 학습 동의·손님 목록, 구매자 화면, 시연 seed의 고객 계정과 기존 매장 DB의 회원 기록을 어떻게 정리할지 | 키오스크·POS 주문 흐름에서 구매자 개인정보를 받는 입력이 없는 화면과 테스트 |
| OQ24 | B · D0038 Approve 뒤, D0037 v2·OQ22 코드와 함께 | 담당 · 계약을 바꾸면 사람 | D0038의 G(architecture_version 3 `kiosk.S2_G.v1`)를 `commerce/packages/recommender`로 옮긴다. 장바구니 예제·장바구니 길이 범위, 매장 인기·짝 기억의 밤 갱신과 release 고정 scaler(공개 데이터로 맞춘 값, 데이터는 OQ26)·co_eps, cold 학습, 주문 0건 매장의 점수와 v2 응답(G가 점수를 내면 `is_cold_start=false`·`fallback_reason=null`), 장바구니 기준 `has_training_examples`, 개인화 기본 끔, POS 주문의 학습 예제와 POS 추천 호출(D0037과 맞춘 뒤). 실데이터 보호 라운드는 G 연결 뒤에 연다(D0038 '학습할 예제') | 연구 G와 같은 입력에서 같은 점수(작은 합성 parity), 학습 코드와 `predict_local` 점수 일치(model-lab.md §6.8), b2 게이트 통과, 학습할 장바구니 예제가 없는 매장이 보호 라운드를 폐기시키지 않는 테스트. 진행: 모델 core(`kiosk_data`·`kiosk_g`)와 실험실 `kiosk_lab`, 작은 합성 parity는 첫 MR에서. runtime 연결은 D0037·OQ25 뒤 |
| OQ25 | C · v3 release 전 | 사람 (계약) | D0038에 따라 `shared_model_manifest`의 task_kind(지금 `next_purchase` 고정)에 키오스크 과제(`add_to_cart`)를 어떻게 넣을지(enum 확장 또는 새 manifest 버전)와 v3의 preprocessing_version·text_artifact_hash, 그리고 v3의 model_variant 이름 `kiosk_cart`와 architecture_version 3의 대응(`ModelVariant`, FL client, coordinator `ARCHITECTURE_OF_VARIANT`·release 가져오기). B는 위치 특징 규칙과 이름 인코더 설정을 넘긴다 | 새 schema·fixture와 `gate contracts` 통과, release 설치·registry의 소비자 영향 정리 |
| OQ26 | B · v3 release 전 | 사람 (D0028을 고치면) | v3 공통 base와 위치 특징 scaler를 어느 공개 데이터로 만들지. D0028은 저장소에 둘 release를 "Instacart 2017로 FL 학습한 공통 base뿐"으로 정했고, D0038의 근거 숫자는 모두 DHRD·TRD다. 선택지: (가) Instacart. D0028 그대로다. 대신 G를 Instacart로 잰 값이 없다는 점을 D0038 '연구와 다른 점'에 더한다. (나) DHRD Stockholm. G의 근거 숫자가 있는 데이터다. D0028과 [데이터](data.md)의 release 규칙(학습 데이터, Git에 둘지)을 사람이 고친다. B 제안은 (나)다. TRD는 메뉴 이름이 익명 토큰이라 이름 벡터가 의미 없어 후보에서 뺀다. 이 결정 전에는 v3 release를 만들지 않는다 | 사람 결정 기록(D0028 유지 또는 수정), release의 provenance.json에 적힌 학습·scaler 데이터가 그 결정과 같음 |

## 이미 열린 구현 선택

- B: NLP model ID/revision·라이선스·tokenizer·길이/차원, 관계 이웃/시간쌍 예산, 개인화 최소 데이터 기준(step·lr은 모델 경계 §8에서 정함).
- B: 관계 이웃/시간쌍 예산은 관계 특징의 첫 소형 실행에서 정한다. E-G0는 텍스트만 쓰는 실행이라 정할 수 없다. support 척도(원 count의 log1p를 그대로 쓸지, 판매자 크기 차이를 줄이도록 판매자 안 분위수로 바꿀지). 최근 10방문 밖의 반복 이력을 모델에 줄지(P-TopFreq와의 차이를 본 뒤).
- B/C: IC α 민감도(α=∞와 0.25에서 FL−local, P−G)와 중앙 통합 학습 상한(FL 결과가 아님을 표시)을 추가 실행할지. C-natural의 후보를 train 구간 카탈로그로 제한할지.
- C: 보호 집계의 프로토콜·위협 가정·참여 하한·양자화·메시지 schema·실패/재시도는 D0026으로 정했다(이탈 복구 없는 pairwise masking, semi-honest 중앙, Z_2^32, 소수 20비트, clip = 2 × local_steps × learning_rate, 이탈 허용 0). 참여 하한은 D0029로 3곳이다(1~2곳이면 release나 상대 매장으로 업데이트가 드러나므로 열지 않는다). 전송 실패 처리는 D0035(안 보낸 매장에만 T마다 세 번 재요청한 뒤 제외, 마스크 단계에서 빠지면 새 seed로 다시 학습해 base마다 한 번 다시 열기, 5곳 조건 삭제)다. 남은 것은 `gate g4`가 출력하는 남은 항목이다. 학습된 release와 큰 판매자로 delta 크기를 다시 재는 일은 2026-10-12에 끝났다(24건 모두 잘림 0, [보호 집계 선정](secure-aggregation.md) §5). 런처의 판매자 상한은 8명이다(보호 cohort 5명과 보류 판매자). 전송 한도(npz 8 MiB)는 B의 첫 release 크기(T_lm 990,162 B, R_lm 1,148,760 B)의 7배 이상이다.
- B/C: 화면 없는 실험에서 재사용할 집계 core API와 초기 release 등록 절차.
- 팀: 제출일·발표 요구(남은 일정은 GitLab 이전 뒤 사람이 다시 정한다, [작업 규칙](../team/working-agreement.md) §8). GitLab 보호 설정의 확인 기준은 [Git 협업](../team/git-workflow.md) 'CI와 저장소 설정'을 따른다.

판매자가 통제하는 서버 환경의 존재를 시나리오 전제로 두고, 실제 서버 조달·설치·운영 제공 방식은 이번 범위 밖으로 둔다. 한 PC에서 논리적 판매자들을 모사하는 것이 기본이며 여러 PC 배치는 선택적 시연이다. 이는 서버 배포나 보안 구현을 완료했다는 뜻이 아니다([아키텍처](architecture.md)).

작은 고정 표본부터 비용과 작동 여부를 확인한다. test 결과로 hyperparameter를 고르지 않고, 합성 통과를 원자료 재현·모델 성능·보호 검증으로 대체하지 않는다. 미구현 게이트는 미구현 상태를 유지한다.
