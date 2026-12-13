# 판매자 앱 시연 순서 · A

## 0. 식당 POS 버전 시연 (지금 버전, 이 절만 보면 됨)

```powershell
# 0) 모델(처음 한 번, torch 환경): 인코더를 받아 가게마다 먼저 넣고(release가 인코더 해시를 요구한다), 그다음 Git에 있는 B의 release 둘을 설치 (N = 1..6)
python -m commerce.evaluation.encoder_probe --download --only minilm-l12 --cache-dir commerce\evaluation\cache\encoders
python -m commerce.packages.recommender.install --model-dir commerce\deploy\var\merchant_N\models --encoder-dir commerce\evaluation\cache\encoders\sentence-transformers__paraphrase-multilingual-MiniLM-L12-v2\e8f8c211226b894fcb81acc59f3b34ba3efd5f42
python -m commerce.packages.recommender.install --model-dir commerce\deploy\var\merchant_N\models --release-dir commerce\models\releases\ic100-R_lm-r1000 --variant text_relation
python -m commerce.packages.recommender.install --model-dir commerce\deploy\var\merchant_N\models --release-dir commerce\models\releases\ic100-T_lm-r1000 --variant text_only
# 1) 데이터: 식당 6곳, 지금 시각까지 (서버를 끈 상태, 가게 폴더의 orders.sqlite*·features.sqlite*를 지운 뒤. models/는 그대로)
.venv\Scripts\python.exe -m commerce.services.merchant_api.restaurant_dataset --stores 6 --now today
# 2) 서버: torch가 있는 환경에서 (가게당 약 10초, 가게마다 최대 --wait초(기본 180) 기다림)
python -m commerce.services.merchant_api.serve_demo --merchants 6
```

인코더 폴더 이름과 해시 검사는 [release README](../../models/releases/README.md) '설치'를 따른다. 인코더 없이 release만 설치하면 `install`이 "install the frozen encoder first"로 멈춘다.

| 가게 | 키오스크 (설정에서 켠 가게; 게이트웨이 목록의 링크는 `gateway.py`의 `KIOSK = {3, 4, 6}`에 고정) |
| --- | --- |
| 한라 분식 | http://127.0.0.1:8103/kiosk/merchant-3/ |
| 오름 카페 & 브런치 | http://127.0.0.1:8104/kiosk/merchant-4/ |
| 그린볼 샐러드 | http://127.0.0.1:8106/kiosk/merchant-6/ |

키오스크는 직원이 로그인한 브라우저에서 한 번 열면 그 브라우저에 키오스크 쿠키가 남아, 로그아웃해도 손님 화면으로 돈다. POS와 키오스크는 기기 그림 안에서 돌아간다: 오른쪽 위 "화면만 보기"(F 키)로 화면만 크게, "고객 화면"으로 뒷면, "소리 끄기/켜기"로 효과음. 카드 결제는 승인 버튼 뒤 리더기에 카드가 꽂히는 연출과 손님 화면 안내가 이어지고, "승인 거부 보기"를 켜면 실패 흐름을 보여 준다. 결제가 끝나면 프린터에서 영수증이 나오고 종이를 누르면 뜯어 크게 본다.

다른 PC에서 보려면 `--host 0.0.0.0`으로 띄우고 이 PC의 IPv4 주소(`ipconfig`)로 `http://<IP>:8101/...`에 들어간다. Windows 방화벽에서 python의 인바운드(TCP 8101-8106)를 허용해야 하고(관리자 PowerShell: `netsh advfirewall firewall add rule name="oioo-demo" dir=in action=allow protocol=TCP localport=8101-8106`), 학교·카페 Wi-Fi처럼 기기 사이 통신을 막는 망에서는 안 된다. 그때는 각자 PC에서 위 순서대로 띄우는 쪽이 빠르다.

링크 하나로 공유하려면 게이트웨이와 터널을 쓴다. 게이트웨이는 경로의 가게 번호(`/pos/merchant-3/…`)를 보고 8103으로 넘기는 작은 프록시라 주소 하나로 6곳이 다 열린다.

```powershell
python -m commerce.services.merchant_api.gateway --port 8100          # 한 주소: http://127.0.0.1:8100/ (로그인, /stores 가 가게 목록)
#   --merchants N (기본 6) --host (기본 127.0.0.1) --access-code CODE 또는 env GATEWAY_ACCESS_CODE
#   --require-access-code: 코드가 없으면 시작하지 않음 (공개 주소에 쓸 때)
winget install Cloudflare.cloudflared                                  # 처음 한 번
cloudflared tunnel --url http://127.0.0.1:8100                         # 찍히는 https://….trycloudflare.com 주소를 공유
```

