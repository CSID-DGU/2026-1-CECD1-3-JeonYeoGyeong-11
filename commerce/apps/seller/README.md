# 사장님 화면 · A

식당 사장님·직원이 쓰는 운영 웹(`/seller/{seller_id}/...`)의 Jinja2 템플릿이다. 자기 가게 화면만 볼 수 있고 다른 가게로 가는 링크나 중앙에서 모든 가게를 보는 화면은 없다. 가입·로그인을 뺀 모든 화면은 판매자(직원) 로그인을 요구하고, 모든 POST 폼은 `csrf_token` hidden 필드를 함께 보낸다(새 폼을 만들 때도 넣어야 403이 나지 않는다). POS(`../pos/`)와 키오스크(`../kiosk/`)는 같은 서비스의 다른 화면이다.

디자인: 플랫폼 이름은 `main.py`의 `BRAND_NAME` 한 곳에서 바꾼다. 색·모서리·간격은 `../static/tokens.css`(공통 토큰, 가게 설정의 화면 색 `[data-theme]`이 브랜드 색을 바꾼다)와 `../static/style.css`의 토큰으로만 정하고 템플릿에 inline style을 쓰지 않는다. 배치도 그림은 `floorplan.css`. 글꼴은 Pretendard(OFL)를 jsDelivr CDN에서 불러오고 실패하면 시스템 글꼴로 대체되므로 화면을 열면 그 CDN으로 외부 요청이 한 번 나간다. 로고 `../static/logo.svg`·가게 로고 `../static/logos/*.svg`·아이콘은 직접 그린 SVG다. 메뉴 사진은 `restaurant_dataset`가 `../static/menu/`(출처는 같은 폴더 `credits.md`)에서 가게 `media/`로 복사해 `product_photos`에 등록한 것이고, 사장님이 메뉴마다 사진을 올릴 수도 있다(`routes_store`). 사진 없는 메뉴는 첫 글자 자리표시. PC에서 왼쪽 세로 메뉴, 960px 이하에서 가로 스크롤 메뉴다.

## 지금 제품의 화면 (`routes_owner.py`)

- `layout.html`: 가게 이름·메뉴(오늘·매출·메뉴·메뉴 조합·연합학습·테이블 배치·설정)·POS/키오스크 링크. `_chart.html`은 막대 차트 조각.
- `today.html` (`/today`): 오늘 매출·결제 수·결제 1건 평균·시간대별/14일 차트·인기 메뉴, 추천 모델 상태(B에 실제로 물어본 결과와 설치된 모델, `model_status.py`), B로 보낸 결제 기록 전달 현황.
- `sales.html` (`/sales`): 날짜별 결제 내역·수단별 합계·영수증 링크(`sales.py`).
- `menu.html` (`/menu`, POST 등록, `/menu/{item}/soldout`): 분류별 메뉴, 등록·품절·수정. 설명이 AI(상품 텍스트 벡터)의 입력임을 안내한다.
- `pairs.html` (`/pairs`): 메뉴 조합. 주문 기록에서 센 "같이 나가는 메뉴"와, 추천 모델(키오스크 모델 G)이 그 메뉴를 담은 장바구니에 더하라고 권하는 "AI가 권하는 조합"(`cart_picks.bundles`)을 나란히 둔다. 손님 목록·손님 상세 화면(`/guests`)은 없다: 가게에 남는 것은 주문이고 손님이 누구인지는 받지 않는다(D0036, 2026-11-17 회의).
- `fl.html` (`/fl`): 연합학습 — 이 PC에만 있는 것과 밖으로 나가는 공유 층(`SHARED_GROUPS`)·크기, 받은 모델 버전, 학습 날 목록(마감별 학습 결과), 맞춤 학습 버튼. `fl_round.html` (`/fl/round`): 라운드 개념 화면(발표용).
- `floor_edit.html` (`/floor`, POST 저장): 테이블 배치 편집기(`pos_layout.py`). 구역·테이블·시설을 24×14칸에 놓고 번호를 다시 매긴다. POS 첫 화면이 같은 배치로 그려진다.
- `settings.html` (`/settings`): 결제 방식(후불/선불)·포장·이용 시간·영업시간·키오스크 켜짐·화면 색·소개, 계정 보안 설명.
- `signup.html`, `login.html`: 직원 계정(`accounts_service`, 가입은 국세청 진위확인 또는 mock). 로그인 뒤 `?next=`로 요청하던 화면에 돌아간다.

