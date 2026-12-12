# 로컬 추천 runtime · B

시작: `runtime.py`의 `open_runtime`. 공통 명세는 `commerce.packages.contracts.ports.RecommenderRuntime`이다.
`open_runtime`은 실제 runtime `seller_runtime.SellerRuntime`을 돌려준다.

## 판매자 runtime
- `feature_store.py`: 판매자 특징 원장(features.sqlite). 구매 이벤트는 ID·본문으로 한 번만 반영하고 다른 본문은 DUPLICATE_EVENT, 카탈로그는 source_seq 역순을 무시하고 같은 순번·다른 본문을 거부한다. 반영과 feature_epoch 증가가 한 트랜잭션이며, 지난 epoch의 snapshot을 다시 읽을 수 있다. D0036 전의 회원 ID(live 이벤트의 `m-…` 고객)는 주문마다 다른 `guest-<purchase_event_id 해시>`로 바꿔 저장한다. 받을 때는 중복 검사 전에 바꾸므로 A outbox가 옛 본문을 다시 보내도 같은 이벤트다. 이미 저장된 행은 원장을 열 때 한 번 바꾸고(지난 epoch도 바뀐 값으로 읽힌다, 바뀐 행이 있으면 epoch 한 번 증가) meta에 기록해 다시 돌지 않는다. SQLite는 고쳐 쓴 행의 옛 바이트를 페이지 빈 공간과 WAL에 남기므로, 바꾼 뒤 VACUUM과 WAL 비우기(TRUNCATE checkpoint)로 원장 파일 안의 옛 ID도 지운다(원장의 예전 복사본·백업과 A outbox는 해당 없음). 정리 중에 멈췄거나, 실패했거나(잠김·디스크 부족), 다른 연결이 옛 WAL을 읽고 있으면 경고만 남기고 열며 다음에 열 때 다시 한다. 끝나면 meta가 `compacted`다.
- `serving.py`: 서비스 모델 등록(architecture_version 1 = text_only = harex.T_lm.v1, 2 = text_relation = harex.R_lm.v1, 3 = kiosk_cart = kiosk.S2_G.v1), variant별 manifest 버전(`manifest_schema`: kiosk_cart는 `shared_model_manifest.v2`, 1·2는 v1)과 전처리 값(`preprocessing_for`), manifest 생성, `shared.<키>` 텐서 이름, 정규 npz(같은 텐서 → 같은 바이트), release 폴더 읽기·쓰기, 설치된 frozen 인코더(`FrozenText`).
- `seller_runtime.py`: A의 ingest(purchase_event v1·v2)·upsert·predict_local(v1 fallback 순서는 interfaces.md §4, v2 장바구니는 §4.2), C의 get_shared_manifest·export_shared_state·get_local_data_ref·train_round·install_release.
  - 모델 파일: `{model_dir}/base/{variant}/{model_version}/`(release.json·manifest.json·weights.npz)와 `CURRENT`. 검증을 모두 통과한 release만 임시 폴더→이름 바꾸기→CURRENT 순으로 반영하므로 실패하면 이전 base가 계속 서빙한다.
  - frozen 인코더는 B 설치물로 `{model_dir}/frozen_text/`에 둔다(model-lab.md §6.6). 없으면 모델을 쓰지 않고 fallback만 한다.
  - 설치: `python -m commerce.packages.recommender.install --model-dir <MODEL_DIR> --encoder-dir <받은 인코더 폴더>`가 인코더를 확인(text_artifact_hash)한 뒤 `frozen_text/`에 둔다. `--release-dir <release 폴더> --variant …`는 FL 없이 학습된 release를 설치한다(C coordinator에서 받은 것과 같은 검사).
    - 이 명령은 FL 없이 서빙만 하는 판매자용이다. FL에 참여할 판매자는 같은 release를 C의 `fl_coordinator.import_release`로 registry에 넣고 client `install_latest`로 받는다(model-lab.md §6의 3·5). 그렇지 않으면 첫 라운드의 `round_config.model_version`이 판매자 base와 달라 학습이 거부된다.
  - Instacart처럼 상대시간인 과거 원장은 달력이 없으므로 어떤 live as_of보다도 앞선 이력으로 본다.
  - train_round의 검증 고객(10명 중 1명)은 seller와 round_config.seed로 정하고 round_id는 쓰지 않는다. 그래서 seed를 라운드마다 바꾸면 검증 고객도 바뀐다. C coordinator는 한 실행 동안 seed를 고정한다. 학습 난수(배치 순서·음성)는 seller·seed·round_id로 정하므로, seed가 고정돼도 라운드마다 새로 뽑는다(fl_lab과 같은 성질).
  - install_release는 받은 manifest의 hash를 이 패키지가 기대하는 manifest(설치된 인코더의 text_artifact_hash와 preprocessing_version 포함)와 비교한다. 다른 인코더나 전처리로 만든 release는 MANIFEST_MISMATCH다.
  - personalize_local: 설치된 base 복사본에서 query_proj·scorer만 학습하고, 고정 검증 고객의 손실이 base보다 낮을 때만 `{model_dir}/personal/{variant}/{base_version}/{revision}/`에 두고 쓴다. base가 바뀌면 옛 결과는 붙이지 않는다. 설정 기본값은 `DEFAULT_PERSONAL`(두 variant 공통)이다.
  - 미리 계산(`open_runtime`은 `warm=True`로 연다): 백그라운드 스레드가 현재 epoch의 상품 텍스트 벡터 z, 원장 전체 관계, 설치된 base의 e를 계산해 둔다. 여는 때와 새 구매·새 카탈로그 버전·release 설치 뒤에 다시 돌고, 연달아 온 변경은 0.3초 모아 한 번에 처리한다. 그 사이 온 추천 요청은 같은 계산을 반복하지 않고 끝나기를 기다린다. now보다 뒤 시각의 이벤트가 있으면 z만 계산하고 나머지는 요청의 as_of로 계산한다. `wait_warm()`은 따라잡았는지 기다리고, `close()`는 스레드를 멈춘다(앱 종료 때 부르지 않아도 daemon이라 남지 않는다).
  - compare_local: snapshot·후보·두 variant의 handle을 한 번 고정하고 T-G·R-G·T-P·R-P를 채우거나 불가 사유(model_not_ready, personalization_not_ready, insufficient_data, validation_rejected, base_mismatch)를 준다.
  - 비교할 base 쌍은 `pin_comparison(text_only=…, text_relation=…)`으로 미리 고정한다(comparison.md §5, `{model_dir}/comparison.json`). 고정한 variant는 서빙 base가 새 버전으로 바뀌어도 그 버전과 그 base의 개인화로 비교하고, 고정하지 않은 variant는 요청 시작 때의 서빙 base를 쓴다. 고정한 base를 읽을 수 없으면 그 칸은 model_not_ready다.