터널은 이 PC가 켜져 있는 동안만 살고, 다시 켜면 주소가 바뀌며, 링크를 아는 사람은 누구나 들어온다. 그래서 공개 주소에는 접속 코드(`GATEWAY_ACCESS_CODE`, `--require-access-code`)를 걸고, 발표가 끝나면 코드를 바꾼다. 이 문서의 시연 계정 비밀번호는 시연 전용이다. 접속 코드 없이 열거나 외부에 오래 두는 서버에서는 비밀번호를 바꾼다.

학과 실습 서버에 상시로 올려 둔 판은 `server/` 스크립트 세 개로 돌린다. `run.sh`는 가게 6곳(`serve_demo`)과 게이트웨이(`--require-access-code`)를 tmux 세션 `oioo`에 띄우고, `~/oioo/env`에 `GATEWAY_ACCESS_CODE`가 없으면 시작하지 않는다(공개 주소에 코드 없이 열리지 않게). `update.sh`는 노트북이 보낸 git bundle로 코드를 갱신하고(`uv pip install`이 필요하다, 서버 venv는 Python 3.12) 재시작하며 `--fresh-data`면 데이터도 새로 만든다. `watchdog.sh`는 cron이 5분마다 돌려 게이트웨이가 답하지 않으면 `run.sh`로 다시 띄우고, 터널 주소를 `~/oioo/public_url`에 적는다. 저장소가 비공개라 서버는 GitLab에서 직접 받지 않고, 노트북에서 `git bundle create oioo.bundle commerce/a/rehearsal` → scp → `~/oioo/update.sh` 순으로 반영한다. 공개 주소는 서버 안의 cloudflared(tmux 창 `tunnel`)가 만들고, 재시작해도 그 창은 그대로 둔다.

화면 4분할 시연(회의 결정): 한식당 POS(8101), 분식 키오스크(8103), 카페 키오스크(8104)를 각각 한 칸에, 넷째 칸에 `http://127.0.0.1:8101/seller/merchant-1/fl/round`(라운드 개념 화면)를 띄운다.

| 가게 | POS | 사장님 화면 |
| --- | --- | --- |
| 오이네 한식당 | http://127.0.0.1:8101/pos/merchant-1/ | http://127.0.0.1:8101/seller/merchant-1/today |
| 돌담 흑돼지 | http://127.0.0.1:8102/pos/merchant-2/ | http://127.0.0.1:8102/seller/merchant-2/today |
| 한라 분식 | http://127.0.0.1:8103/pos/merchant-3/ | http://127.0.0.1:8103/seller/merchant-3/today |
| 오름 카페 & 브런치 | http://127.0.0.1:8104/pos/merchant-4/ | http://127.0.0.1:8104/seller/merchant-4/today |
| 바다향 중화요리 | http://127.0.0.1:8105/pos/merchant-5/ | http://127.0.0.1:8105/seller/merchant-5/today |
| 그린볼 샐러드 (신규, 학습 불참) | http://127.0.0.1:8106/pos/merchant-6/ | http://127.0.0.1:8106/seller/merchant-6/today |

