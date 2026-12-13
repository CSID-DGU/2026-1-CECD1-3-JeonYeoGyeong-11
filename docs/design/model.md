# 모델 경계 — NLP, 학습, 서빙

갱신: 2026-09-24 · D0017~D0021 · 소유: B

## 1. 모델의 네 종류 상태

| 종류 | 내용 | FL 처리 |
| --- | --- | --- |
| frozen_text | 고정 사전학습 텍스트 모델·tokenizer | 동일 artifact 설치. 집계 제외 |
| shared_base | 해당 variant의 전체 추천 가중치 | FL 학습 복사본의 업데이트만 보호 집계 |
| personalized | 공통 base에서 복사해 파인튜닝한 query_proj·scorer와 optimizer | 판매자에만 저장, FL 제출 제외 |
| 파생 상태 | 고객 이력, 관계, z/l/e/h, 캐시 | 판매자에만 저장 |

초기 버전의 상품별 학습 bias는 사용하지 않는다. “관계를 로컬에서 계산한다”와 “관계 MLP 가중치가 판매자 전용이다”는 다른 뜻이다.

기본안은 **전체 추천 가중치 FL → 후반부 로컬 파인튜닝**이다(D0019). 모든 forward/backward는 판매자 안에서 실행한다. 관계값과 상품 표현은 로컬에 남기고, 그 관계를 해석하는 MLP 가중치는 공통 FL로 학습한다. 별도 adapter나 판매자 전용 관계 MLP는 첫 기본안에 두지 않는다.

## 2. NLP는 B가 새로 구현할 작업이다

사전학습 가중치를 사용해도 텍스트 생성·토큰화·배치 실행·캐시 코드는 아직 없다. NLP를 완성된 외부 모듈로 가정하지 않는다.

| 순서 | 산출물 | 완료 조건 |
| --- | --- | --- |
| 1 | Dunnhumby·Instacart·live 텍스트 builder | [데이터](data.md) §3 입력 규칙, 한국어·약어·규격·결측 fixture |
| 2 | 인코더 선정 기록 | 정확한 model ID, 고정 revision, 라이선스, tokenizer, pooling, 차원·길이 |
| 3 | frozen wrapper | padding 제외 mean pooling 등 모델 고유 규칙, eval 모드·gradient 차단, 유한 벡터 |
| 4 | z 캐시와 설치본 | 모델·설정 해시, 동일 입력 재현, 원문 변경 시 재계산 |
| 5 | 텍스트 품질 보고 | 빈 입력·unknown·정규화/토큰 잘림 충돌, 규격 보존, 처리 시간·메모리 |
| 6 | 텍스트만 추천 기준선 | E-G0, 관계 0인 상품도 후보 점수 생성 |

