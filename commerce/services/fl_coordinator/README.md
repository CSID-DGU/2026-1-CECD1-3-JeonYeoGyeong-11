# FL coordinator · C

진입점: `main:app`. `REGISTRY_DIR`·`AUTH_FILE`·`ROUND_STATE_DIR`가 없으면 health만 제공한다. 런처는 지금 이 값을 넘기지 않는다. 셋을 주면 아래 라운드 경로를 연다. `FL_MODE`가 프로세스 하나의 라운드 종류를 정한다: `protected`(기본값, D0026)와 `synthetic_plaintext`(D0025). 보호 coordinator는 평문 제출을, 평문 coordinator는 키 교환을 403 `FORBIDDEN`으로 거부한다. 검사는 `gate c1`(합성)·`gate g4`(보호).
작업 순서는 [C 카드](../../../docs/team/tasks/C.md)를 따른다. 합성 라운드는 생성 합성 텐서만 쓴다. 실데이터는 보호 라운드(`FL_MODE=protected`)에서만 받는다(D0020, D0030).

## 구성 요소

- `round_core.py`: `SyntheticRound`(고정 cohort 전원 완료 시 균등 평균, 아니면 전체 폐기, 개별 delta는 메모리에만 두고 라운드가 끝나면 버림)와 `ModelRegistry`.
- `aggregate_uniform(deltas)`: B의 실험실 실행기가 직접 부르는 같은 규칙이다. 입력은 고정 cohort 순서의 delta 목록이며 미완료 참여자는 `None`으로 넣는다. 반환값은 float32 균등 평균이고, 하나라도 `None`이거나 목록이 비면 `None`(라운드 폐기)이다. 결과는 비보호 FL 시뮬레이션이다(D0020).
- `npz_payload.py`: npz 길이·항목·shape·dtype·유한값 검증.
- `protected_round.py`: `ProtectedRound`, D0026의 보호 라운드(HTTP와 분리). `FL_MODE=protected`의 `Coordinator`가 이것으로 라운드를 열며, clip은 `2 × local_steps × learning_rate`(`secure_mask.clip_for`)다. 검사는 `gate g4`.
  - 고정 cohort(3명 이상, D0029)의 `protected_key.v1`을 모아 `protected_peers.v1`을 한 번 공개한다. 같은 키 재전송은 멱등, 다른 키·다른 판매자와 같은 키는 `DUPLICATE_ROUND_SUBMIT`이다. peers를 공개한 뒤에는 합을 낸 뒤라도 공개한 키와 같은 키에만 같은 peers를 돌려주고, 다른 키는 `DUPLICATE_ROUND_SUBMIT`이다. 라운드는 키를 다시 모으는 상태로 돌아가지 않는다. cohort는 열 때 정해지며, 바뀌는 경우는 아래 키 단계 제외(D0035) 하나뿐이다.
  - `protected_submission.v1`은 peers_hash(`MANIFEST_MISMATCH`)·round(`NOT_FOUND`)·길이와 SHA-256(`SCHEMA_INVALID`)을 확인한다. peers 공개 전 제출은 `ILLEGAL_STATE_TRANSITION`이다.
  - 전원이 제출했을 때만 Z_2^32에서 합해 평균 delta와 지표 합계를 낸다. 지표 평균은 그 지표를 낸 판매자가 3곳 이상일 때만 내고(D0032), 아니면 null로 두고 유효 수만 남긴다(한 곳이면 그 판매자의 값이 그대로 드러나므로). 일부의 합은 만들지 않는다. deadline이 지나면 폐기하고 마지막 모델을 유지한다. 합이나 폐기 뒤에는 마스크 벡터와 키를 버린다.
  - 재요청(D0035, `RoundSettings.resend_seconds` = T, 기본 없음): 각 단계(키, 그리고 peers 공개 뒤의 마스크 벡터)는 시작 뒤 T를 기다리고, 그때까지 내지 않은 판매자에게 T 간격으로 세 번 더 요청한다(`resends()`, 0~3). coordinator가 먼저 연락하지는 않는다. 판매자가 질의할 때 그 라운드가 아직 열려 있는 것이 요청이고, 판매자는 같은 키나 저장해 둔 마스크 바이트를 그대로 다시 보낸다. 시도 횟수는 메모리에만 있다. 4T가 지나도 키가 없는 판매자는 cohort에서 빼고 남은 키(3명 이상)로 peers를 공개한다. 아직 마스크가 없으므로 키를 다시 만들지 않는다. 빠진 판매자의 키·제출은 `FORBIDDEN`, 라운드 질의는 204다. 남은 키가 3명 미만이면 폐기한다. 마스크 단계에서 4T가 지나면 빠진 판매자와의 쌍 마스크가 상쇄되지 않으므로 폐기한다. T가 없으면 deadline만 단계를 끝내며, deadline은 T가 있어도 라운드 전체의 상한이다. 단계의 4T는 지난 직후의 첫 판단(판매자의 질의, 또는 `AutoCohort`의 step, 기본 5초 간격) 때 처리하고, 키 단계에서 빠진 판매자가 있으면 마스크 단계의 시작도 그때다. 그래서 deadline이 8T이면 마스크 단계는 min(peers 공개 + 4T, deadline)에 끝나며, 4T보다 약 step 간격(몇 초)만큼 짧다(세 번째 재요청 구간이 그만큼 짧아진다). ledger의 cohort 크기는 라운드가 끝날 때 남은 인원으로 고쳐 쓴다(판매자 ID 없음).
  - cohort 크기와 clip이 `N × rint(clip × 2^20) > 2^31 − 1`이거나, clip이 round_config의 `2 × local_steps × learning_rate`와 다르면 라운드를 열지 않는다(`SCHEMA_INVALID`, `/clip`).
