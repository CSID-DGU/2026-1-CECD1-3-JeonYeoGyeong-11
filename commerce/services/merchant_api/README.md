# 판매자 서비스 · A

## 식당 POS 버전 (2026-10-13~, 지금 제품)

서비스를 쓰는 사람은 **식당 사장님과 직원**이다. 구매자는 이 사이트에 들어오지 않는다. 손님 주문은 매장 POS에서 받고, 결제가 끝난 주문만 이 가게 PC의 추천 모델(B) 학습 기록이 된다. 가게끼리 서로 링크되지 않고, 중앙에서 모든 가게를 보는 화면도 없다. 이전 온라인 통합 플랫폼 버전(구매자 쇼핑몰·소식·공동구매·택배·마스터 계정)은 태그 `legacy-platform-20261013`과 브랜치 `commerce/a/legacy-platform`에 있다.

- 화면은 실물 기기처럼 그린다(`apps/static/device.css`·`device.js`, 2026-10-15 회의 결정): POS는 15형 터치 일체형(측면 카드 리더기, 뒷면 손님 화면, 80mm 영수증 프린터, 현금 서랍), 키오스크는 스탠드형(세로 화면, 아래 카드 리더기·주문표 출구). 전원 켜기·부팅, 카드 꽂기→승인 불빛→결과, 영수증이 밀려 나오는 출력과 뜯기·재출력, 현금 서랍 열림, 손님 화면 뒤집어 보기, 소리(기본 꺼짐), "화면만 보기"가 있다. 전부 연출이고 실제 단말·결제와는 연결되지 않으며 화면에 그렇게 적는다. 기기 참고는 OKPOS 제품 소개와 BT.ONE 키오스크 소개 페이지의 외형이고, 그 제품 사양을 흉내 낸 것은 아니다.
- `routes_kiosk.py`(`/kiosk/{seller_id}/`, `apps/kiosk/`, [README](../../apps/kiosk/README.md)): 손님이 직접 주문하는 키오스크. 설정에서 켠 가게만(게이트웨이의 가게 목록에 보이는 키오스크 링크는 `gateway.py`의 `KIOSK = {3, 4, 6}`에 고정된 시연용 값이고 설정과 따로다). 직원이 그 화면을 한 번 열면 브라우저에 키오스크 쿠키가 남아 로그인 없이 돌고, 그 쿠키로는 자기 주문(열기·담기·카드/간편결제·취소)만 할 수 있다(POS 주문·환불·사장님 화면 불가). 주문은 `pos_service`의 카운터 주문(channel `kiosk`)이라 결제가 끝나면 POS와 같은 경로로 purchase_event가 B에 간다. D0036에 따라 구매자 개인정보(전화번호·포인트 적립·회원·학습 동의)는 받지 않으므로 결제는 모두 결제마다 다른 `guest-…`이고, 추천의 입력은 담은 메뉴뿐이다(모델 예측, 답하지 못하면 같이 나간 조합 집계). v2 계약(D0037)으로 옮기는 것은 B의 v2 수신(OQ22) 뒤다. 마지막으로 담은 뒤 10분 넘게 끝내지 않은 주문은 자동으로 닫는다.
- 메뉴 옵션(`pos_options.py`, `pos_item_options`): 실제 키오스크처럼 메뉴마다 옵션 그룹(맵기·사이즈·추가 토핑…)이 있다. 하나 고르기(기본값 선택됨)와 여러 개 고르기, 선택지마다 추가 금액. 손님이 고른 것은 `add_line(options=…)`에서 검증돼 단가를 바꾸고 기본값이 아닌 선택만 메모 글("매운맛 · 치즈 +1,000")이 되어 주방·영수증에 그대로 간다. 데모 규칙은 가게 키+섹션(메뉴 이름 예외)으로 `restaurant_dataset`가 채운다.
- 공개 주소(`gateway.py`): 터널로 열 때는 데모 화면(가게별 POS·키오스크·사장님 화면·media, /static)만 통과시키고 JSON 주문·카탈로그 API(`/sellers/…`), 예전 구매자 화면, 가입 화면, `/docs`는 404로 막는다. `GATEWAY_ACCESS_CODE`(또는 `--access-code`)를 주면 브라우저마다 그 코드를 한 번 넣어야(폼이나 링크의 `?code=`) 들어온다. 데모 데이터에는 회원이 없어 예전의 회원 salt 옵션(`--salt-secret`)도 없앴다.
- 검사용 표시: 화면 문구 대신 이 속성을 읽는다. 구매자 홈 추천 구역 `data-rec="model|fallback"`, 비교 화면 칸마다 `data-arm`(T-G·R-G·T-P·R-P)·`data-arm-state`(`model`·`fallback`·미사용 사유 코드)·`data-base-model`. 문구는 바뀔 수 있다.
- 손님 정보 없음(D0036, 2026-11-17 회의): POS와 키오스크 모두 전화번호·회원·포인트 적립·학습 동의를 받지 않는다. `pos_members` 표, 회원·포인트 열, 관련 API(`/member`, `/consent`), 사장님 화면의 손님 목록이 없다. 그 전에 만든 가게 DB는 앱이 시작할 때 회원 표와 열을 지우고, 지운 내용이 파일에 남지 않게 한 번 `VACUUM`한다(`pos_db._purge_membership`). 예외: B에 이미 보낸 `purchase_events`·`outbox` 본문의 `m-…` ID는 그대로 둔다(B가 받을 때 주문마다 다른 `guest-`로 바꾼다, !109). 모든 결제는 결제마다 다른 `guest-<ticket>`으로 B에 간다(v1 계약이 customer_id_local을 요구해서 주문마다 하나씩 쓰는 값이고, 두 방문을 잇지 못한다). 이미 회원 ID로 B에 간 지난 주문은 B의 원장에 남으므로, 시연 가게는 데이터를 새로 만든다(`restaurant_dataset`).
- 알려진 영향: 지금 설치된 모델(architecture_version 1·2)은 같은 손님의 다음 방문으로 학습한다. 손님을 구분하지 않으면 그런 예제가 0건이라, 마감 뒤 맞춤 학습은 `skipped: insufficient_data`로 끝나고 FL 라운드에서도 이 가게가 학습할 예제가 없다. 추천 예측은 그대로 나온다. 장바구니로 학습하는 키오스크 모델 G(D0038)가 B runtime에 연결되어(OQ24, !113) 판매자 앱의 기본 variant는 `kiosk_cart`다(`FL_MODEL_VARIANT`, main.py). 이 PC에 kiosk_cart base가 설치되면 라운드 학습 예제는 장바구니다.
- `pos_db.py`/`pos_service.py`/`routes_pos.py`(`/pos/{seller_id}/...`, 템플릿은 `apps/pos/`, [README](../../apps/pos/README.md)): 실제 POS와 같은 흐름이다.
  - 테이블 현황판 → 테이블 주문서(같은 메뉴는 주방 전송 전까지 합침, 전송 후 빼면 "취소"로 남김, 요청사항) → 주방 전송 → 주방 화면(나감 처리).
  - 결제: 카드·현금(거스름돈)·간편결제·계좌이체, 나눠 내기, 할인, 테이블 이동, 주문 취소, 영수증(일련번호), 결제 취소(환불), 일일 마감.
  - 결제가 끝나는 순간 그 주문서가 A 주문 1건이 되고, 바로 수락·완료되어 기존 outbox로 B에 간다(interfaces.md §2). 매장 결제는 `purchase_event.v2`로 가서 구매자 필드가 아예 없고(D0037), 상품·수량·시각만 있어 결제 수단·영수증은 B에 가지 않는다(`tests/test_pos.py`). 환불해도 purchase_event는 철회 계약이 없어 남는다(화면에 그렇게 적음). 가게 DB의 주문 표에만 결제마다 다른 `guest-<ticket>`이 남는다(위 '손님 정보 없음'). 이미 v1로 보낸 지난 주문은 다시 보내지 않는다(outbox가 넣은 본문 그대로 재전송, 다른 본문은 B가 DUPLICATE_EVENT).
  - 가게마다 자기 매장에 맞게 정한다. 배치도(`pos_layout.py`, 사장님 화면 "테이블 배치")는 구역(홀·방·룸·테라스·2층), 테이블(직원이 부르는 이름 "3"·"A2"·"룸1"·"바4", 좌석 수, 모양), 시설(주방·카운터·입구·창 ...)을 24×14칸에 끌어 놓고, 번호를 다시 매길 수 있다. POS 첫 화면이 같은 배치로 그려진다.
    - 주문서의 `table_no`는 테이블의 바뀌지 않는 번호다. 이름·위치·구역을 바꿔도 진행 중 주문은 따라가고, 결제된 영수증은 그때 이름을 유지한다. 결제 전 주문이 있는 테이블은 지울 수 없고, 지운 테이블은 비활성으로만 남는다. 겹침·이름 중복·도면 밖은 저장 전에 거절한다.
    - 설정은 결제 방식(후불: 테이블 주문→주방 전송→식사 후 계산 / 선불: 카운터에서 결제하면 주방으로, 호출 번호), 포장 받기, 테이블 이용 시간(넘으면 빨갛게), 영업시간이다. 테이블 없는 카운터 주문은 그날의 호출 번호("포장 12", "매장 7")를 받는다.
  - 주문 화면 위 추천 띠는 담은 메뉴에 무엇을 더할지 하나만 보여 준다. 모델이 장바구니에 점수를 내면 "AI 같이 주문"이다(`cart_picks.py`): 담은 메뉴를 그대로 `recommendation_request.v2`(`cart_item_ids`, 후보는 판매 중인 나머지 메뉴)로 B `predict_local`에 보내고, B가 설치된 `kiosk_cart` base(모델 G, D0038·D0039)로 낸 add_to_cart 순위를 그대로 보여 준다. 메뉴마다 최근 30일 판매 순위(`pos_service.popularity`)를 붙인다. B가 fallback(`no_shared_model`, `unknown_cart_items`)이거나 답하지 못하면 "같이 주문"(담은 메뉴와 같이 나간 조합, `cart_suggestions`, 집계), 빈 장바구니면 "인기"다. 입력은 담은 메뉴뿐이고 손님이 누구인지는 쓰지 않는다(interfaces.md §4.2). 이 PC의 `MODEL_DIR`에 kiosk_cart base가 없으면 B가 `no_shared_model`을 내므로 집계 조합만 보인다(가중치는 B가 로컬 설치, D0028 수정).
  - 마감(`POST /pos/{s}/close`)은 학습 하루의 끝이다: 하루 합계를 남기고 바로 이 PC에서 맞춤 학습(`personalization.start`)을 돌려 결과를 `pos_closings.learning_json`에 둔다. 라운드는 하루치씩 가중치만 가져간다는 팀 결정(2026-10-15)의 A 쪽이다. 라운드 전송 자체는 C의 FL client다.
  - 메뉴 사진: `apps/static/menu/<item_id>.jpg`(Wikimedia Commons의 CC0·CC BY·CC BY-SA 사진, 출처·작가·라이선스는 같은 폴더 `credits.md`). `restaurant_dataset`가 가게 `media/`에 복사해 `product_photos`에 등록하므로 화면은 업로드 사진과 같은 `/media/...` 경로로 낸다. 사진 없는 메뉴는 첫 글자 자리표시.
  - 가게마다 화면 색(`pos_settings.theme`, `tokens.css`의 `[data-theme]`)과 키오스크 켜짐을 설정에서 고른다. 공통 토큰은 `tokens.css`, 배치도 그림은 `floorplan.css`, 사장님 웹은 `style.css`, POS 안쪽 화면은 `pos.css`, 키오스크 화면은 `kiosk.css`.