로그인은 가게 번호대로 `owner-1`…`owner-6` / `demo-pass-1234`다(마스터 계정 없음). 게이트웨이(8100)의 `/`에서 로그인하면 그 계정의 가게로 바로 들어간다. 시연 흐름은 다음과 같다.
1. POS 테이블 → 메뉴 담기(오른쪽 위 'AI 같이 주문' 추천이 담은 메뉴에 따라 바뀜) → 주방 전송 → 결제(나눠 내기·현금 거스름돈) → 영수증. 적립 번호·회원·포인트는 없다(D0036, 2026-11-17 회의)
2. 사장님 화면 오늘·매출에 바로 반영
3. 메뉴 조합 → 주문 기록에서 센 "같이 나가는 메뉴"와 모델의 "AI가 권하는 조합"
4. 메뉴에 새 메뉴 등록 → POS·키오스크에 바로 올라감
5. 연합학습 → "이 PC에만 있는 것 / 밖으로 나가는 것", 학습 날 목록. POS 마감을 누르면 이 PC가 맞춤 학습을 시도하고 결과가 마감 화면과 여기에 남는다. 지금 모델은 같은 손님의 다음 방문으로 배우므로, 손님을 구분하지 않는 지금은 "학습할 예제가 없어 건너뜀"으로 나온다(장바구니로 배우는 모델 G가 연결되면 바뀐다. D0038은 정해졌고(!107 병합) runtime 연결은 B의 OQ24·!113이다)
5-1. 키오스크(분식·카페·샐러드) → 매장/포장 → 메뉴 담기(담을 때마다 '함께 고르면 좋은 메뉴' 추천) → 카드(적립·전화번호 단계 없음, D0036) → 주문 번호와 주문표 출력 → POS 주방 화면에 "키오스크" 표시로 들어옴
6. 테이블 배치 → 테이블 끌어 옮기기·추가·이름 바꾸기·번호 다시 매기기 → 저장 → POS 첫 화면에 바로 반영. 설정에서 후불/선불을 바꾸면 POS의 카운터 주문 버튼과 결제 버튼이 바뀐다.

가게마다 배치와 방식이 다르다: 한식(홀+방, 후불), 흑돼지(홀+테라스, 후불·이용 120분), 분식·샐러드(선불·호출 번호·바 좌석), 카페(1층·2층, 선불), 중식(홀+룸, 후불).

아래 1~9절은 이전 온라인 플랫폼 버전 기준이다(태그 `legacy-platform-20261013`).

중간발표에서 판매자 한 곳(`merchant-1`)의 구매자·판매자 화면과 추천 연결을 보여주는 순서다. 모든 명령은 저장소 루트에서 PowerShell로 실행한다. 데이터는 전부 합성이다([데이터](../../../docs/design/data.md) §6).

## 1. 준비 (한 번)

```powershell
.venv\Scripts\python.exe -m pip install -r commerce\requirements-lock.txt
```