- `scheduler.py`: `AutoCohort`, D0029의 자동 cohort. `/rounds/current`를 부른 판매자를 `Coordinator`가 메모리에만 출석으로 적고(디스크·ledger·로그에 판매자 ID 없음), 첫 출석 뒤 `join_seconds`(기본 60초)가 지나면 그때 출석한 판매자 전부로 라운드를 연다. 3명 미만이면 열지 않고(`short:N`) 모집을 이어 가다 3명이 되면 연다. 최근 `presence_seconds`(기본 10초) 안에 부른 판매자만 출석이다. 그래서 판매자 FL client의 질의 간격(`poll_seconds`, 시연 기본 2초)은 이보다 여러 배 짧아야 한다(5회를 놓치면 빠진다). `presence_seconds`는 환경변수로 바꿀 수 없다. 합을 낸 base는 다시 열지 않고(D0026), 라운드가 끝난 뒤 `gap_seconds`(기본 60초) 동안은 새로 모집하지 않는다. 빠진 판매자가 있어 폐기된 라운드(마스크 단계의 4T, 또는 deadline)는, 그 라운드가 도달한 단계(키, peers 공개 뒤에는 마스크 벡터)를 낸 판매자가 3명 이상이면 그 판매자들로 같은 base에서 새 round_id·새 키의 라운드를 바로 한 번 연다(D0035, base마다 한 번, `retried:N`). 판매자는 새 round_id의 seed로 다시 학습한다. 키 단계가 deadline으로 끝난 경우(T가 없거나, deadline이 키 단계의 4T보다 먼저 올 때)도 키를 낸 판매자가 3명 이상이면 같은 규칙으로 바로 한 번 연다. D0035는 마스크 단계만 적지만, 이때는 아직 마스크가 없어 앞 라운드가 드러낸 것이 없다. 3명 미만이거나 그 base가 이미 한 번 다시 열렸으면 바로 열지 않는다(`dropped:N`). 다시 연 라운드는 ledger에 판매자 ID 없이 `reopen: true`로 적으므로, coordinator를 다시 시작해도 그 base는 다시 바로 열리지 않는다. 그 base는 합을 내지 않았으므로 `gap_seconds` 뒤에는 출석한 판매자로 보통 라운드를 연다. 폐기된 라운드는 마스크 벡터를 지우고 늦은 제출을 `ROUND_DISCARDED`로 거부한다. `step()`은 판단 한 번이며 판매자 ID 없이 개수만 담은 결과를 돌려준다.
- `ModelRegistry(root)`: variant 하나의 `REGISTRY_DIR`에 release를 둔다.
  - `<root>/<model_version>/`에 `weights.npz`·`manifest.json`·`release.json`·`provenance.json`을 쓴다.
  - 임시 디렉터리에서 이름을 바꿔 넣은 뒤 `<root>/latest`를 마지막에 바꾼다.
  - 기동할 때 모든 release를 다시 검증하며, 하나라도 틀리면 `RegistryCorrupt`로 기동을 거부한다.
  - `provenance.json`은 학습된 release·random init·FL 라운드를 구분하는 로컬 운영 기록이며 서빙하지 않는다.