지원 입력은 영어 데이터와 한국어 live 상품이다. 비ASCII 제거는 금지한다. 선택한 인코더는 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`(revision `e8f8c211226b894fcb81acc59f3b34ba3efd5f42`, Apache-2.0)다. 입력은 builder 텍스트 그대로, special token 포함 최대 64토큰, padding을 뺀 평균 pooling 뒤 L2 정규화, d_text=384다. 근거와 측정은 [NLP 인코더 선정](nlp-encoder.md)에 있다. 이전 후보값 32토큰은 Instacart 상품의 9.8%를 잘라 쓰지 않는다. z는 float32다. 서비스 구조(D0024)에서는 공유 그룹 text_proj(384→d_model)가 z를 받으므로 text_proj의 입력 차원과 manifest는 d_text=384를 쓴다. Dunnhumby 텍스트를 잰 결과가 크게 다르면 선택을 다시 연다.

마커는 기본적으로 일반 문자열로 토큰화한다. 임의 special token을 추가한 뒤 미학습 embedding을 frozen 상태로 쓰지 않는다. 서로 다른 상품명이 원문에서 고유해도 토큰 절단 후 같은 입력이 될 수 있다.

text_artifact_hash = 파일별 SHA-256 목록과 인코더 설정(model ID/revision, tokenizer 설정, pooling, max_length, 출력 정규화)의 정규 JSON에 대한 SHA-256. 파일 목록은 상대 경로순 정렬한다. tokenizer와 가중치·config를 함께 식별한다. preprocessing_version은 텍스트 builder와 관계 특징이 내는 출력의 이름이다(§7). 판매자 이벤트로 fit한 사전·통계를 포함하지 않는다.

## 3. 공통 함수와 입력 경로

| 공유 그룹 | 역할 |
| --- | --- |
| shared.time_mlp | 방향별 시간 간격·관측/검열 비트 |
| shared.relation_mlp | 고객·장바구니 강도, support, 이웃 텍스트 해석 |
| shared.relation_pool | 이웃 집합을 관계 표현으로 집계 |
| shared.fusion | 텍스트 z와 관계 l 결합 |
| shared.basket_encoder | 방문 내 상품 집합 표현 |
| shared.seq_time_pos | 방문 순서·시간 간격 |
| shared.sequence | 방문 시퀀스 처리 |
| shared.query_proj | 고객 query |
| shared.scorer | 로컬 후보 상품 공통 점수 |

**서비스 구조는 [결정](decisions.md) D0024를 따른다.** D0022 뼈대의 lm 표현(text_only = harex.T_lm.v1, text_relation = harex.R_lm.v1)이며, 공유 그룹은 text_proj·fusion·position·sequence·query_proj·scorer와 text_relation의 time_mlp·relation_mlp·relation_pool이다. 아래 표와 §6의 basket_encoder·seq_time_pos·d_model 64·2층은 초기 후보 구조로 남긴 기록이다. 그룹 수(6·9)와 관계 경로·개인화 대상은 같다.

위 9개는 text_relation의 그룹이다. text_only는 time_mlp/relation_mlp/relation_pool을 제외한 6개를 사용하며 l=0인 Fusion을 처음부터 학습한다([모델 비교](comparison.md) §2). 이름은 그룹이며 실제 export는 shared.relation_mlp_l0_w처럼 평탄한 층별 키다. 텐서 key·shape·dtype은 variant별 B manifest로 고정하고 C는 해당 목록만 검증한다. 기본 shared dtype은 float32, 정규화는 LayerNorm. 고정 상품 ID별 출력행·공유 상품 ID embedding table은 쓰지 않는다.

    z[c] = frozen_text(build_product_text(c))
    R[c,j] = local_relations(c,j, snapshot)
    l[c] = 0 if no observed neighbors else rho(mean(phi(R[c,j], z[j])))
    e[c] = fusion(z[c], l[c])
    h[u] = sequence(basket(e[history[u]]), time, masks)
    score[u,c] = scorer(query(h[u]), e[c])

이력 0은 명시적 분기로 l=0을 만든다. MLP(0)=0이라고 가정하지 않는다. 후보는 활성 로컬 카탈로그이며 구매 0인 상품을 제외하지 않는다. 각 고객의 h는 요청 cutoff마다 계산한다.

X[u,c]와 B[b,c]는 구매 여부의 이진 행렬이다. 공동구매 강도는 R_ij/sqrt(R_ii R_jj), support는 log1p로 분리한다. 분모 0이면 관측 없음. 수량은 초기 모델 입력에서 제외한다.

시간 관계는 채택한 설계대로 q[c→j]=mean_d(time_mlp(log1p(min(d,30)), 관측/검열 비트))다. 반대 방향을 별도로 만든다. 같은 basket의 동시 구매는 이 시간쌍에서 제외하고 basket 관계로 표현한다. 간격을 먼저 평균/중앙값 하나로 줄여 MLP에 넣는 방식은 동일하지 않으며 기본안으로 묵시 대체하지 않는다. Instacart의 실제 경과일 하한이라는 [데이터](data.md)의 제한도 유지한다.

기존 sim_bask 단독 top-K는 동시구매가 적은 고객/시간 관계를 잘라낼 위험이 있어 최종 고정값에서 해제한다(D0018). B는 고객·바스켓·시간 각각의 후보를 합치는 제한 이웃 방식과 시간쌍 추출/샘플링 규칙을 세 관계가 서로 다른 이웃을 선택하는 작은 합성 예제로 확인한 뒤 관계 특징의 첫 소형 실행에서 예산을 확정한다(E-G0는 텍스트만 쓴다). 최근접 후속 방문/전 조합 등의 시간쌍 정의를 서로 다른 코드에서 임의로 선택하지 않는다. 확정 규칙·seed·K는 preprocessing_version에 반영한다.

## 4. A·B·C의 로컬 API

초기 뼈대 PR #3에서 `commerce.packages.contracts.ports`/`types`/`errors`와 `commerce.packages.recommender.runtime.open_runtime`을 추가했다. 모든 runtime API는 동기 함수다. A의 merchant lifespan이 runtime 하나와 jobs를 만들고 같은 객체를 C client에 주입한다. C start/stop은 async다. 장시간 학습·개인화는 판매자당 단일 jobs 실행기를 사용한다. `docs/development.md`에 호출 경로가 있으며 실모델·영속 반영은 아직 미구현이다.

B는 seller별 RecommenderRuntime 객체를 제공한다. A와 C는 같은 판매자 객체에 연결하고 다른 판매자 상태를 전역 singleton으로 섞지 않는다.

메서드 시그니처와 반환 타입은 `commerce/packages/contracts/ports.py`의 `RecommenderRuntime`과 `types.py`가 기준이다. 아래는 코드에 없는 의미다.

ingest 정상 반환은 영속 반영 완료를 뜻한다. 이미 같은 event ID·본문이면 성공으로 반환하고, 다른 본문이면 DUPLICATE_EVENT다. D0036 전의 회원 ID(`m-…`)는 같은 사람의 주문을 묶으므로, B는 받을 때와 기존 원장을 열 때 한 번 주문마다 다른 `guest-…`로 바꿔 저장한다(바꾼 본문으로 중복을 판단하고, 옛 ID는 원장 파일에서도 지운다). B는 이벤트 기록·반영 ID·feature_epoch를 같은 특징 DB 트랜잭션으로 갱신한다. catalog의 source_seq는 A의 로컬 outbox 순번이며 같은 상품의 오래된 갱신이 새 값을 덮지 않도록 저장한다. source_seq는 catalog JSON에 임의 추가하지 않는다.

A는 DB 커밋 후 전달을 시도하고 실패하면 pending을 유지한다([인터페이스 계약](interfaces.md) §2). B의 저장소 생성·DDL은 B만 수정하며 A DB에 캐시 테이블을 추가하지 않는다.

local_data_ref는 seller와 특징 스냅샷을 식별하는 opaque 값이다. C는 파싱하거나 경로로 사용하지 않는다.

model_variant는 text_only/text_relation, mode는 global/personalized/auto다. 이들은 판매자 내부 함수 인자이며 기존 recommendation_request JSON에 추가하지 않는다. mode=global은 공통 base만, personalized는 그 base에 대응하는 승인된 tail만 사용한다. 명시 personalized가 없으면 NOT_FOUND에 해당하는 로컬 오류로 거부한다. auto는 현재 base의 승인된 개인화가 있으면 사용하고 없으면 base를 쓴다. 이 선택 자체를 no_customer_history fallback으로 표시하지 않는다.

한 seller runtime이 두 variant를 관리하되 A 이벤트는 B 특징 저장소에 한 번만 반영한다. 두 variant가 동일한 원장/feature_epoch를 읽고 모델·파생 cache는 분리한다. compare_local은 snapshot과 각 모델 핸들을 한 번에 고정한다. 반환 객체와 unavailable 표시는 [인터페이스 계약](interfaces.md) §4, [모델 비교](comparison.md) §5를 따른다.

TrainingResult는 shared_delta(dict[str, numpy.ndarray]), metrics(dict), completed(bool)를 가진 B의 로컬 반환 객체다. C의 판매자 FL client가 completed를 delta_manifest에 옮긴다. 수행할 학습 예제가 없으면 같은 manifest shape의 0 delta와 completed=false를 반환하며 집계하지 않는다. 이는 HTTP JSON 계약을 새로 늘리는 것이 아니다.

## 5. 학습·서빙 동시성

- train_round는 round_config가 지정한 **공통 base의 학습용 복사본**과 시작 시점의 특징 스냅샷을 사용한다. 개인화된 서빙 tail을 시작값으로 사용하지 않는다. 지정 base가 없으면 다른 버전으로 대체하지 않고 학습을 거부한다.
- shared_delta는 학습 후 가중치에서 시작 가중치를 뺀 값이다. 초기 구현에서는 추가 로컬 step 재스케일을 하지 않는다.
- install_release는 key·shape·dtype·유한값·manifest/weights 해시를 확인한 새 서빙 객체를 준비하고 객체·버전·캐시 핸들을 한 번에 교체한다.
- 실패·시간 초과·집계 폐기 시 기존 서빙 버전을 유지한다. 요청 하나는 시작할 때 잡은 단일 서빙 버전으로 끝난다.
- 새 거래는 최신 feature_epoch에 반영한다. 진행 중 학습은 시작 스냅샷을 유지하고 다음 라운드부터 새 거래를 쓴다.
- 한 seller의 학습은 동시에 한 작업만 실행한다. C가 중복 라운드를 막고 B도 재진입을 거부한다.

- FL와 개인화 작업도 seller 단위 작업 큐로 직렬화한다. 두 variant의 실험은 첫 구현에서 차례로 수행해 메모리와 충돌을 줄인다.
- export_shared_state는 해당 variant의 배포된 공통 base만 반환한다. 학습 복사본 delta는 TrainingResult로만 반환하고 개인화 tail은 어느 FL export 경로에도 포함하지 않는다.
- install_release는 base를 갱신하고 새 base의 공통 추천을 원자 활성화한다. 기존 개인화는 새 base와 호환되지 않는 상태로 표시하고 적용하지 않는다. 이후 새 base에서 다시 개인화한다. 검증에 실패한 release는 이전 서빙을 유지한다.
- 이미 설치된 동일 버전·해시의 재전달은 멱등 성공이며 유효한 개인화를 초기화하지 않는다. 같은 버전에 다른 해시가 오면 거부한다.
- **작업을 시작하는 쪽.** B는 스스로 학습을 시작하지 않는다. FL 라운드는 C의 판매자 FL client가, 개인화는 판매자 화면(A)의 실행 요청이 판매자 jobs 실행기를 거쳐 부른다. 새 base를 설치한 뒤 개인화를 자동으로 다시 하지 않으며, 그동안 비교의 P칸은 준비되지 않음으로 표시된다. 구매 반영은 학습 작업이 아니다.
- 학습·개인화 중에도 ingest·upsert·predict_local·compare_local은 그대로 동작한다. 실행 중에 온 두 번째 작업은 JobBusyError로 거부하고 쌓아 두지 않는다(A의 jobs 실행기와 B runtime 모두).
- 작업이 예외로 끝나거나 프로세스가 중간에 멈추면 서빙 base·개인화·특징 원장은 그대로이고 작업 잠금은 풀린다. 라운드 결과는 메모리에만 있으므로 재시작 뒤 이어서 하지 않는다. 개인화는 다 만든 결과만 원자적으로 반영한다. 재시작하면 CURRENT의 base와 그 base의 개인화를 다시 읽는다.
- 학습할 예제가 없는 판매자(빈 원장 포함)는 §4대로 0 delta·completed=false다. 이런 판매자가 cohort에 들어 라운드를 폐기시키지 않도록, 런타임이 `has_training_examples`로 알려 주면 FL client가 출석하지 않는다([결정](decisions.md) D0030, OQ20 A안).

## 6. 학습 기본값과 정확성

초기 후보: d_model=64, Transformer 2층·4 heads, FFN 256, MLP hidden 128·GELU, L=10, 방문당 최대 32개. 이 값과 dropout·pooling·정렬 규칙을 모델 config에 기록한다. 32 초과 바스켓의 절단률을 상품 단위로 측정하고 정답 집합은 자르지 않는다. 카테고리 개수 통계로 상품 절단률을 추정하지 않는다.

target 방문의 상품 집합에서 양성 1개를 고르고 배치 공유 음성 N_neg(후보 200)를 점수화한다. **예제별로 정답 집합 전체를 음성에서 제외**한다. 중복 음성은 한 번만 센다. 카탈로그가 작으면 가능한 음성 수로 줄이고, 음성이 없으면 해당 예제를 건너뛰어 기록한다. 표본 수는 중앙에 보내지 않는다.

**손실의 정의(OQ01).** 위 문장을 이렇게 구현했다(`model.sampled_softmax_loss`, `training.batch_loss`).
- 양성은 학습 step마다 정답 집합에서 균등하게 하나 뽑는다. 뽑는 순서는 config의 seed로 고정한다.
- 음성은 그 판매자 카탈로그에서 중복 없이 N_neg개를 뽑아 배치 전체가 함께 쓴다. N_neg=0이면 카탈로그 전체가 음성이다.
- 손실은 [양성, 음성] 위의 softmax cross-entropy다. 예제마다 정답 집합에 든 음성은 가린다. 배치 손실은 쓸 수 있는 예제(음성이 하나 이상 남은 예제)의 평균이다.
- 배치는 한 판매자·한 관계 snapshot에서만 만든다.
- N_neg=200은 D0022 비교에서 카탈로그 전체 softmax와 견준 뒤 유지했다(차이가 일정하지 않았다).
- 근거는 `recommender/tests/test_model.py`의 `Loss`(손으로 계산한 손실·gradient, 정답 음성 제외, 평균 대상)와 실행 기록의 config다.

**예제의 과거만 쓰기(OQ02).** 한 snapshot 안에서도 예제마다 그 target보다 앞선 방문만 입력과 관계에 쓴다([평가](evaluation.md) §2의 cutoff). 다음 테스트가 근거다.
- `test_examples`: 뒤 방문과 정답을 바꿔도 이전 예제의 입력·과거 구매 수가 같다.
- `test_relations`의 `Snapshot`: replay 구간 밖 방문은 관계에 들어가지 않는다.

local_steps=40, batch_size=64, max_local_epochs=6은 시작 후보다. 실제 step은 min(local_steps, ceil(n_train/batch_size) × max_local_epochs); max_local_epochs=0은 상한 없음, local_steps=0은 학습 없음이다. 부분 배치는 실제 크기로 계산하므로 소비 예제 수가 항상 2,560이라고 하지 않는다. 빈 학습셋이면 completed=false이고 제출 집계에 넣지 않는다.

optimizer는 라운드마다 새 AdamW, 초기 lr=0.001·weight_decay=0.01·clip norm=1. 실제 채택 config를 기록한다. 검증 고객 9:1 분할은 train 안에서 한 번 만들고 seller·run seed로 고정한다. **val_split seed에는 round_id를 넣지 않는다.** 반대로 라운드 학습의 난수(배치 순서·음성 샘플)는 seller·run seed·round_id로 정해서, 한 실행이 seed를 고정해도 라운드마다 새로 뽑는다(실험실 `fl_lab`도 라운드·판매자마다 바꿨다). 검증 손실의 음성은 run seed로 고정해 라운드끼리 비교한다. 너무 적어 유효 검증셋이 없으면 loss_mean=null, 조기 종료 판단에서 제외하고 사유는 로컬에 남긴다.

metrics = loss_mean(고정 로컬 검증 손실 또는 null), grad_norm_mean(유한값 또는 null). seller·round·completed는 delta_manifest가 소유한다. 합성 모드의 전송은 round_submission.v1, 최종 모드는 보호 집계 안에서 합산한다.

후보 e에는 gradient가 흐른다. CPU 예산 때문에 이력 e를 detached cache로 사용하면 그 근사와 갱신 주기를 모델 config에 기록한다. 관계 마스킹 0/10/50/100%는 학습 증강이며 신상품 평가 정의와 구분한다.

## 7. 캐시와 검증

실험 학습과 서비스는 같은 core 모델·특징 코드를 사용한다. 초기 checkpoint·불변 architecture config·release 설치와 서빙 동일성 검사는 model-lab.md를 따른다. NLP만 사전학습 가중치로 시작하며 관계/sequence/scorer의 프로젝트 가중치는 별도 실험에서 학습한다.

z key: text_artifact_hash + preprocessing_version + 정규 텍스트 SHA-256.
preprocessing_version은 텍스트 builder와 관계 특징이 내는 출력의 이름이다. 소스 파일의 바이트가 아니다. 출력을 바꾸는 수정만 새 값을 받고, 고정 입력의 출력을 검사하는 테스트(`recommender/tests/test_preprocessing.py`)가 새 값 없이 출력이 바뀌는 것을 막는다. 값이 바뀌면 그 전 release와 z cache는 맞지 않게 된다.
l/e key: model_variant + base_model_version + preprocessing_version + feature_snapshot_id + item_id. 마스킹 실행은 별도 feature_snapshot_id를 갖는다. 개인화는 query/scorer만 변경하므로 base의 l/e를 재사용할 수 있다. 최종 점수/추천 cache를 도입하면 personalization_revision과 요청 cutoff/후보도 key에 포함한다.
이는 불변 base의 추론 cache 규칙이다. 전체 FL 학습 중에는 매 optimizer step마다 임베딩 함수도 바뀌므로 base cache를 현재 학습 결과로 재사용하지 않는다. 후보 e는 현재 학습 복사본으로 계산해 gradient를 유지한다. 선택적인 이력 detached cache는 §6의 근사 설정·갱신 주기를 따르고 서빙 cache와 분리한다.
h는 요청별 계산. 모든 캐시와 반영 ID는 B 특징 저장소에 둔다.

카탈로그 변경과 완료 구매는 feature_epoch를 올린다. 첫 구현은 l/e 전체 무효화로 정확성을 확인하고, 이후 의존 이웃을 정확히 계산할 수 있을 때 부분 무효화를 도입한다. 상품 텍스트 수정은 z와 그 텍스트를 소비하는 관계 표현을 다시 만든다.

b2는 frozen 해시 불변, 공유 층 gradient, export에 local/frozen/상품축/고객축 없음, 버전 교체 실패 시 기존 추천 유지, 검증셋 불변을 확인한다. 신상품 구매 후 feature_epoch 증가와 관계를 실제로 만드는 입력에서 e 갱신을 확인한다.

## 8. 후반부 개인화와 버전

개인화는 [작업 규칙](../team/working-agreement.md) §8의 줄이는 순서 4번이다. 아래 불변식만 고정한다. 설정 항목, ID 형식, 저장 경로는 B가 구현할 때 정하고 PR에 적는다. 반환 객체는 `types.PersonalizationResult`가 기준이다.

1. 해당 variant의 공통 base 복사본에서 시작하고 query_proj·scorer만 학습한다. 나머지는 freeze/eval로 둔다. 개인화 설정은 validation에서 정해 두 variant에 똑같이 적용한다.
2. 공통 학습과 같은 음성·정답·보류 규칙을 쓰고, 검증/test label을 학습에 쓰지 않는다.
3. 결과는 판매자 로컬에만 둔다. 어떤 FL export나 중앙 release에도 넣지 않고, 공통 가중치를 덮어쓰지 않는다.
4. 개인화 결과는 만든 base에만 붙인다. base가 바뀌면 옛 결과를 쓰지 않고 새 base에서 다시 만든다.
5. 데이터가 없거나 검증을 통과하지 못하면 공통 base로 서비스하고, 비교에서 P칸을 G 결과로 채우지 않는다.

**개인화 설정(2026-10-08).** lr 0.0003, 40 step, batch 64, 음성 200이고 두 variant에 같이 쓴다(`seller_runtime.DEFAULT_PERSONAL`).
- 고른 방법: Instacart 보류 판매자 10곳에 첫 release를 base로 두고, 1차로 lr {0.001, 0.003, 0.01} × step {40, 120}, 2차로 더 작은 쪽 lr {0.0003, 0.001} × step {10, 20, 40}을 personalize_local과 같은 분할·검증 기준으로 돌렸다(`evaluation/personal_sweep.py`). 두 variant의 검증 손실 개선 평균이 가장 큰 설정을 골랐다.
- 결과: text_relation은 8/10곳에서 채택되고 검증 손실이 평균 1.4% 줄었다. text_only는 5/10곳에서 채택되고 평균으로는 0.4% 늘었다. 그래서 채택되지 않은 곳은 base로 서비스한다.
- lr을 키우거나 step을 늘리면 과적합해서 채택이 줄고 검증 손실도 나빠졌다(lr 0.01은 0~1/10곳).
- 각 고객의 마지막 방문(선택에 쓰지 않음)에서 채택된 개인화를 쓰면 HR@10은 text_relation +0.6pt, text_only −0.1pt였다.
- 최소 데이터 기준(학습 예제 20, 검증 예제 5)은 시작값 그대로다.
- 이 10곳은 설정을 고르는 데 썼다(각 고객의 마지막 방문 전까지 전부가 원장). 그래서 A-few 결과를 같은 10곳의 test 구간으로 보고하면 test 구간을 보고 고른 셈이 된다(evaluation.md §4.1). A-few는 다른 보류 판매자로 보고하거나, 같은 곳이면 이 점을 결과에 적는다.

recommendation.model_version은 실제 서빙 가중치의 opaque ID다. C의 round_config.model_version은 항상 공통 base ID다. A는 서빙 ID를 해석해 모델 URL을 만들지 않는다.

b2에서 개인화 전후 공통 base 해시 불변, 두 그룹 밖 가중치 불변, export에 개인화 값 없음, 다른 base와의 결합 거부를 확인한다.

## 9. 키오스크 서비스 모델(D0038)

키오스크 서비스의 추천 점수는 [결정](decisions.md) D0038의 G(architecture_version 3 `kiosk.S2_G.v1`)가 낸다. 입력은 지금 담은 메뉴(D0037의 v2 요청)이고 구매자와 지난 방문은 읽지 않는다. 구조와 설정은 D0038에 있다. 요약하면 D0022 뼈대 + 메뉴 이름(MiniLM)과 매장 안 위치 특징 8개 + store prior(매장 인기, 매장 짝 기억 f_co·f_rec) + cold 학습 0.5다. 연구 숫자는 FedAvg 20라운드로 쟀고, 서비스 라운드는 D0029·D0034·D0035의 운영 규칙대로 열린다.

- **공유와 로컬.** FL로 학습해서 공유하는 것은 신경망(text_proj·position(장바구니 순서 임베딩)·sequence·query_proj·scorer)과 prior 가중치 3개뿐이다. 매장 인기·짝 기억은 §1의 "파생 상태"처럼 매장 안에서 밤마다 다시 세고, 위치 특징은 매장 안에서 학습할 때와 release를 받을 때 다시 센다. 셋 다 집계에 넣지 않는다. 위치 특징 scaler는 실험실에서 공개 데이터의 학습 매장 행으로 맞춘 값이고(DHRD Stockholm, D0028 수정), co_eps와 함께 release에 고정한다. scaler 버퍼는 release로 내려가기만 하고 FL delta는 0이다. 서비스 매장의 데이터로 다시 맞추지 않는다. 연구판과 다른 점(이름 벡터, scaler, 균등 delta 평균)은 D0038에 있다.
- **위의 절과의 관계.** §3의 관계 경로(time_mlp·relation_mlp·relation_pool)와 고객 query는 v3에 없다. §6의 다음 방문 예제 대신 주문 하나에서 만든 장바구니 예제를 쓴다. §8의 개인화는 v3에서 기본으로 끈다. 그 밖의 §4~§5 런타임 규칙(작업 직렬화, release 원자 교체, `has_training_examples`)은 그대로이고, `has_training_examples`는 장바구니 예제 기준으로 답한다.
- **실험실 모델은 그대로다.** 다음 장바구니 모델(architecture_version 1·2, D0022·D0024)은 HAREX 비교(D0022 1차 대비)와 보관용으로 남는다. OQ22 pilot의 장바구니 학습 R_lm·T_lm도 1·2 구조의 비교 실험이다.
- **구현(OQ24 첫 단계, `recommender/kiosk_data.py`·`kiosk_g.py`, 실험실 `evaluation/kiosk_lab.py`).** 연구 G의 식을 그대로 옮겼다. 정할 것으로 남아 있던 값은 이렇게 했다.
  - 주문: 고유 메뉴와 현지 날짜·시각(서비스는 KST +09:00 고정). 상대시간 원장(Instacart)은 날짜가 없어 거부한다. 텍스트가 없는 메뉴의 줄은 어떤 수를 세기 전에 뺀다.
  - 장바구니 예제: 고유 메뉴 2개 이상인 주문 하나에 하나. 담은 순서는 sha256("cart_order:0:<주문 ID>:<메뉴 ID>")의 균등값 순(같으면 메뉴 ID), 장바구니 길이 k는 sha256("gci_s2_k:0:<주문 ID>")로 1~min(n−1, 3). 학습 softmax는 그 매장에서 팔린 메뉴 전체이고, 매장 인기는 예제 자기 주문을 뺀다. 짝 기억 특징은 예제 날짜 전 주문만 본다.
  - 위치 특징 8개(인기 백분위, 시간대 5개 lift, 혼자 사는 비율, 장바구니 크기, 각각 매장 기준으로 10주문 축소)는 학습할 때와 release를 받을 때 매장 주문으로 다시 센다. scaler는 실험실에서 공개 데이터의 학습 매장들의 팔린 메뉴 행으로 맞춘 평균·표준편차를 float32 버퍼 2개(`shared.pos_scaler_mean`·`shared.pos_scaler_std`)로 가중치에 넣는다. 학습되지 않아 FL delta는 늘 0이다. 서비스 매장의 데이터로 다시 맞추지 않고, 매장은 위치 통계를 밖으로 보내지 않는다. 안 팔린 메뉴는 0이다.
  - 점수: 담은 메뉴는 처음 나온 것만 남기고 모르는 메뉴를 뺀 뒤 마지막 50개. 후보는 담은 메뉴를 뺀 매장 메뉴 전부, 순서는 점수 내림차순·같으면 메뉴 ID 오름차순. 주문 0건 매장도 같은 경로다(prior가 상수, 위치 특징 0).
  - 검증: 매장 안에서 떼어 둔 주문. sha256(정규 JSON ["kiosk_val", 판매자, 주문 ID])로 10건 중 1건이고 run seed·라운드를 쓰지 않는다. 장바구니 예제가 20건 이상이고 학습 예제가 하나 이상 남을 때만 떼고, 아니면 전부 학습하고 loss_mean은 null이다.
  - 알려진 한계(연구와 같음): 학습에서 날짜 인과적인 것은 짝 기억뿐이다. 매장 인기(예제 자기 주문만 뺌)와 위치 특징은 학습 구간 주문 전체(예제 뒤 주문 포함)로 세고, 서비스는 지난 주문만 본다. 그래서 학습과 서비스 입력이 조금 다르고 작은 매장일수록 차이가 크다. 인과적 변형은 후속 실험이다.
  - 실험실 평가(`kiosk_lab`)의 질의는 연구 S2와 같다. 평가 주문마다 k = 1, 2, 3 각각 담은 순서의 처음 k개가 장바구니다. 학습 예제의 장바구니 길이 규칙과 다르다.
  - 연구와 다른 점: 이름 벡터(MiniLM 384), scaler 출처(공개 데이터로 맞춘 release 고정값, 매장 데이터를 쓰지 않음), 균등 delta 평균, 검증 주문, 텍스트 없는 줄 제외, 점수의 담은 메뉴 중복 제거(연구는 중복을 그대로 넣는다), 서비스의 학습량(round_config의 planned_steps; 실험실과 연구는 라운드당 1 epoch). 연합 통계(fed_co·fed_pop·s2_x)와 신메뉴 기능은 옮기지 않았다(D0038).
- **판매자 runtime 연결(OQ24, D0039 계약 위).** variant `kiosk_cart`는 architecture_version 3이고(대응은 contracts `types.VARIANT_ARCHITECTURE`·`VARIANT_TASK_KIND`), B가 만드는 manifest는 `shared_model_manifest.v2`·task_kind `add_to_cart`, preprocessing_version은 `kiosk_features.v1+<텍스트 builder 값>`이다. architecture_version 1·2의 manifest는 그대로 `shared_model_manifest.v1`(`next_purchase`)이다.
  - release 설치: `install_release`와 재기동 때 base 읽기는 variant마다 B가 만드는 버전(`kiosk_cart`는 v2, `text_only`·`text_relation`은 v1)이 아니면 VERSION_MISMATCH로 거부하고, manifest_hash가 B 자신의 manifest와 같은지 확인한다. 계약 검증(`manifest_contract`, 자기 schema_version 기준)은 `install_release`에서만 한다. 1·2를 v2로 실은 manifest는 task_kind가 `next_purchase`면 계약 스키마에서 INVALID_ENUM_VALUE로(v2의 task_kind는 `add_to_cart` 하나), task_kind까지 `add_to_cart`로 바꾸면 B의 VERSION_MISMATCH로(C에서는 짝 검사의 MANIFEST_MISMATCH로) 거부된다. `release_bundle`이 쓰는 kiosk_cart 폴더의 manifest도 v2다.
  - 서빙: `predict_local`은 요청의 schema_version으로 경로를 고른다. `recommendation_request.v2`는 설치된 `kiosk_cart` base로 점수를 내 `recommendation.v2`로 답한다. 후보는 v1과 같은 명시 후보·활성 카탈로그 규칙에서 담은 메뉴를 뺀 것이다. 카탈로그에 없거나 비활성인 담은 메뉴는 무시하고, 남은 것이 없거나 남은 메뉴에 텍스트가 하나도 없으면 `unknown_cart_items`다. `kiosk_cart` base가 없으면 `no_shared_model`이 먼저다. G가 점수를 내면 주문 수와 상관없이 `is_cold_start=false`·`fallback_reason=null`이다. 개인화는 끈다(`mode=personalized`는 NOT_FOUND). v2 요청의 `model_variant` 인자는 무엇도 고르지 않는다. v1 요청에 `model_variant=kiosk_cart`를 주면 ValueError이므로 A의 v1 경로는 `text_only`·`text_relation`만 넘기고, C의 FL 설정 값(`FL_MODEL_VARIANT=kiosk_cart` 등)을 v1 호출에 넘기지 않는다.
  - v1에서 v2로 옮길 때 이미 `purchase_event.v1`로 보낸 주문을 v2로 다시 보내지 않는다. 두 버전의 `purchase_event_id`가 같은 식(seller_id, source, basket_id_local)이라 B가 `DUPLICATE_EVENT`로 거부한다.
  - 매장 통계의 입력: 매장 인기·짝 기억·위치 특징은 원장의 주문을 주문 ID·완료 시각·메뉴만으로 읽어 센다(`kiosk_data.orders_from_ledger`). purchase_event v1(A의 guest 주문 포함)과 v2를 똑같이 읽고 구매자 필드는 읽지 않는다(D0036·D0038).
  - 매장 인기·짝 기억의 갱신 시점: 요청 as_of의 KST 날짜보다 앞선 날의 주문만 센다. 날짜가 바뀐 뒤 첫 요청(또는 새 base·카탈로그 메뉴 변경)에서 다시 센다. 이것이 위의 "밤마다 다시 센다"의 구현이다. D0029의 마감 snapshot 대신 날짜를 기준으로 고른 이유는 장바구니 요청이 FL client 설정(close_snapshot) 없이도 같은 규칙을 따르게 하기 위해서다. 전날 주문이 늦게 전달되면 다음 날 갱신에서 들어간다.
  - 위치 특징의 갱신 시점(D0038): base를 설치한 KST 날짜보다 앞선 날의 주문으로 설치 뒤 한 번 센다. 설치 날짜는 `base/kiosk_cart/INSTALLED.json`에 남아 재시작해도 같은 값이다. 새 base 설치(라운드 뒤 새 release 포함)와 카탈로그의 텍스트 메뉴 변경 때만 다시 센다. 실험실 평가가 위치 특징을 train_end로 고정하고 매장 인기·짝 기억만 날마다 다시 세는 것과 같다. 학습은 라운드마다 고정한 snapshot 전체로 센다.
  - 같은 basket ID: 원장은 (source, basket_id_local)마다 하나다. live 주문은 basket ID를 주문 ID로 쓰고, 다른 source(재생 데이터)의 주문은 `<source>:<basket ID>`로 써서 서로 다른 주문으로 센다. 날짜·시각은 source와 상관없이 KST로 정한다.
  - 학습: `train_round(kiosk_cart)`는 고정한 snapshot의 장바구니 예제에서 떼어 둔 검증 주문을 빼고 `kiosk_g.train_store`를 planned_steps(§6 식)만큼 돈다. round_config의 n_neg는 쓰지 않는다(전체 softmax). scaler 버퍼의 delta는 0이다. `has_training_examples`는 `kiosk_cart`에서 장바구니 예제(텍스트 있는 고유 메뉴 2개 이상인 주문)로 답하고, 다른 variant에는 True(확인 전과 같이 참여)다.
  - 근거: `recommender/tests/test_kiosk_runtime.py`(작은 합성 매장). v2 요청 점수가 같은 원장에서 `kiosk_g.score_cart`를 직접 부른 값과 같다(model-lab.md §6.8). 라운드 delta도 `train_store`를 직접 부른 값과 같다. 구매자만 다른 원장은 같은 통계·점수를 낸다. 주문 0건 매장도 G 점수를 받는다.
  - v3 release: 공통 base와 scaler 데이터는 DHRD Stockholm이다. release는 처음에 로컬 설치 전용이었고(D0028 수정, 2026-12-12), 2026-12-13부터 `commerce/models/releases/dhrd-se-g-fit76-s0`에 있다(D0028 수정, #65). `release_bundle`은 kiosk_cart 폴더를 `commerce/models/releases` 아래에 쓰지 않고 provenance에 local install only를 적는다. 로컬 설치용 release `dhrd-se-g-fit76-s0`는 DHRD Stockholm 0~75일로 학습했다(test 76~89일은 읽지 않음, 비보호 FL 시뮬레이션 D0020). A의 v2 요청 전환과 서비스 기본 variant의 `kiosk_cart` 전환(D0039)은 !117(A)·!118(C)이다.
  - 담은 메뉴 4개 이상 장바구니는 재고 자르지 않기로 했다(아래).
  - 담은 메뉴 4개 이상 장바구니(측정, 2026-12-13, #65): 학습 장바구니는 최대 3개(max_cart 3)라 장바구니 순서 임베딩의 4번째 이후 행은 학습되지 않는다(작은 probe에서 39 step 뒤 0~2행은 최대 0.15, 3~49행은 최대 0.016 이동, weight decay만). 서빙은 마지막 50개를 읽는다. DHRD Stockholm val 62~75일에서 0~61일로 학습한 G(실행 `g_dhrdse_fit62_s0`)로 담은 메뉴 4~8개 질의 3,359개(460곳)를 쟀다. 신경망이 최근 3개만 읽게 하면 store-macro hr@4가 지금 서빙(.4532) 대비 −.0013 [−.0037, +.0001], 처음 3개만 읽게 하면 −.0018 [−.0067, +.0013]로 차이가 없었다. 신경망 없이 매장 인기와 짝 기억만 쓴 값도 지금 서빙 대비 +.0011 [−.0108, +.0139]여서, 4개 이상 장바구니의 순위는 사실상 매장 인기와 짝 기억이 정한다. 그래서 서빙 장바구니는 자르지 않는다. seed 1개, 후보는 매장 전체 메뉴, 구간은 매장 paired bootstrap 2,000회 95%이고 연구 숫자와 비교할 수 없다.

관련 미확정 사항과 완료 증거는 [열린 구현 항목](open-questions.md)를 확인한다.