- lock에 torch가 들어 있다(#17). Windows에서 경로 길이 260자 제한에 걸리면 짧은 경로의 가상환경을 쓴다.
- 실제 모델 추천에는 B의 설치물이 `MODEL_DIR` 아래 있어야 한다(작업 규칙 §3, #33에서 B가 안내): frozen 텍스트 인코더는 `{MODEL_DIR}/frozen_text/`, 공통 base는 `{MODEL_DIR}/base/{variant}/`. 시연용 첫 release는 B가 `release_bundle.py`로 만들어 두었고, C의 #29 `install_latest` 또는 `import_release`로 설치한다. 없으면 B는 자기 fallback(`popularity.local`)으로 답하고 화면은 "공유 모델 준비 전"을 표시한다.
- 모델이 있으면 상품을 처음 넣은 직후 B가 상품 텍스트 벡터를 백그라운드에서 계산한다(상품 수천 개면 약 26초, 34개면 금방). 그동안 온 추천 요청은 계산이 끝날 때까지 기다린다.

## 2. 데이터 만들기

서버를 끈 상태에서 실행한다. 이미 있으면 지우고 새로 만든다. **A의 `orders.sqlite`와 B의 `features.sqlite`는 한 판매자의 짝이라 함께 지운다**(interfaces.md §2 '재시작과 초기화'). 하나만 지우면 B에 같은 고객 이력이 두 벌 쌓이고 상품 전달이 거부된다(seed가 이 경우를 감지하고 멈춘다). 옛 원장으로 만든 개인화(`models/personal/`)도 지운다. 공통 base release(`models/base/`)와 인코더(`models/frozen_text/`)는 남긴다.

```powershell
Remove-Item commerce\deploy\var\merchant_1\orders.sqlite*, commerce\deploy\var\merchant_1\features.sqlite* -ErrorAction SilentlyContinue
Remove-Item commerce\deploy\var\merchant_1\models\personal -Recurse -ErrorAction SilentlyContinue
$env:MERCHANT_ID="merchant-1"; $env:FEATURE_DB_PATH="$PWD\commerce\deploy\var\merchant_1\features.sqlite"
.venv\Scripts\python.exe -m commerce.services.merchant_api.seed_demo_data --bulk 40
```

상품 34종, 고객 48명(취향 패턴 5종), 60일치 주문 약 280건, 쪽지·소식·공동구매·시세가 생긴다. 계정 비밀번호는 모두 `demo-pass-1234`, 판매자는 `owner-1`이다.

## 3. 서버 켜기

```powershell
$env:MERCHANT_ID="merchant-1"; $env:FEATURE_DB_PATH="$PWD\commerce\deploy\var\merchant_1\features.sqlite"
$env:MODEL_DIR="$PWD\commerce\deploy\var\merchant_1\models"; $env:MERCHANT_SECRET="아무-긴-문자열"
.venv\Scripts\python.exe -m uvicorn commerce.services.merchant_api.main:app --host 127.0.0.1 --port 8101
```

- 켜지자마자 밀린 상품·구매 기록이 뒤에서 B로 전달된다. 판매자 개요의 "추천 모델로 보낸 데이터"가 "모두 전달됨"이 되면 준비 끝이다(수 초).
- 여러 판매자·중앙·coordinator를 함께 띄우는 것은 C의 `commerce/deploy/run_local.py`가 한다. 이 문서는 판매자 하나만 띄운다.

## 4. 발표 흐름 (약 7분)

| 순서 | 화면 | 보여줄 것 |
| --- | --- | --- |
| 1 | 판매자 `http://127.0.0.1:8101/seller/merchant-1/signup` | 판매자 가입은 국세청 사업자등록 진위확인을 거친다(키 없으면 형식만 보는 mock임을 말한다) |
| 2 | 판매자 개요 (`owner-1`로 로그인) | **추천 모델 연결 상태**: "실제 모델로 추천 중"과 모델 버전, B로 전달된 구매 기록 수 |
| 3 | 구매자 `http://127.0.0.1:8101/buyer/merchant-1/` | "OO님을 위한 추천 상품". 실제 모델이면 고객마다 다르다. 패턴이 다른 고객으로 번갈아 로그인하면 차이가 잘 보인다: `bulk-cust-001`(아침 장보기) · `bulk-cust-002`(수산물) · `bulk-cust-003`(커피) · `bulk-cust-004`(과일·채소) · `bulk-cust-005`(고기 집밥) |
| 4 | 상품 상세 → 장바구니 → 주문 | 시세 그래프, 장바구니 여러 상품을 주문 1건으로, 폰 폭에서는 하단 고정 주문 바 |
| 5 | 판매자 주문 관리 | 수락 → 완료 → "모델에 반영됨" (완료된 주문만 B로 간다) |
| 6 | 터미널에서 시뮬레이터 | 아래 명령. 주문이 실시간으로 쌓이고 개요의 숫자가 늘어난다 |
| 7 | 판매자 모델 비교 | 한 고객에 대해 T-G·R-G·T-P·R-P 네 칸. 개인화가 아직이면 칸마다 이유가 보인다(P칸을 G로 채우지 않는다) |
| 8 | (여유 있으면) 공동구매·쪽지·소식 | 부가 기능 |

```powershell
.venv\Scripts\python.exe -m commerce.services.merchant_api.simulate_activity --base http://127.0.0.1:8101 --seller merchant-1 --interval 3
```

## 5. B의 #31이 머지된 날 확인할 것 (g2)

1. 1~3 그대로 실행 → 판매자 개요가 "실제 모델로 추천 중"인지. "연결됨 · 모델 준비 중"이면 B 설치물(release)이 `MODEL_DIR`에 없는 것이다.
2. 구매자 홈 배지가 사라졌는지(실제 모델 순위면 배지가 없다), 고객마다 추천이 다른지.
3. 주문 하나를 완료 → 개요의 전달 수가 늘고 주문 표에 "모델에 반영됨".
4. 서버를 껐다 켜기 → 로그인이 유지되고(`MERCHANT_SECRET`), 밀린 전달이 다시 나간다.
5. 모델 비교 화면이 네 칸을 채우거나 이유를 보여주는지.

## 6. 막힐 때

| 증상 | 원인 / 조치 |
| --- | --- |
| 추천 배지 "임시 · 추천 모델 미연결" | B runtime이 stub이다(#31 머지 전). 정상 |
| 추천 배지 "공유 모델 준비 전" | B는 연결됐지만 release가 설치되지 않았다 |
| 재시작하면 로그아웃됨 | `MERCHANT_SECRET`을 넣지 않았다 |
| 판매자 여럿을 띄웠는데 서로 로그인이 풀림 | 이제는 판매자별 쿠키라 풀리지 않는다. 풀리면 서버를 최신 코드로 다시 켠다 |
| 포트 사용 중 | 다른 서버가 8101을 쓰고 있다. 끄거나 `--port`를 바꾼다(URL도 함께) |
| 시뮬레이터 "seller login failed" | seed를 먼저 실행한다 |
| 화면은 뜨는데 데이터가 비어 있음 | seed의 `MERCHANT_ID`와 서버의 `MERCHANT_ID`가 다르다 |

## 7. 통합 리허설: 판매자 여러 곳

FL은 판매자가 여럿이어야 한다. C의 런처(`run_local.py`)는 판매자 i를 `merchant-i`, `commerce/deploy/var/merchant_i/`, 포트 `8100+i`로 띄운다. 같은 규칙으로 데이터를 한 번에 만든다(서버를 끈 상태, 초기화는 2단계처럼 판매자 폴더마다 `orders.sqlite*`·`features.sqlite*`를 함께 지운 뒤).

```powershell
.venv\Scripts\python.exe -m commerce.services.merchant_api.seed_demo_data --all 4 --bulk 40
.venv\Scripts\python.exe -m commerce.deploy.run_local --merchants 4
```

| 판매자 | 가게 | 상품 | 주소 |
| --- | --- | --- | --- |
| merchant-1 | 제주 유기농 농장 (기본 + bulk) | 34종 | http://127.0.0.1:8101/buyer/merchant-1/ |
| merchant-2 | 제주 바다 수산 | 8종 | http://127.0.0.1:8102/buyer/merchant-2/ |
| merchant-3 | 한라 베이커리 & 커피 | 12종 | http://127.0.0.1:8103/buyer/merchant-3/ |
| merchant-4 | 오이네 청과·정육 | 13종 | http://127.0.0.1:8104/buyer/merchant-4/ |

- 가게마다 고객 30명(`cust-001`~`cust-030`, 비밀번호 `demo-pass-1234`, 가게마다 따로인 계정)과 60일치 주문이 있다. 판매자는 모두 `owner-1`. 우유·계란·쌀은 여러 가게가 함께 판다.
- 한 브라우저로 여러 가게에 동시에 로그인해도 된다(쿠키가 판매자별이다).
- 판매자 "모델 비교" 화면의 **개인화 실행** 버튼은 그 가게 기록으로 두 모델의 마지막 층을 학습한다(OQ08). FL 라운드가 도는 중이면 "이미 학습 중"으로 거절된다.
- `--merchants 5` 이상이면 5번부터 수산·베이커리·청과가 다시 돌아온다.

## 8. 플랫폼 데이터셋: 매장 6곳 + SNS·공동구매·리뷰 (발표용 권장)

7단계의 `seed_demo_data --all` 대신, 발표 화면이 "실제 SNS·장터처럼" 보이도록 매장 6곳의 90일 활동을 만든다(서버를 끈 상태, 판매자 폴더의 `orders.sqlite*`·`features.sqlite*`·`media/`를 함께 지운 뒤).

```powershell
.venv\Scripts\python.exe -m commerce.services.merchant_api.platform_dataset --stores 6 --export commerce\deploy\var\platform_export
.venv\Scripts\python.exe -m commerce.deploy.run_local --merchants 6
```

| 판매자 | 가게 | 상품 | 고객 | 기간 | 역할 |
| --- | --- | --- | --- | --- | --- |
| merchant-1 | 제주 유기농 농장 | 40 | 80 | 90일 | FL 참여 |
| merchant-2 | 제주 바다 수산 | 40 | 70 | 90일 | FL 참여 |
| merchant-3 | 한라 베이커리 & 커피 | 38 | 85 | 90일 | FL 참여 |
| merchant-4 | 오이네 청과 | 40 | 75 | 90일 | FL 참여 |
| merchant-5 | 돌담 정육 | 40 | 70 | 90일 | FL 참여 |
| merchant-6 | 할망 반찬가게 | 20 | 40 | 30일 | 신규 판매자(라운드 불참, 공유 모델만 설치) |

- 로그인: 판매자 `owner-1`, 고객 `cust-001`~ (가게마다 따로), 비밀번호 모두 `demo-pass-1234`.
- 같은 명령은 어느 PC에서든 같은 데이터를 만든다: 끝 시각이 `2026-10-10T09:00Z`로 고정되고(`--now`로 바꿀 수 있음), 주문 ID를 주문 키에서 만든다. 그래서 export JSON과 `ids.snapshot_digest`가 PC마다 같다(#49 B 확인 반영).
- 고객마다 방문 주기(매주·격주·매달·한 번), 좋아하는 분류 1~2개, 단골 상품 3개가 있고, 가게별로 함께 사는 상품 쌍과 "다음 방문에 사는" 순서가 있다. 각 가게에는 기간 후반에 올라온 신상품 1개가 있다(B의 신상품 경로 확인용). 우유·계란·쌀은 여러 가게가 함께 판다.
- 소식 탭: 가게마다 게시물·릴스 8~18개(자동 생성 그래픽), 고객 취향에 따른 조회·좋아요·댓글, 판매자 답글. 같은 가게라도 로그인한 고객마다 탐색 순서가 다르다.
- 공동구매: 가게마다 구매자 제안 4건(성사 1·실패 1·모집 중 2).
- 직거래: 가게별 픽업 장소·시간과 택배비·무료배송 기준, 주문마다 픽업 또는 택배(지어낸 이름·연락처·주소, 완료된 택배는 송장번호), 일부 상품 재고(하나는 품절), 단골, 최근 3일 주문의 알림.
- `--export` 폴더의 `merchant-N.json`은 B `SellerInput` 모양이라, FL 실행기가 같은 이력을 그대로 읽을 수 있다(`summary.json`에 매장별 통계).
- 주의(D0025): 이 데이터는 A 화면 경로로 만든 것이라 C의 `fl_demo` 증명(attestation) 규칙상 그대로는 FL 코호트 입력이 아니다. `fl_demo`는 B의 g3 시나리오를 쓴다. 이 데이터로 라운드를 돌리려면 C가 `--dataset` 같은 입력 경로를 정해야 한다(팀 결정).

## 9. 학습된 모델 연결 (FL 없이)

(이전 절차. 지금은 release가 저장소 `commerce/models/releases/`에 있으므로 0절의 명령을 쓴다. 공유 드라이브의 `models.zip`은 더 쓰지 않는다.) B의 release(Instacart 판매자 100곳, FL 500라운드: `ic100-T_lm-r500` text_only, `ic100-R_lm-r500` text_relation)를 판매자마다 설치하면 홈 추천이 인기순 대신 실제 모델로 나온다. 설치 명령은 `commerce.packages.recommender.install`이다. torch가 있는 환경에서 실행한다.

```powershell
# 1) 받은 파일 확인 (저장소 루트에서, Git Bash)
cd commerce/models/releases && sha256sum -c SHA256SUMS.txt && cd ../../..
# 2) 인코더(MiniLM-L12, 고정 리비전) 내려받기
python -m commerce.evaluation.encoder_probe --download --only minilm-l12 --cache-dir commerce\evaluation\cache\encoders
# 3) 판매자마다 설치 (i = 1..6)
python -m commerce.packages.recommender.install --model-dir commerce\deploy\var\merchant_1\models --encoder-dir <인코더 폴더>
python -m commerce.packages.recommender.install --model-dir commerce\deploy\var\merchant_1\models --release-dir commerce\models\releases\ic100-R_lm-r500 --variant text_relation
python -m commerce.packages.recommender.install --model-dir commerce\deploy\var\merchant_1\models --release-dir commerce\models\releases\ic100-T_lm-r500 --variant text_only
```

- 확인: 판매자 개요의 "추천 모델" 칸이 "실제 모델로 추천 중"이 되고 설치된 두 버전이 보인다. 홈의 추천 칸에서 "임시" 배지가 사라진다.
- 설치된 모델 파일은 가게 폴더의 `models/` 아래에 있다. 주문 DB를 다시 만들어도(8단계) `models/`는 지우지 않아도 된다.
- 실제 runtime을 쓰면 판매자 하나가 뜨는 데 10초쯤 걸린다(torch·인코더 로딩). `run_local`이 판매자당 60초 안에 응답을 기다리므로 6곳을 한 번에 띄우면 "merchant health timeout"이 날 수 있다. 화면 시연만 할 때는 판매자 앱만 대기 시간을 길게 잡아 띄운다: `python -m commerce.services.merchant_api.serve_demo --merchants 6 [--wait 180]`(FL·central은 띄우지 않음, C의 대기 시간이 늘면 없앨 임시 도구).
- 이 모델은 Instacart로 학습한 공통 모델이다. 데모 가게의 숫자(적중률 등)는 성능 근거로 쓰지 않는다(#49 B 의견).