- `routes_owner.py`(사장님 화면 `/seller/{seller_id}/...`, 템플릿은 `apps/seller/`, [README](../../apps/seller/README.md)):
  - 오늘(매출·결제·결제 1건 평균·시간대별/14일 차트·인기 메뉴·AI 상태), 매출(날짜별 결제 내역·수단별·영수증 링크)
  - 메뉴(분류별, 등록·품절·수정, 설명이 AI 입력임을 안내), 메뉴 조합(주문 기록에서 센 같이 나가는 메뉴와, 모델이 권하는 조합. 손님 목록은 없다)
  - 연합학습(이 PC에만 있는 것과 밖으로 나가는 공유 층·크기, 받은 모델 버전, 학습 날 목록=마감별 학습 결과와 다음 날에 들어갈 결제 수, 맞춤 학습 버튼, `/fl/round` 라운드 개념 화면), 테이블 배치(편집기), 설정(결제 방식·키오스크·화면 색·포장·이용 시간·영업시간·소개, 계정 보안 설명)
- `restaurant_dataset.py`: 식당 6곳(한식·흑돼지·분식·카페브런치·중식, 그리고 학습 불참·메뉴 비중복의 샐러드 신규 가게)의 메뉴(설명 포함), 한 분류로 기우는 일행의 주문·같이 시키는 메뉴·늦게 추가된 신메뉴, 90일(신규 30일) POS 결제를 `pos_service` 경로로 만든다. 가게마다 배치도와 방식이 다르다(`PLANS`, `STYLE`: 한식 홀+방 후불, 흑돼지 홀+테라스 후불 120분, 분식·카페(1층·2층)·샐러드 선불, 중식 홀+룸 후불). 손님 수에 맞는 빈 테이블에 앉힌다. 회원·전화번호·포인트는 만들지 않는다: 모든 결제가 서로 다른 `guest-<ticket>`이다.
  - 끝 시각을 고정해 PC마다 같은 데이터가 나오고(`--now today`는 지금 시각까지), 다시 돌려도 늘지 않는다. `--export`는 매장별 SellerInput JSON이다.
  - 실행: `python -m commerce.services.merchant_api.restaurant_dataset --stores 6 [--now today] [--export DIR] [--var DIR]`. `--photos-only`는 데이터를 건드리지 않고 메뉴 사진·로고만 가게 `media/`에 다시 복사한다.
