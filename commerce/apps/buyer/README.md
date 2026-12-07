# 구매자 화면 (이전 플랫폼 버전) · A

이전 온라인 통합 플랫폼 버전(태그 `legacy-platform-20261013`)의 구매자용 Jinja2 템플릿이다. 지금 제품(식당 POS·키오스크·사장님 웹)에서 구매자는 이 사이트에 들어오지 않으므로 **기본 시연에서는 꺼져 있다**: `serve_demo`가 `LEGACY_BUYER_SCREENS=0`을 넘기고, 그러면 `main.py`의 미들웨어가 `/buyer/...` 전체를 404로 막는다(환경변수 없이 앱을 직접 띄우면 기본값 `1`이라 열린다). 코드를 남겨 둔 이유는 C의 통합 리허설(`fl_demo --rehearse` R2~R5)이 아직 이 화면으로 주문을 넣기 때문이다. 게이트웨이(`gateway.py`)는 터널에서 이 경로를 항상 막는다.

디자인은 플랫폼 이름(`main.py`의 `BRAND_NAME`)에 맞춘 오이 초록 계열이고, 색·모서리·간격은 `../static/style.css`의 토큰으로만 정한다(`tokens.css`를 먼저 읽는다). 글꼴은 Pretendard(OFL)를 jsDelivr CDN에서 불러오고 실패하면 시스템 글꼴로 대체되므로, 화면을 열면 그 CDN으로 외부 요청이 한 번 나간다. 로고 `../static/logo.svg`와 아이콘은 직접 그린 SVG다. 상품 사진은 판매자가 올린 것(`shop_db.product_photos`, `/media/{seller_id}/{name}`)을 쓰고, 없는 상품만 카테고리별 이모지(`main.py`의 `_product_emoji`) 또는 상품명 첫 글자로 보인다. PC에서는 상단 메뉴와 4열 카드, 폰(720px 이하)에서는 왼쪽 썸네일 목록·하단 탭 바·상세 화면 하단 고정 주문 바다.

## 템플릿과 라우트

라우트는 `main.py`(가입·로그인·홈·상품·주문·장바구니·쪽지)와 `routes_chat.py`·`routes_group.py`·`routes_shop.py`·`routes_sns.py`·`routes_store.py`에 나뉘어 있다. 둘러보기는 로그인 없이 되고, 주문·쪽지·공동구매·찜·리뷰·주문내역은 고객 로그인을 요구한다. 로그인한 상태의 POST 폼은 `csrf_token` hidden 필드를 함께 보낸다.

- `layout.html`: 구매자/판매자 전환 띠 + 상단 바(PC) + 하단 탭 바(폰). 로그인하면 장바구니·알림(읽지 않은 수) 링크가 보인다.
- `signup.html`, `login.html`: 이 매장 로컬 고객 계정(`accounts_service`, PBKDF2 저장).
- `home.html`: 카탈로그 그리드 + "추천 상품" 슬롯. 추천은 `orders_service.get_recommendations_for_display`가 만든다. B가 답하지 못하면 A가 P-TopFreq 기준선(그 고객이 산 횟수, 동점은 매장 인기순)을 `model_version="mock-p-topfreq-v1"`로 만들어 "임시" 배지를 붙이고, B 자체 fallback(공유 모델 없음·이력 부족·첫 방문)은 그 사유를 배지로 붙인다(`recommendation_label`). 실제 모델 순위일 때만 배지가 없다. 검사용 속성 `data-rec="model|fallback"`.
- `product.html`: 상세 + 사진 + 리뷰(완료 주문이 있는 고객만, `routes_shop`) + 찜 + 수량·"장바구니 담기"(`POST /buyer/{s}/cart`)·"바로 주문하기"(`POST /buyer/{s}/orders`). 상품 ID와 수량만 보내고 가격은 서버가 카탈로그에서 정한다. 시세 그래프는 `price_history`가 2건 이상일 때만.
- `cart.html`, `_checkout.html`: 장바구니(수량 0이면 삭제, 판매 중지 상품은 주문에서 뺌)와 수령 방법 폼(픽업 시간 / 택배 받는 분·연락처·주소, `fulfillment.py`). "주문하기"(`POST /buyer/{s}/checkout`)는 담긴 상품 전부를 주문 1건으로 만들고, 화면마다 새 `checkout_key`를 넣어 두 번 눌러도 주문은 한 번만 생긴다.
- `order_confirmation.html`: 접수 확인 + 처리 흐름 안내. `orders.html`: 주문 내역. `order_detail.html`(`routes_store`): 진행 단계·송장·접수 상태 취소(`routes_shop`).
- `chat.html`(`routes_chat`): 거래문의 챗봇. 백엔드는 `chatbot.py`다 — `ANTHROPIC_API_KEY`(또는 `ANTHROPIC_AUTH_TOKEN`)와 `anthropic` 패키지가 있으면 Claude가 매장 도구를 불러 답하고, 없거나 실패하면 규칙 기반으로 답한다. 로그인 고객의 대화만 저장한다. 자세한 데이터 경계는 [merchant_api README](../../services/merchant_api/README.md) 챗봇 항목.
- `messages.html`: 이 판매자와의 1:1 쪽지(`social_service`).
- `feed.html`, `post.html`(`routes_sns`): 매장 소식·릴스 탐색 그리드(`?tag=`)와 게시물 화면. 순서는 `feed_ranking.rank`가 정한다(로그인 고객은 관련도·반응·최신성·추세 가중 합, 비회원은 반응·최신성·추세). 좋아요·댓글·댓글 삭제 POST가 있다.
- `group_buys.html`(`routes_group`): 공동구매는 **구매자가 제안**하고(`POST /buyer/{s}/group-buys`, 본인 수량으로 먼저 참여) 다른 구매자가 참여한다. 목표 수량 도달 즉시 성사되어 참여자별 일반 주문이 된다.
- `wishlist.html`(`routes_shop`): 찜 목록. `store.html`(`routes_store`): 가게 소개·픽업/택배 안내·단골 맺기. `me.html`: 내 정보(수령 정보 프로필). `notifications.html`: 알림(주문 상태·송장·공동구매 성사·답글·새 게시물).

시작: `commerce/services/merchant_api/main.py` → 공통 [개발 안내](../../../docs/development.md). 경계: 화면은 판매자 origin에서 렌더하고, 추천은 B runtime API로 호출하며 특징·모델 DB를 직접 읽지 않는다.

B 없이 성공 경로가 필요하면 자기 test double을 주입한다(`tests/fakes.py`): [개발 안내 §상대 모듈을 대체하는 방법](../../../docs/development.md#상대-모듈을-대체하는-방법).
