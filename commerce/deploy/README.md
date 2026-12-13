# 로컬 실행 · C

`python -m commerce.deploy.run_local --check`로 프로세스 계획을 확인한다.
`python -m commerce.deploy.run_local --smoke --merchants 2`는 중앙·coordinator·판매자 둘의 health를 확인한 뒤 종료한다.
`--smoke`를 빼면 Ctrl+C까지 유지한다. 포트는 8000, 8200, 8101부터이며 loopback에만 바인딩한다. 실행은 프로젝트 루트·개발 가상환경 기준이다.

FL는 항상 비활성이다. 판매자는 `commerce/deploy/var/merchant_<i>/`(Git 제외)에 주문 DB(`orders.sqlite`)와 B 원장(`features.sqlite`)을 만들고, 모델 파일은 만들지 않는다. smoke는 각 `/healthz`가 200이고 `service`가 맞으며 `ready`가 bool인지만 본다. 지금 판매자는 앱이 판매자 상태를 만든 뒤 `ready=true`이고, 중앙(아직 scaffold)과 coordinator(registry 없이 기동)는 `ready=false`다. 값이 바뀌어도 smoke가 깨지지 않게 고정하지 않는다.
coordinator는 `REGISTRY_DIR`·`AUTH_FILE`·`ROUND_STATE_DIR` 없이 기동하므로 health만 제공한다. run_local은 FL을 켜지 않는다.

합성 FL 시연은 `python -m commerce.deploy.fl_demo`만 켠다([결정](../../docs/design/decisions.md) D0025).
- 새 시연 폴더(`commerce/deploy/var/fl_demo/<시각>/`, 같은 초에 시작한 실행이 또 있으면 `<시각>-2`)에 B의 g3 시나리오로 판매자 4곳을 만들고, 판매자마다 생성한 입력의 내용 해시를 확인 파일로 남긴다.
- coordinator(8250)는 이 프로세스에서, A의 중앙 앱(8249)과 판매자 앱(8151~)은 별도 프로세스에서 띄우고 `--rounds`만큼 라운드를 연다. 포트는 `--port-base P`(기본 8150)에서 판매자 P+i, 중앙 앱 P+99, coordinator P+100으로 정해지므로, 리허설 두 개를 함께 돌릴 때는 한쪽에 `--port-base 9150`처럼 100 이상 떨어진 값을 준다. 네 번째 판매자는 cohort 밖이라 새 base만 설치한다.
- 기본은 CI 크기 모델이라 인코더가 필요 없다. 실제 모델은 `--encoder-dir`·`--release-dir`을 준다. `--keep`이면 끝난 뒤에도 판매자 앱을 유지한다.
- `--tamper <판매자>`는 확인 파일을 쓴 뒤 생성기 밖 구매를 한 건 넣는다. 그 판매자는 제출하지 않고 라운드는 폐기된다(OQ17 보호의 시연).
- B runtime의 `snapshot_digest`(!83)로 입력을 확인한다. runtime에 그 메서드가 없으면 준비 단계에서 멈춘다.
- 판매자 앱의 출력은 `<시연 폴더>/<판매자>/merchant.log`에, 중앙 앱의 출력은 `<시연 폴더>/central/central.log`에 남는다.
- `--mode protected`는 같은 흐름을 D0026 보호 라운드로 돈다. 보호 라운드는 3곳 이상이면 열리지만(D0029), 전송 실패 뒤 재시도를 받을 수 있는 5곳으로 시연하려고 같은 생성기로 판매자 2곳(`g3-seller-d`·`g3-seller-e`)을 더 만들어 cohort 5곳 + cohort 밖 1곳이 된다. coordinator는 마스크 벡터의 합만 보고, release의 `provenance.json`에 `"mode":"protected"`가 남는다. 확인 파일은 그대로 필요하다(실데이터 보호 라운드는 G4의 마지막 단계). 이 모드는 D0025 수정(2026-10-17)으로 허용한다.

### 키오스크 모델 G로 시연

`python -m commerce.deploy.fl_demo --variant kiosk_cart --encoder-dir <인코더 폴더> --release-dir commerce/models/releases/dhrd-se-g-fit76-s0 --mode protected --rounds 2 --rehearse`

- 서비스 기본 모델인 G(`kiosk_cart`, D0038·D0039)로 라운드와 리허설을 돈다. CI 크기 모델에는 G가 없어 `--encoder-dir`이 꼭 필요하다. `--release-dir`을 빼면 base-0은 random init이다.
- G는 구매자가 아니라 장바구니로 추천하므로 R5·R6만 다르게 본다. R5는 POS 포장 주문에 메뉴를 하나 담았을 때 최신 FL base의 G 추천이 나오는지, R6은 사장님 '오늘' 화면에 추천 모델이 "돌아가는 중"이고 최신 base 버전이 보이는지다. R3의 구매자 홈은 이전 화면이라 인기순으로 나온다.
- 측정(2026-12-13, Windows 11, `--rounds 2 --deadline 120`, 합성 입력): 평문 9/9(160초), 보호 cohort 5곳 9/9(171초), 보호 `--platform-stores 4` 9/9(218초).