## 이전 플랫폼 버전의 화면 (코드만 남김)

온라인 통합 플랫폼 버전(태그 `legacy-platform-20261013`)의 판매자 화면이다. 사장님 메뉴에서 링크하지 않지만 라우트는 살아 있다(`main.py`, `routes_sns.py`, `routes_group.py`, `routes_shop.py`, `routes_store.py`). `compare.html`(4칸 모델 비교, `/compare`)은 사장님 메뉴에 없고 `LAB_SCREENS=1`일 때만 메뉴에 보인다. `LEGACY_BUYER_SCREENS=0`(시연)이면 `LAB_SCREENS` 없이는 404이고, 기본값(`1`)에서는 주소를 알면 열린다(`main.py`의 게이트). 개인화 실행(`POST /personalize`)은 실험 화면이 아니라 연합학습 화면(`fl.html`)의 "지금 학습하기" 버튼이 부르는 경로다. POS 마감은 같은 `personalization.start`를 직접 부른다.

- `overview.html` (`/overview`): 개요 — 등록 상품·주문 수, 매출 요약·차트, B 추천 연결 상태(실제 모델/fallback/미연결)와 설치된 모델, 전달 현황, 재고 부족.
- `products.html`, `product_edit.html`: 상품 등록·수정(제목·가격·카테고리·설명·판매 상태·사진 최대 6장·재고 → 다음 `source_seq`로 B에 다시 전달). `display_price_minor`는 화면 전용 필드다(`catalog_item.v1`에는 가격이 없다).
- `orders.html`, `order_detail.html`, `_order_actions.html`: 주문 목록과 수락/완료/취소(`status_version` 조건부 갱신), 송장 등록, 픽업 준비 완료.
- `compare.html`: 고객 한 명에 대한 B `compare_local` 네 칸(T-G·R-G·T-P·R-P). 점수는 표시하지 않고 없는 P칸을 G로 채우지 않는다. 검사용 속성 `data-arm`·`data-arm-state`·`data-base-model`.
- `messages.html`, `message_thread.html`: 고객별 쪽지함 + 답장.
- `feed.html`, `post_edit.html`: 게시물 스튜디오 — 게시물·릴스, 사진/영상 업로드 최대 10개(`media.py`, orders.sqlite 옆 `media/`에 저장해 `/media/{seller_id}/{name}`으로 서빙), 캡션·해시태그·상품 태그, 댓글 답글, 게시물별 조회·좋아요·댓글·참여율. 업로드 없이 올린 게시물에는 데모용 SVG 그래픽을 붙인다.
- `group_buys.html`: 공동구매는 **구매자가 제안**한다. 판매자는 할인율·최소 목표 수량·매장 소개를 정하고(`/store-settings`) 부적절한 제안을 마감(`/group-buys/{id}/close`)할 뿐 캠페인을 만들지 않는다.
- `prices.html`: 일별 시세 입력 + 최근 7일(외부 시세 API 없이 판매자가 직접 입력).

시작: `commerce/services/merchant_api/main.py`, `routes_owner.py`, `context.py`. 경계: 완료 주문의 event/outbox 영속화는 A가 담당하고, 모델 학습 설정은 B/C 인터페이스를 사용한다. B 없이 성공 경로가 필요하면 `tests/fakes.py`의 test double을 주입한다: [개발 안내 §상대 모듈을 대체하는 방법](../../../docs/development.md#상대-모듈을-대체하는-방법).