- 이전 버전 화면: 구매자 화면(`/buyer/...`, [README](../../apps/buyer/README.md))은 C의 리허설(`fl_demo --rehearse` R2~R5)이 아직 쓰므로 코드를 남겼다. `LEGACY_BUYER_SCREENS=0`이면 404가 된다(`serve_demo` 기본). 이전 판매자 화면(개요·상품·주문·소식·공동구매·시세·쪽지)도 라우트는 살아 있고 사장님 메뉴에서만 빠졌다. 4칸 모델 비교(`/compare`)는 사장님 메뉴에 없고, `LAB_SCREENS=1`일 때만 메뉴에 보인다.
- `tests/test_pos.py`: POS 서비스·API(CSRF)·로그인 후 되돌아가기·추천 칸·사장님 화면·이전 화면 차단·식당 데이터셋 재현성.

## 모듈 (이전 버전부터 이어지는 것 포함)

- `main.py`: FastAPI lifespan·health·주문/카탈로그 JSON 라우트(`/sellers/...`) + 이전 버전 구매자·판매자 화면 HTML 라우트의 일부(`/buyer/{seller_id}/...`, `/seller/{seller_id}/...`; 나머지는 `routes_*.py`). 화면은 로그인과 폼별 CSRF 토큰을 확인하고, 주문 가격은 폼이 아니라 서버의 카탈로그 가격으로 정한다. JSON `/sellers/...` 라우트는 아직 호출자 인증이 없고(OQ13·OQ15 대기, 아래 참고) 본문의 `unit_price_minor`를 그대로 저장하므로 시연 게이트웨이는 이 경로를 막는다. JSON 라우트의 본문이 형식에 맞지 않으면 `contract_error.v1`(`SCHEMA_INVALID`, 422)로 답한다. `/healthz`는 `{service, status, ready}`이고 `ready`는 B runtime이 열린 뒤 `true`다.
- `context.py`: 판매자별 B runtime 하나를 만들고 같은 객체·작업 실행기를 C client에 주입한다. `merchant_db_path`(orders.sqlite 위치)도 여기서 들고 있다.
- `jobs.py`: FL/개인화가 함께 쓰는 단일 background 실행기. 중복 제출은 JobBusyError, 완료/실패 후 다시 제출할 수 있다.
- `orders_db.py`: orders.sqlite 스키마·행 단위 접근. 이 파일만 SQL을 실행한다.
- `orders_service.py`: 주문 상태 전이(requested→accepted→completed, ·→cancelled), idempotency, purchase_event/outbox를 한 트랜잭션으로 커밋한 뒤 B ingest 호출, catalog_item upsert(source_seq 증가). `get_recommendations_for_display`는 구매자 홈 화면의 추천 슬롯이다 — 밀린 카탈로그 전달을 먼저 재시도하고, 후보는 B의 활성 카탈로그에 맡긴 채(`candidate_item_ids=None`, B에 아직 안 간 상품이 NOT_FOUND로 슬롯 전체를 막지 않게) `runtime.predict_local`을 부른다. B가 답하지 못하면(stub의 `FeatureNotImplemented`나 그 밖의 실패) `commerce/evaluation/metrics/ranking.py`의 P-TopFreq(비모델 기준선: 완료 주문 기준 그 고객이 산 횟수, 동점은 매장 인기순, `MOCK_MODEL_VERSION`)로 대체하므로 추천기 장애가 구매자 화면을 막지 않는다. 배지는 `recommendation_label`이 정한다: A 기준선이면 "임시", B 자체 fallback(`fallback_reason`: 공유 모델 없음·판매 이력 부족·첫 방문 고객)이면 그 사유를 띄우고, 실제 모델 순위면 배지가 없다. `idempotency_key`의 유일 범위는 `(seller_id, idempotency_key)`라 다른 고객이 같은 키를 쓰면 새 주문이 아니라 `DUPLICATE_IDEMPOTENCY_KEY`다(장바구니 주문은 고객도 대조한다). `get_comparison_for_display`는 판매자 "모델 비교" 화면(`/seller/{seller_id}/compare`)용으로 B `compare_local`을 한 번만 부르고, T-G·R-G·T-P·R-P의 순위·기준 버전·비교 시점과 unavailable 사유를 그대로 보여준다. P칸을 G로 채우거나 점수를 모델 간에 비교하지 않는다(comparison.md §5).
- `social_db.py`/`social_service.py`: Layer 6 소셜/부가기능(모듈지도 M25 DM, M26·M27 피드/숏폼, M29 공동구매, M30 시세) — 전부 orders.sqlite의 로컬 테이블만 쓰고 cross-role 계약은 없다. `join_group_buy`는 목표 수량 도달 즉시 성사시켜 참여자별 주문을 만들고(M29→M6), 마감 지난 미달 건만 `settle_due_group_buys`가 지연 평가로 `failed` 처리한다. 정산(M10)·배송(M7)·리뷰(M9)는 아직 범위 밖이라 성사해도 대금 정산 레코드는 없다.
- `cart_db.py` + `orders_service`의 `add_to_cart`·`set_cart_quantity`·`get_cart`·`checkout_cart`: 구매자 장바구니(orders.sqlite의 `cart_items`, 계약 없음). 결제는 담긴 상품을 카탈로그 현재 가격으로 `place_order` 1건(여러 상품)으로 만들고, `checkout_key`를 idempotency_key로 써서 중복 제출에도 주문이 한 번만 생긴다. `tests/test_cart.py`.
- `accounts_db.py`/`accounts_service.py`: 구매자 회원가입/로그인과 이 매장 자체의 판매자(직원) 계정. `signup_seller`는 `nts_client.verify_business_registration`으로 **국세청 사업자등록 진위확인**을 통과해야 계정을 만든다. 비밀번호는 PBKDF2-SHA256(20만 회)로 저장, 평문 보관 없음.
- `nts_client.py`: 공공데이터포털 "사업자등록정보 진위확인" API 클라이언트. `NTS_SERVICE_KEY`가 설정되면 실제 API(`POST api.odcloud.kr/.../validate`)로 사업자등록번호·대표자명이 **외부로 나간다**. 없으면 사업자등록번호 형식만 확인하는 데모 mock으로 대체한다(`VerificationResult.mode`가 "real"/"mock"을 구분). 실제 키로 라이브 호출을 검증한 적은 없다(이 환경엔 키가 없음) — `get_recommendations_for_display`와 같은 "mock 지금, 실제 키로 전환" 구조.
- `session.py`: stdlib(`hmac`/`hashlib`)만으로 서명한 세션 쿠키와 세션에 묶인 CSRF 토큰. 쿠키 이름에 판매자 ID가 들어간다(`customer_session_<seller_id>`): 런처가 판매자들을 같은 127.0.0.1에 포트만 달리 띄우고 브라우저는 포트로 쿠키를 나누지 않으므로, 한 브라우저로 여러 판매자에 동시에 로그인할 수 있게 한다. `MERCHANT_SECRET`이 있으면 그 값에서 키를 만들어 재시작해도 로그인이 유지되고, 없으면 프로세스마다 랜덤 키다(재시작하면 로그아웃).
- `selfcheck.py`: a1 게이트. 호출자 인증(OQ13·15)과 B 실제 연결(g2)은 의도적으로 남겨두고 그 외 상태전이·타 판매자 거부·평가지표 손계산 예제를 확인한다.
- `tests/fakes.py`: A 소유 테스트 더블(`FakeRecommenderRuntime`). B의 `UnimplementedRuntime`을 고치지 않고 자체 성공 경로를 만든다([개발 안내](../../../docs/development.md#상대-모듈을-대체하는-방법)).
- `tests/test_social.py`: DM 스레드 순서, 피드 최신순, 공동구매 즉시/지연 성사·실패·중복참여 거부, 시세 upsert 커버.
- `tests/test_accounts.py`: 회원가입/로그인, 비밀번호 비평문 저장, NTS mock/real 분기, 세션 서명·변조·만료 커버.
- 재전달: 앱 lifespan이 `orders_service.deliver_all_pending`으로 밀린 outbox(상품 → 구매 이벤트 순)를 기동 직후 한 번, 그 뒤 5분마다 백그라운드 스레드에서 다시 보낸다(interfaces.md §2 재시작 후·주기적 재전달). 주문 완료·상품 등록 때도 그 요청이 밀린 전달을 먼저 재시도한다(추천 요청 때는 밀린 상품 전달만). seed가 runtime 없이 쓴 주문도 이때 B로 간다. B가 실패해도 기동은 막지 않는다. 판매자 개요는 B가 실제 모델로 답하는지·자체 fallback인지·미연결인지와 outbox 전달 현황을 보여준다.
- `tests/test_screens.py`: HTTP로 화면을 검사한다 — CSRF 없는/위조/이전 세션 토큰 거부, 폼 가격 조작 무시, A 기준선·B fallback·실제 모델의 배지, 추천기 오류 시 화면 유지, 비교 화면 네 칸과 P칸 미대체, `MERCHANT_SECRET`의 재시작 유지.
- `seed_demo_data.py`: 데모용 시드 스크립트 — 판매자 계정 1개, 상품 6종, 고객 8명, 지난 30일에 걸쳐 분산된 주문 20여 건, DM 5건, 피드 4건, 공동구매 2건(진행중 1·성사 1), 상품 3종의 14일치 시세를 채운다. 실행: 앱과 같은 환경변수로 `MERCHANT_ID=merchant-1 FEATURE_DB_PATH=commerce/deploy/var/merchant_1/features.sqlite python -m commerce.services.merchant_api.seed_demo_data` (`--store N`은 N번 가게 묶음, `--all N`은 가게 N곳을 런처 배치로) (`MERCHANT_DB_PATH`가 있으면 그 경로, 없으면 `FEATURE_DB_PATH` 옆 `orders.sqlite` — 앱과 같은 `context.merchant_db_path_from_env` 규칙. `MERCHANT_ID`가 없으면 만들지 않고 멈춘다). 재실행해도 중복 생성하지 않는다(계정·주문 idempotency_key로 존재 확인). `tests/test_seed_demo_data.py`가 멱등성·중복 키 없음을 검사한다. `--bulk N`을 붙이면 상품 28종과 **취향이 있는** 고객 N명(아침 장보기·수산물·커피·과일채소·고기 집밥 다섯 패턴, 단골 재구매와 약간의 탐색), 60일치 주문을 더 만든다(`seed_bulk`). 기본 seed가 쓰는 내용은 바뀌지 않고 키가 모두 `bulk-`로 시작해서 이미 seed한 DB 위에 다시 돌려도 된다. 완료 주문의 purchase_event 시각도 과거 완료 시각으로 맞춘다(아직 B에 전달되지 않은 행만).
- `simulate_activity.py`: 실행 중인 앱에 대한 실시간 데모 트래픽. seed 고객이 로그인 → 홈의 추천을 보고(기본 60%는 추천 상품) 바로 주문하거나 장바구니로 주문하고, 판매자가 수락·완료해 구매 이벤트가 B로 간다. 브라우저와 같은 폼·CSRF로 HTTP만 쓴다. 실행: `python -m commerce.services.merchant_api.simulate_activity --base http://127.0.0.1:8101 --seller merchant-1 --interval 3` (Ctrl+C로 중지; `--count N`은 N건 뒤 멈춤, `--follow`는 추천 상품을 고르는 비율, `--bulk`는 bulk 고객 사용, `--seed`는 난수 시드). `tests/test_simulate_activity.py`.

- SNS(소식) — `sns_db.py`/`sns_service.py`/`routes_sns.py`/`feed_ranking.py`/`media.py`: 판매자 "게시물 스튜디오"(`/seller/{seller_id}/feed`: 게시물·릴스, 사진/영상 업로드 최대 10개, 캡션·해시태그, 상품 태그 최대 5개, 수정·삭제, 댓글 답글, 게시물별 조회·좋아요·댓글·참여율·게시 후 태그 상품 주문 수)과 구매자 "탐색" 그리드(`/buyer/{seller_id}/feed`, `?tag=`), 게시물 화면(좋아요·댓글·태그 상품 담기·비슷한 게시물). 순서는 `feed_ranking.rank`가 정한다: 로그인 고객은 0.45 관련도(구매 이력 반감기 30일·장바구니·찜·좋아요한 게시물의 상품/해시태그·B 추천 순위) + 0.25 반응(좋아요+2×댓글+0.05×조회, log) + 0.20 최신성(10일 감쇠) + 0.10 최근 3일 좋아요 비율, 비회원은 반응·최신성·추세만. 최근 본 게시물·이미 좋아요한 게시물은 내리고, 같은 상품·카테고리가 연달아 나오지 않게 다시 섞는다. 타일에 이유("내가 산 상품", "AI 추천 상품"/모델이 아니면 "많이 찾는 상품" 등)를 붙인다. 업로드 형식은 파일 이름이 아니라 앞부분 바이트로 판정하고(JPG·PNG·GIF·WebP·MP4·WebM·MOV, SVG·HTML 거부), 파일은 orders.sqlite 옆 `media/`에 저장해 `/media/{seller_id}/{name}`으로만 낸다. **실제 영상이 없을 때**: 업로드 없이 올린 게시물에는 상품·캡션으로 만든 SVG 그래픽(릴스는 9초 반복 애니메이션)을 자동으로 붙인다 — 데모용 대체이고 "데모 영상 대체 그래픽"이라고 표시한다. 실제 사진·영상을 올리면 그것을 쓴다.
- 공동구매(구매자 제안) — `routes_group.py`, `social_service.propose_group_buy`: 공동구매는 **구매자가 제안**하고 본인 수량으로 먼저 참여한다(상품당 진행 중 1건, 기간 1~14일). 판매자는 할인율(0~50%)·최소 목표 수량(2~100)·매장 소개만 정하고(`store_settings`), 부적절한 제안을 마감(`closed_by_seller`)할 수 있다. 목표 도달 즉시 참여자별 주문이 생기는 흐름은 그대로다.
- 쇼핑 부가 기능 — `shop_db.py`/`shop_service.py`/`routes_shop.py`: 상품 검색·카테고리 필터, 리뷰(완료 주문이 있는 고객만, 고객·상품당 1개, 판매자 답글), 찜, 구매자의 접수 상태 주문 취소, 판매자 상품 수정(제목·가격·카테고리·설명·판매 상태 → 다음 source_seq로 B에 다시 전달).
- 챗봇 — `chatbot.py`/`routes_chat.py`(`/buyer/{seller_id}/chat`, 이전 버전 화면): `CHATBOT_MODE=auto`(기본)는 `anthropic` 패키지와 `ANTHROPIC_API_KEY`(또는 `ANTHROPIC_AUTH_TOKEN`)가 있으면 Claude(`CHATBOT_MODEL`, 기본 `claude-opus-5-5`)가 매장 도구(상품 검색·상세, 카테고리, 모집 중 공동구매, 매장 안내, 장바구니 담기)를 불러 답하므로 **고객의 질문과 도구 결과가 Anthropic API로 나간다**. 키가 없거나 호출이 실패하면 규칙 기반 답변으로 대신한다(`llm`/`rules`/`rules-fallback` 표시). `rules`/`llm`으로 고정할 수 있다. **데이터 경계**: 기본값에서는 고객의 주문 내역·개인 추천을 외부 LLM에 보내지 않는다. `CHATBOT_ALLOW_CUSTOMER_DATA=true`일 때만 그 두 도구를 연다(팀 결정 필요). 결제·주문 확정은 하지 않고, 대화는 로그인 고객만 저장한다(`chat_messages`). 로그인 고객의 질문은 CSRF 토큰을 확인한다.
- `migrate.py`: 기존 orders.sqlite에 없는 열만 `ALTER TABLE ADD COLUMN`으로 더한다(새 기능 때문에 DB를 지우지 않아도 되게).
- `platform_dataset.py`: 여러 매장의 합성 플랫폼 데이터셋 — 매장 6곳(농장·수산·베이커리·청과·정육, 그리고 이력이 짧고 다른 매장과 상품이 겹치지 않는 반찬가게), 상품 설명, 매장당 40~85명 고객의 90일(반찬가게 30일) 주문·리뷰·찜·장바구니·게시물/릴스·조회·좋아요·댓글·구매자 제안 공동구매·쪽지·시세를 A의 코드 경로로 만든다. 고정 시드·고정 끝 시각(`DEFAULT_NOW`, `--now`)·주문 키에서 만든 주문 ID라 다시 돌려도 늘지 않고 PC마다 같은 export가 나온다. 가게당 상품은 약 40개(반찬가게 20개)이고, 고객마다 좋아하는 분류가 있다. `--export DIR`은 매장별로 B `scenario.SellerInput` 모양(JSON: catalog_item.v1, 완료 순 purchase_event.v1, customers)과 `summary.json`을 쓴다. 실행: `python -m commerce.services.merchant_api.platform_dataset --stores 6 [--export DIR] [--var DIR]`(기본은 런처의 `commerce/deploy/var/merchant_i`). `tests/test_platform_dataset.py`.
- 직거래 주문 — `fulfillment.py`·`routes_store.py`: 주문마다 받는 방법(매장 픽업 시간 / 택배 받는 분·연락처·주소, 택배비·무료배송 기준), 요청사항, 송장번호를 `order_fulfillment`에 둔다. 마지막 입력은 고객 프로필로 남아 다음 주문에 미리 채운다. 재고는 상품별 선택값이다(`item_stock`, 비우면 관리 안 함): 화면 주문이 수량을 잡고(`order_stock_holds`), 취소하면 한 번만 돌려준다. 판매자가 수락한 시각은 `order_status_log`에 남겨 주문 진행 단계로 보여 준다. 수령 정보 없이 들어온 주문(JSON API·시뮬레이터·C 리허설)은 매장 픽업으로 본다. **경계**: 이 정보는 orders.sqlite에만 있고 B로 가지 않는다(purchase_event.v1은 상품·시각만, `tests/test_fulfillment.py`가 확인).
- 알림·단골 — `notifications.py`: 주문 수락·완료·취소, 송장 등록, 공동구매 성사, 리뷰·댓글 답글, 판매자 쪽지, 단골 가게의 새 게시물을 고객 알림으로 남긴다(같은 일은 `dedupe_key`로 한 번만). 구매자 머리글의 종 아이콘이 읽지 않은 수를 보여 준다. 가게 화면(`/buyer/{seller_id}/store`)에서 단골을 맺는다.
- 판매자 매출 — `sales.py`: 완료 주문 기준(한국 시간) 오늘·7일(전주 대비)·30일 매출, 객단가, 재구매 고객 비율, 30일 인기 상품, 14일 막대 차트. 개요 화면에 보인다.
- 추천 모델 상태 — `model_status.py`: 개요가 "모델 준비 중"으로 잘못 보이지 않게, 구매 이력이 있는 고객으로 B에 묻고 `MODEL_DIR`에 설치된 인코더·variant별 base 버전을 보여 준다(읽기만 함).
- 상품 사진: 판매자가 상품마다 사진을 6장까지 올린다(`shop_db.product_photos`, 업로드 검사는 `media.py`와 같고 사진만 허용). 없으면 지금처럼 아이콘을 쓴다. 리뷰·댓글 작성자는 이름을 가려 보여 준다(`presentation.mask_name`).
- `serve_demo.py`: 화면 시연용으로 판매자 앱만 `run_local`과 같은 배치(포트 8100+i, `commerce/deploy/var/merchant_i`, FL 끔, `LEGACY_BUYER_SCREENS=0`)로 띄우고 가게마다 기동을 최대 `--wait`초(기본 180) 기다린다(`--host 0.0.0.0`이면 같은 망의 다른 PC가 들어온다). 학습된 모델이 있으면 torch·인코더 로딩으로 `run_local`의 60초를 넘길 수 있어서 둔 임시 도구다.
- `personalization.py`: variant마다 따로 실행한다. base가 없는 variant는 B가 `NOT_FOUND`를 내므로 그 칸만 "모델 없음"이 되고, 다른 variant는 그대로 개인화된다(#49 B 리뷰).
- `tests/test_sns.py`(순위·미디어·게시물·이전 DB 이전), `tests/test_fulfillment.py`(픽업/택배·택배비·주소 검사·재고·주문 상세 권한·알림·단골·사진·매출), `tests/test_platform_screens.py`(스튜디오·탐색·좋아요 CSRF·공동구매 제안/성사/마감·리뷰 자격·찜·취소·상품 수정→B·챗봇).
시연 순서(데이터 만들기·서버 켜기·발표 흐름·B 연결 확인)는 [DEMO.md](DEMO.md)에 있다.

작업 순서는 [A 카드](../../../docs/team/tasks/A.md)를 따른다. 경계: event/outbox는 B ingest가 정상 반환한 뒤에만 전달 완료로 표시한다. 현재 B stub은 항상 미구현 예외를 내므로 delivered로 처리하면 안 된다.
A는 주문 DB, B는 특징 DB·모델만 수정한다. 웹 worker는 판매자당 1개이며 학습은 `context.jobs.submit(...)`으로 실행한다. 호출 예제는 [개발 안내](../../../docs/development.md)를 따른다.

**OQ13의 화면 쪽은 구현됨, 결정은 D0031.** `/seller/...` 전체(가입/로그인 제외)는 `seller_accounts` 로그인(국세청 인증 완료)을, 주문·공동구매참여·쪽지 같은 구매자 행동은 고객 로그인을 요구한다. 로그인한 사용자의 모든 POST 폼은 그 세션 쿠키에 묶인 CSRF 토큰을 확인한다(host-only·HttpOnly·SameSite=Lax 쿠키와 함께, 인터페이스 계약 §6의 "호스트별 쿠키와 CSRF"). 남은 것: ① JSON `/sellers/...` 라우트의 호출자 인증 ② OQ15(주문 URL에 order_id 노출) ③ 가입·로그인 폼은 세션이 없어 SameSite=Lax에만 기댄다.

## 외부로 나가는 요청

판매자 앱이 중앙·B·C 말고 밖으로 보내는 것은 세 가지뿐이다. ① 모든 화면의 Pretendard 글꼴(jsDelivr CDN, 실패하면 시스템 글꼴) ② `NTS_SERVICE_KEY`가 있을 때 판매자 가입의 사업자등록 진위확인(api.odcloud.kr) ③ `ANTHROPIC_API_KEY`/`ANTHROPIC_AUTH_TOKEN`이 있을 때 이전 버전 구매자 챗봇의 질문(Anthropic API; `CHATBOT_ALLOW_CUSTOMER_DATA=true`일 때만 주문 내역·개인 추천도). 손님 주문·적립 기록은 어디로도 나가지 않는다.

## 환경변수

`gate docs`가 첫 줄을 이 서비스 디렉터리의 코드 전체와 대조한다. 코드에서 새 값을 읽으면 같은 PR에서 이 줄을 고친다.

- 현재 코드가 읽는 값: `MERCHANT_ID`, `FEATURE_DB_PATH`, `MODEL_DIR`, `MERCHANT_DB_PATH`, `FL_ENABLED`, `FL_MODE`, `FL_MODEL_VARIANT`, `NTS_SERVICE_KEY`, `MERCHANT_SECRET`, `CHATBOT_MODE`, `CHATBOT_MODEL`, `CHATBOT_ALLOW_CUSTOMER_DATA`, `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `DEMO_MASTER`, `LEGACY_BUYER_SCREENS`, `LAB_SCREENS`, `GATEWAY_ACCESS_CODE`
- 구현 시 추가: `COORDINATOR_URL`, `FL_CLIENT_TOKEN`

`MERCHANT_SECRET`은 선택값이다. 지금은 세션 쿠키·CSRF 서명 키를 만드는 데만 쓰며, 판매자마다 다른 충분히 긴 임의 문자열을 넣는다. 비워두면 재시작할 때마다 모든 사용자가 로그아웃된다. 저장소나 로그에 남기지 않는다.

`NTS_SERVICE_KEY`는 선택값이다. 비워두면 판매자 가입이 사업자등록번호 형식만 확인하는 mock 인증으로 통과한다. 실제 국세청 진위확인을 받으려면 [공공데이터포털](https://www.data.go.kr)에서 "사업자등록정보 진위확인 및 상태조회 서비스"를 신청해 발급받은 serviceKey를 이 값에 넣는다.

`MERCHANT_DB_PATH`는 아직 `run_local.py`(C 소유)가 넘기지 않으므로 `os.environ.get`과 `FEATURE_DB_PATH` 옆 기본 경로로 읽는다. 필수값으로 바꾸는 것은 C의 런처 PR이 먼저 병합된 뒤다([작업 규칙](../../../docs/team/working-agreement.md) §3).

`CHATBOT_MODE`(`auto`·`llm`·`rules`), `CHATBOT_MODEL`, `CHATBOT_ALLOW_CUSTOMER_DATA`(`true`이면 주문 내역·개인 추천 도구를 LLM에 연다, 기본 꺼짐)는 선택값이다. `ANTHROPIC_API_KEY` 또는 `ANTHROPIC_AUTH_TOKEN`이 없으면 챗봇은 규칙 기반으로만 답한다. 키는 저장소·로그에 남기지 않는다. `anthropic` 패키지는 챗봇이 LLM을 쓸 때만 import한다(설치하지 않아도 앱은 뜬다).

`DEMO_MASTER=1`은 이전 플랫폼 버전의 시연용 값이다. 로그인 화면에 마스터 계정 원클릭 버튼을 보이는데, 그 계정은 `platform_dataset`만 만들고 지금 제품의 `restaurant_dataset`는 가게별 `owner-N` 계정만 만든다. `serve_demo`는 이 값을 켜지 않는다. 실제 운영에서는 켜지 않는다. 시연 계정의 비밀번호는 시연 전용이며 외부에 여는 서버에서는 바꾼다. 터널로 여는 시연은 접속 코드(`GATEWAY_ACCESS_CODE`)를 걸고, 발표가 끝나면 코드를 바꾼다.

`LEGACY_BUYER_SCREENS`(기본 `1`)를 `0`으로 두면 이전 버전의 구매자 화면이 꺼진다. 식당 POS 시연(`serve_demo`)은 `0`으로 켠다. `LAB_SCREENS=1`이면 사장님 메뉴에 4칸 모델 비교(팀·질의응답용)가 보인다.