### A 플랫폼 데이터셋으로 시연

`python -m commerce.deploy.fl_demo --rounds 2 --rehearse --platform-stores 6`

- A의 `platform_dataset`(#49)으로 판매자 `merchant-1`~`merchant-N`을 채운다. A 코드가 각 판매자의 `orders.sqlite`에 계정·상품·주문을 쓰고, A의 outbox 전달로 B 원장에 넣는다. 그래서 A 화면에 보이는 가게가 그대로 학습한다.
- 앞의 N−1곳이 cohort이고, 마지막 가게(6곳이면 반찬가게)는 설치 전용이다. A가 신규 판매자 사례로 만든 가게다.
- 확인 파일은 A 생성기만 빈 임시 DB에 한 번 더 돌려 export한 내용의 해시다(generator `commerce.services.merchant_api.platform_dataset`). 매장의 B 원장이 그와 다르면 확인 파일을 쓰지 않고 멈춘다. A 생성기는 끝 시각과 주문 ID를 고정하므로 어느 PC에서 만들어도 같다.
- 리허설은 마지막 가게에서 A의 시연 계정(`master`)으로 로그인·주문하고, 판매자 화면은 `owner-1`로 본다. 확인 항목 R1~R9는 아래와 같다.
- N은 4~6이다. 마지막 가게를 빼면 cohort가 3곳 이상이어야 라운드가 열린다(평문은 `MIN_SYNTHETIC_CLIENTS`, 보호는 D0029). 보호 모드의 빠른 재시도(5곳 이상이 보냈을 때)는 cohort가 5곳인 6에서만 시연된다. 4·5면 전송 실패 뒤 보통 라운드로 다시 열린다.
- 이 경로는 A의 `platform_dataset`(!49)이 있어야 돈다. 없으면 시작할 때 그렇게 알리고 멈춘다.
- 측정(2026-10-18, Windows 11, A의 `commerce/a/rehearsal` f097ce23을 임시로 합침, CI 크기 모델, `--rounds 2 --deadline 60`): `--mode protected --platform-stores 4` 9/9(약 3분), 평문 `--platform-stores 6` 9/9(약 3분 30초). 2026-10-13에는 실제 모델(MiniLM, `ic100-R_lm-r500` base)로도 9/9였다.

### 전체 기능 리허설

`python -m commerce.deploy.fl_demo --rounds 2 --rehearse`

R7은 일부러 폐기되는 라운드라 라운드 마감(`--deadline`, 기본 300초)을 끝까지 기다린다. 그래서 리허설은 마감보다 조금 더 걸린다. 빨리 확인하려면 `--deadline 60`을 준다(CI 크기 모델 기준, 2026-10-17 이 PC에서 평문 약 112초·보호 약 124초. 실제 모델은 한 라운드가 60초를 넘을 수 있어 기본값을 쓴다).

- **판매자 구성:**
  - cohort 3곳은 위와 같이 B 시나리오로 채운다.
  - cohort 밖 네 번째 판매자("가게")는 A의 데모 seed(`seed_demo_data --bulk 20`)로 A 경로를 통해 채운다. 판매자 계정 `owner-1`, 고객 계정, 상품, 지난 주문이 생기고, A 앱이 기동하면서 그 outbox를 B로 보낸다.
  - 가게는 설치 전용(`install_only`)이라 새 base만 받는다.
- **라운드 뒤 HTTP로 확인하는 것** (모두 PASS면 `REHEARSAL OK`):

  | # | 확인 |
  | --- | --- |
  | R1 | 가게가 최신 FL base로 서빙한다 |
  | R2 | 고객(`cust-eunji`)이 로그인한다 |
  | R3 | 주문 전 구매자 홈이 응답한다. 이 고객은 B에 구매 이력이 없어 "첫 방문 고객" 대체 추천이 나온다 |
  | R4 | A의 JSON 경로로 주문 → 수락 → 완료되고, B가 반영한다 |
  | R5 | 주문 뒤 구매자 홈에 모델 추천(FL base)이 나온다 |
  | R6 | 판매자 비교 화면에 T-G·R-G·T-P·R-P가 나온다 |
  | R7 | cohort 판매자에 A 경로로 상품을 하나 등록하면 확인 파일과 내용이 달라져 그 판매자가 제출하지 않고, 다음 라운드는 폐기된다. 나머지 두 판매자는 제출했다가 `round_discarded`를 받고, 상품을 등록한 판매자의 결과는 없다(NOT_FOUND). `--mode protected`에서는 키 단계에서 멈추므로 그 판매자만 키를 보내지 않았는지 본다. 그 판매자의 `merchant.log`에만 입력 확인 거부 경고가 있어야 한다. 마감만 지나 폐기된 라운드나 멈춘 판매자와 이렇게 구별한다 |
  | R8 | 어느 판매자 앱의 `merchant.log`에도, coordinator의 `fl/<variant>/coordinator.log`에도, A 중앙 앱의 `central/central.log`에도 처리되지 않은 예외(Traceback)가 없다. R5는 홈을 다시 불러오므로 중간의 500을 놓칠 수 있어 따로 본다 |
  | R9 | 중앙 쪽이 쓴 파일 어디에도 판매자 원장의 고객·주문(basket)·purchase_event ID와 토큰 비밀이 없다. 판매자 폴더를 뺀 시연 폴더 전체를 본다: coordinator의 registry·라운드 원장·인증 파일·요청 로그(`fl/<variant>/coordinator.log`), A의 중앙 앱 로그(`central/central.log`), 두 쪽의 임시 폴더(`fl/tmp`·`central/tmp`). 판매자 앱의 임시 파일은 각 판매자 폴더(`<seller>/tmp`)에 둔다. 상품 ID는 공개 정보라 보지 않는다 |

- 사람이 직접 보려면 `--keep`을 붙이고 `http://127.0.0.1:8154/buyer/g3-seller-new/`(고객), `http://127.0.0.1:8154/seller/g3-seller-new/compare`(판매자)를 연다. fl_demo는 seed 출력을 버리므로 계정은 A의 `commerce/services/merchant_api/seed_demo_data.py`를 본다(판매자 `_SELLER_ACCOUNT`, 고객 `cust-eunji` 등은 `_DEMO_PASSWORD`).
- **실제 모델:** 인코더를 B가 고정한 revision으로 받은 뒤 `--encoder-dir <…/paraphrase-multilingual-MiniLM-L12-v2/e8f8c21…>`를 준다. 받는 방법은 `python -m commerce.evaluation.encoder_probe --download --only minilm-l12`이다. 학습된 release가 있으면 `--release-dir`, 없으면 base-0은 random init이다.
- **측정** (2026-10-07, Windows 11·16 GB·Python 3.11.4, base-0 random init, B의 `snapshot_digest`는 !83 이전의 제안 구현을 임시로 넣어 실행):
  - CI 크기 모델: 2라운드와 리허설 7/7 통과, 약 54초.
  - 실제 모델(MiniLM, R_lm): 1라운드 63초, 2라운드 71초, 리허설 7/7 통과.
  - 실제 모델 10라운드: 10라운드 모두 집계, 리허설 7/7, 152초, 판매자 로그 오류 0건.
    - 5초마다 잰 메모리에서 라운드를 거듭해도 cohort 판매자는 약 360~370 MB로 일정해, 누수 징후는 없었다.
    - 판매자 a(R7에서 상품 등록 뒤 재계산)와 가게(화면·비교 계산)는 그 단계에서 약 980·790 MB까지 늘었다.
    - 시스템 여유 메모리는 최저 0.25 GB까지 내려갔다. 메모리가 모자라면 Windows가 작업 메모리를 줄이므로 위 수치는 실제보다 작을 수 있다.
  - 판매자 4곳이 각자 인코더를 올리므로 여유 메모리가 약 5 GB 필요하다. 더 큰 판매자는 더 쓴다. B 측정(#54, Instacart 판매자 한 곳: 상품 3,833개·구매 1,856건)에서 판매자 프로세스 하나의 최대 메모리는 1,820 MB였으니, 그런 판매자 4곳이면 약 8 GB를 잡는다. 여유가 1.1 GB이던 첫 실행에서는 R4의 주문 완료가 한 번 500으로 실패했고(187초), 원인은 확인하지 못했다. 이후 merchant.log를 남기며 두 번 다시 돌렸을 때는 재현되지 않았다.

`python -m commerce.deploy.run_local --check-hosts --merchants N`은 `central.localhost`·`coordinator.localhost`·`merchant-i.localhost`가 OS 해석에서 loopback만 가리키는지 확인한다.
- 실패하면 hosts 파일에 넣을 `127.0.0.1 <이름>` 줄을 출력하고 종료 코드 1로 끝난다.
- 브라우저는 `*.localhost`를 스스로 loopback으로 처리하지만, 판매자 서버가 coordinator를 부르는 것 같은 서버 쪽 호출은 OS 해석을 쓴다.
- 2026-10-02 Windows 11 개발 PC에서는 다섯 이름 모두 해석되지 않았다. 이 이름을 쓰는 연결 전에 각자 이 검사를 실행한다.

세션·화면을 추가하기 전 위 loopback 해석, host-only 쿠키·CSRF·토큰/DB 설정을 구현해야 한다. 포트만 다른 localhost를 고객 세션 분리로 사용하지 않는다. 현재 강제 종료 처리는 실학습 체크포인트 복구를 제공하지 않는다.