- `service.Coordinator`: variant 하나의 상태다.
  - 운영자가 `open_round(cohort, RoundSettings(...))`로 라운드를 열며 cohort는 그때 고정된다. 열린 라운드는 한 번에 하나다.
  - 라운드는 운영자가 같은 프로세스 안에서 연다(`app.state.coordinator`). 합성 시연에서는 `commerce.deploy.fl_demo`가 고정 라운드 수만큼 연다(D0025). 판매자 쪽 참여는 C의 FL client가 시작하고 B는 스스로 학습하지 않는다([모델 경계](../../../docs/design/model.md) §5). 자동 스케줄러는 첫 범위 밖이다.
  - `RoundLedger`는 `ROUND_STATE_DIR`에 라운드마다 상태·기준 모델(보호 라운드는 그 가중치 내용의 SHA-256도)·deadline·cohort 크기·seed·결과 모델만 쓴다. delta·지표·비밀·참여자 ID는 쓰지 않는다.
  - 보호 모드에서는 한 실행에서 같은 base로 합을 낸 보호 라운드가 이미 있으면 새 보호 라운드를 열지 않는다(`ILLEGAL_STATE_TRANSITION`, `/model_version`). 같은 base에서 cohort가 한 곳만 다른 두 합이 나오면 그 차이로 한 판매자의 delta가 드러나기 때문이다. base는 이름이나 npz 파일 바이트가 아니라 가중치 내용(텐서 이름 순으로 이름·shape·float32 값)의 SHA-256으로 비교하므로, 같은 가중치를 다른 이름이나 다른 텐서 순서로 다시 들여와도 막힌다. 폐기된 라운드는 아무것도 공개하지 않았으므로 같은 base로 다시 열 수 있다. release를 공개한 직후 원장에 aggregated를 쓰기 전에 멈췄으면, 재시작 때 registry의 provenance(`round_id`)를 보고 그 라운드를 aggregated로 되돌린다.
  - 재시작하면 열려 있던 라운드를 `discarded`로 기록하고 그 round_id는 다시 쓰지 않는다.
  - `ROUND_STATE_DIR` 하나가 한 실행이다. 첫 라운드의 `seed`를 그 뒤 모든 라운드가 쓰며, 다른 seed로 열면 `ILLEGAL_STATE_TRANSITION`(`/seed`)이다. 재시작해도 같다. B는 판매자의 검증 고객을 이 seed로 고르므로([모델 경계](../../../docs/design/model.md) §6), seed가 바뀌면 검증 고객이 학습으로 넘어간다. seed를 바꾸려면 새 `ROUND_STATE_DIR`와 새 `REGISTRY_DIR`로 새 실행을 시작하고, 기준 release를 `import_release`로 다시 넣는다. 원장만 새로 하고 registry를 그대로 두면 옛 seed로 학습한 모델에서 새 seed 라운드가 시작돼, 새 검증 고객이 이미 학습에 쓰인 셈이 되고 B의 검증 손실이 낙관적으로 나온다.