## 모델 core
학습·평가·서비스가 같은 코드를 쓴다.
- `text_encoder.py`: frozen 텍스트 인코더(평균 pooling·L2·text_artifact_hash). `z_cache.py`: 판매자 로컬 z cache(SQLite, key = artifact·preprocessing·텍스트 해시)
- `examples.py`: "이전 방문 → 다음 방문 상품 집합" 예제와 서빙 질의(`query_example`). `replay.py`: Instacart 진행률 replay(판매자가 target 시점에 볼 수 있는 구매)
- `relations.py`: 판매자 로컬 상품 관계 snapshot(고객·장바구니·방향별 시간)
- `model.py`: 초기 설계의 두 variant(text_only 6개·text_relation 9개 공유 그룹)와 손실(정의는 모델 경계 §6). `training.py`: 판매자·snapshot별 배치 학습·고정 검증 손실·전체 후보 점수
- `harex.py`: D0022 비교용 HAREX(GCI)식 공통 뼈대(1층 Transformer)와 네 상품 표현 T_hx·R_hx·T_lm·R_lm. 서비스는 이 중 lm 두 가지를 쓴다. hx 단어 토큰 표는 판매자 로컬이라 공유·집계하지 않는다

키오스크 모델 G(D0038, architecture_version 3 `kiosk.S2_G.v1`, variant `kiosk_cart`, model.md §9).
- `kiosk_data.py`(numpy만): 주문(`KioskOrder`, 현지 날짜·시각, 기본 KST)과 장바구니 예제(주문 ID로 정한 고정 순서, 장바구니 길이 1~min(n−1, 3)), 매장 인기·짝 기억(`StoreCounts`, f_co·f_rec)과 학습용 시간 인과 짝 합, 위치 특징 8개와 `PositionScaler`, 떼어 둔 주문(검증), `has_cart_examples`.
- `kiosk_g.py`(torch): `KioskG`와 고정 등록표 `KIOSK_ARCHITECTURES = {3: ...}`, 손실·cold 배치·cold_combo, 한 라운드 학습(`train_store`), 점수(`score_cart`, 학습 코드 쪽 `score_many`). 공유 상태는 신경망·prior_w와 release에 고정하는 scaler 버퍼 2개(학습되지 않아 delta 0)다.
- 연구 G와 같은 입력에서 같은 값을 내는지는 MR의 parity 표에 있다(비공개 연구 코드는 저장소에 두지 않는다).
- **서비스 연결(OQ24, D0039).** `serving.SERVICE_ARCHITECTURES[3]`이 G이고(variant 대응은 contracts `types.VARIANT_ARCHITECTURE`) manifest는 `shared_model_manifest.v2`·task_kind `add_to_cart`(1·2는 그대로 v1), preprocessing_version은 `kiosk_data.KIOSK_FEATURES_VERSION`과 텍스트 builder 값을 잇는다. seller_runtime은 요청의 schema_version으로 경로를 고른다. `recommendation_request.v2`는 `kiosk_cart` base의 `score_cart` 점수로 `recommendation.v2`를 돌려주고, train_round(`kiosk_cart`)는 `train_store`로 delta를 만든다(scaler 버퍼 delta 0). 매장 인기·짝 기억·위치 특징은 원장의 주문(주문 ID·시각·메뉴)만으로 세고 구매자 필드는 읽지 않는다(`kiosk_data.orders_from_ledger`). `has_training_examples`는 `kiosk_cart`에서 장바구니 예제로 답하고 다른 variant에는 True다. install_release는 `kiosk_cart`에 v2 manifest만, 1·2에 v1만 받는다(kiosk_cart의 v1은 v1에 `add_to_cart`가 없어 INVALID_ENUM_VALUE, 1·2의 v2는 v2에 `next_purchase`가 없어 INVALID_ENUM_VALUE, 모르는 버전은 VERSION_MISMATCH). release_bundle은 kiosk_lab의 arm G·MiniLM 실행(`kiosk_weights.pt`)을 v2 manifest의 v3 release 폴더로 만든다(local install only).

b2 selfcheck는 작은 무작위 BERT와 가짜 인코더로 CI에서 돈다.
`UnimplementedRuntime`은 scaffold가 검사하는 기준 stub이므로 고치거나 지우지 않는다([개발 안내](../../../docs/development.md)의 scaffold 절).
작업 순서는 [B 카드](../../../docs/team/tasks/B.md)를 따른다.
A/C는 같은 runtime을 사용한다. API 시그니처/반환 객체 변경은 공통 ports/types와 호출자·검사를 함께 수정한다. 실험 core는 웹 앱을 import하지 않는다.