- `auth.py`: 판매자 토큰 `<seller_id>.<secret>`. `AUTH_FILE`(파일)에는 scrypt 해시만 둔다. POSIX에서는 파일을 소유자만 읽게(0600) 쓰고, Windows에서는 이 권한이 적용되지 않으므로 운영자만 읽는 폴더(예: 운영자 사용자 프로필 아래)에 둔다. 중앙 등록 파일(D0033)도 같다.
  - 발급과 교체: `python -m commerce.services.fl_coordinator.auth issue --auth-file <AUTH_FILE> --seller <id>`. 토큰은 그때 한 번만 출력된다. 폐기는 `revoke`다.
  - variant마다 별도 파일을 쓴다.
  - 중앙 공개 목록의 판매자 등록 파일도 같은 형식이다(D0033). 중앙 전용 파일을 따로 두고, 운영자가 `issue --home-url <주소>`로 토큰과 홈 링크를 함께 등록하거나 `link --home-url <주소>`로 링크만 바꾼다. 링크는 http(s) 주소만 받고 계정 정보·조각(#)이 있으면 거부한다. 토큰을 교체해도 링크는 남는다. 중앙 앱은 `SellerAuth(파일)`의 `seller_for`로 업로드한 판매자를, `home_url`·`home_urls`로 링크를 읽는다.
- `import_release.py`: 초기 release를 업로드 API 없이 coordinator 호스트에서 넣는다.
  - `python -m commerce.services.fl_coordinator.import_release --registry <REGISTRY_DIR> --manifest <json> --weights <npz> --model-version <id> --kind trained|random_init`.
  - B의 불변 architecture config 등록값과의 대조는 그 등록부가 생긴 뒤 추가한다.

## 라운드 경로

불변식은 [인터페이스](../../../docs/design/interfaces.md) §6·8에 있다. `/healthz`를 뺀 모든 경로는 판매자 Bearer 토큰이 필요하다. seller는 토큰에서 읽고 본문의 seller와 대조한다.

| 메서드·경로 | 입력 | 성공 응답 |
| --- | --- | --- |
| GET /rounds/current | 인증 | 200 round_config, 이 판매자가 든 열린 라운드가 없으면 204 |
| GET /models/latest | 인증 | 200 model_release, 미등록이면 404 |
| GET /models/{model_version}/manifest | 인증 | 200 shared_model_manifest |
| GET /models/{model_version}/weights | 인증 | 200 npz (`application/octet-stream`) |
| POST /rounds/{round_id}/keys | 보호만. protected_key.v1 (1 MiB 이하) | 전원의 키가 모였으면 200 protected_peers, 아니면 202 빈 본문 |
| GET /rounds/{round_id}/peers | 보호만. 인증 | 200 protected_peers, 키가 덜 모였으면 204 |
| POST /rounds/{round_id}/submissions | 합성: round_submission, 보호: protected_submission (1 MiB 이하) | 201 빈 본문, Location은 아래 PUT 경로 |
| PUT /rounds/{round_id}/submissions/delta | 합성: npz, 보호: 마스크한 uint32 벡터 (8 MiB 이하) | 202 round_submit_ack |
| GET /rounds/{round_id}/result | 인증 | 200 round_submit_ack |

- ack는 accepted_on_time / aggregated_on_time / dropped_incomplete / round_discarded만 쓴다. POST 단계에서는 집계하지 않는다.
- 같은 바이트의 재시도는 같은 ack를 돌려주고, 다른 바이트는 409 `DUPLICATE_ROUND_SUBMIT`이다.
- 오류 본문은 `contract_error.v1`이며 코드 외의 입력·식별자를 담지 않는다.
  - 403 `FORBIDDEN`(cohort 밖, 다른 seller의 본문)
  - 404 `NOT_FOUND`(없는 모델·라운드·경로)
  - 422 검증 오류
  - 409 상태·중복·manifest 충돌·폐기된 라운드
- 재시작 전 라운드의 결과 조회는 409 `ROUND_DISCARDED`다. 보호 라운드가 deadline에 폐기된 뒤의 키·peers·제출도 같다.
- 보호 라운드의 순서는 키 → peers → 마스크 벡터다. peers 공개 전 제출은 409 `ILLEGAL_STATE_TRANSITION`이다. 전원이 제출하기 전에는 합을 계산하지 않으며 부분합을 어디에도 내지 않는다.
- PUT 전에 POST가 없으면 409 `ILLEGAL_STATE_TRANSITION`이다.
- 전송 한도는 수신 중 누적 바이트에 적용한다.
- 토큰이 없거나 틀리면 401과 `WWW-Authenticate: Bearer`에 `contract_error.v1` `UNAUTHENTICATED` 본문을 보낸다(D0031). 토큰은 본문에 넣지 않는다.
- **임시 처리:** 크기 초과는 413에 `SCHEMA_INVALID` 본문을 쓴다. v1 enum에 크기 초과 코드가 없어 가장 가까운 코드를 골랐다.

## 환경변수

`gate docs`가 첫 줄을 이 서비스 디렉터리의 코드 전체와 대조한다. 코드에서 새 값을 읽으면 같은 PR에서 이 줄을 고친다.

- 현재 코드가 읽는 값: `REGISTRY_DIR`, `AUTH_FILE`, `ROUND_STATE_DIR`, `FL_MODE`, `FL_MODEL_VARIANT`, `FL_AUTO_COHORT`, `FL_AUTO_STEP_SECONDS`, `FL_AUTO_JOIN_SECONDS`, `FL_AUTO_GAP_SECONDS`, `FL_AUTO_DEADLINE_SECONDS`, `FL_AUTO_COHORT_FROM`, `FL_AUTO_RESEND_SECONDS`
- `REGISTRY_DIR`·`ROUND_STATE_DIR`는 디렉터리, `AUTH_FILE`은 파일이다. 셋은 함께 주며, variant마다 따로 둔다([작업 규칙](../../../docs/team/working-agreement.md) §3).
- `FL_AUTO_COHORT`(선택, `true`/`false`, 기본 `false`): `true`면 앱이 떠 있는 동안 `AutoCohort.step()`을 `FL_AUTO_STEP_SECONDS`(기본 5)초마다 불러 출석한 판매자로 보호 라운드를 연다(D0029). `FL_MODE=protected`에서만 켤 수 있다. 결과가 바뀔 때만 개수만 담은 한 줄을 로그에 남긴다. `FL_AUTO_JOIN_SECONDS`(기본 60)는 첫 출석 뒤 모집 시간, `FL_AUTO_GAP_SECONDS`(기본 60)는 라운드가 끝난 뒤 다음 모집까지의 간격이다. cohort는 모집 시간이 끝나는 순간 접속해 있는(최근 10초 안에 물은) 매장이고, 접속한 매장이 하나도 없으면 모집 시간은 처음부터 다시 시작한다. 그래서 모집 시간을 길게 두면 여는 시각이 다른 매장도 같은 라운드에 들어가지만, 그 매장들의 앱이 모집이 끝날 때 켜져 있어야 한다.
- `FL_AUTO_DEADLINE_SECONDS`(선택, 양의 정수 초, 없으면 라운드 기본 600초): 자동 cohort 라운드의 deadline. cohort가 정해진 뒤 사라진 매장을 언제 포기하고 라운드를 폐기할지다. 정상이면 학습은 매장당 10초 안쪽이라(model-lab.md §5) 그보다 훨씬 먼저 끝난다. 폐기돼도 각 매장은 마감 저장한 데이터를 다음 라운드에 다시 보낸다(D0029).
- `FL_AUTO_RESEND_SECONDS`(선택, 양의 정수 초, 기본 없음): 자동 cohort 보호 라운드의 재요청 간격 T(D0035). 주면 각 단계가 최대 4T이고, `FL_AUTO_DEADLINE_SECONDS`가 없을 때 deadline은 두 단계를 합친 8T다. `FL_AUTO_DEADLINE_SECONDS`를 함께 주면 그 값이 바깥 상한이다. 없으면 지금처럼 deadline만 라운드를 끝낸다. 0·음수·소수·inf·nan·문자는 기동을 거부한다.
- `FL_AUTO_COHORT_FROM`(선택, `present`/`window`, 기본 `present`): `window`면 cohort가 모집 시간 안에 한 번이라도 물은 매장 전부이고, 접속한 매장이 없어도 모집 시간이 다시 시작하지 않는다(D0034). 모집이 끝날 때 켜져 있지 않아도 되며, 그 매장은 다음에 켜졌을 때 라운드를 받는다. 대신 모집 시간 안에 왔다가 끝내 돌아오지 않는 매장이 있으면 그 라운드는 deadline에 폐기된다(데이터는 다음 라운드로).
- **영업용 설정(OQ11, B 의견, D0034).** 시연·리허설은 기본값(모집 60초, deadline 600초, `present`)을 쓴다. 실제 영업은 하루 단위다. 매장은 POS 마감 때 학습할 데이터의 위치만 고정하고(`close_snapshot`, D0029), 학습은 라운드가 열린 뒤 판매자 jobs 슬롯에서 수 초 돈다(model-lab.md §5). 모집 시간이 하루면 그 학습이 다른 매장의 영업 시간과 겹칠 수 있다. `close_snapshot` 매장은 마감한 뒤 다시 열 때만 출석하므로, 모집 시간은 첫 매장이 출석한 때부터 하루가 흐르고 라운드는 대략 1~2일에 한 번 열린다. `FL_AUTO_COHORT_FROM=window`, 모집 시간 하루(`FL_AUTO_JOIN_SECONDS=86400`), 재요청 간격은 1시간(`FL_AUTO_RESEND_SECONDS=3600`, D0035)으로 둔다. 그러면 한 단계는 최대 4시간이고 돌아오지 않는 매장은 그 뒤 빠지며, deadline은 따로 주지 않으면 8시간이다. `window`이므로 낮 매장과 밤 매장의 앱이 동시에 켜져 있지 않아도 같은 라운드에 모인다. 매장 앱은 `close_snapshot`의 `state_dir`에 그 라운드 키를 두므로(D0034) 라운드 도중 꺼졌다 켜져도 같은 키나 저장한 마스크 바이트로 이어서 낸다. 기본 `present`로 하루 단위를 쓰면 cohort는 모집이 끝나는 순간 켜져 있는 매장뿐이고, 밤에 모든 앱이 꺼지면 모집 시간이 매번 다시 시작해 라운드가 열리지 않는다.
- `FL_MODEL_VARIANT`(선택): 주면 기동할 때 registry의 최신 release가 그 variant의 architecture_version과 task_kind(D0024·D0039: text_only 1·next_purchase, text_relation 2·next_purchase, kiosk_cart 3·add_to_cart)인지 확인하고, 아니면 기동을 거부한다. `import_release --variant`도 같은 확인을 한다. manifest는 schema_version에 따라 `shared_model_manifest.v1`·`v2`로 검증하고, kiosk_cart(모델 G)는 v2만 된다. 판매자 runtime은 kiosk_cart에 연결되어 있다(OQ24, !113). 라운드를 돌리려면 registry에 v3 release가 있어야 한다. v3 release는 Git에 없다(D0028 수정).
