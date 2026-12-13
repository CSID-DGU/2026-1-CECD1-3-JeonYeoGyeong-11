# 아키텍처 — 판매자 로컬 서비스와 보호 집계

갱신: 2026-12-07 · D0017~D0037 · 소유: A · 시연 버전(2026-11-03, 식당 POS·키오스크)의 구현 상태를 기준으로 적는다. "목표 설계"라고 표시한 부분(중앙 공개 카탈로그, 고객 ID 비노출 규칙)은 아직 구현하지 않은 것이다. 그 밖의 절은 현재 코드가 하는 일이다.

## 1. 전체 구성

~~~mermaid
flowchart LR
  Guest[손님] --> Kiosk[키오스크 화면]
  Staff[직원] --> POS[POS 화면]
  Owner[사장님] --> OwnerWeb[사장님 웹]
  subgraph Local[매장마다 독립한 로컬 환경 · 판매자 origin]
    Kiosk --> OrderAPI[A 주문·메뉴 처리]
    POS --> OrderAPI
    OwnerWeb --> OrderAPI
    OrderAPI --> Orders[(A 주문 DB·이벤트 outbox)]
    Orders --> Delivery[A 재전달]
    Delivery --> Features[(B 특징 DB)]
    Features --> Serving[B 로컬 추천]
    Serving --> Kiosk
    Serving --> POS
    Serving --> OwnerWeb
    Features --> Trainer[B 학습 복사본·개인화]
    Trainer --> Client[C 판매자 FL client]
  end
  subgraph Central[중앙]
    Coordinator[C FL 조정·보호 집계]
    Registry[집계 모델·manifest]
    Public[중앙 공개 카탈로그 · 목표 설계]
  end
  Client -->|보호된 제출| Coordinator
  Coordinator -->|라운드 안내·peers| Client
  Coordinator --> Registry
  Registry -->|검증 후 B 설치| Serving
  OrderAPI -.->|공개 상품 snapshot · 목표 설계| Public
~~~

A는 플랫폼·주문, B는 특징·모델, C는 FL·배포를 소유한다. 실제 컴포넌트 경로·포트·환경변수는 [작업 규칙](../team/working-agreement.md) §3을 따른다.

지금 제품은 식당 POS·키오스크·사장님 웹이다. 손님은 매장 키오스크에서, 직원은 POS에서 주문을 넣고, 사장님은 같은 판매자 origin의 웹 화면을 쓴다. 구매자가 접속하는 사이트는 없다. 이전 통합 플랫폼 버전의 구매자 화면(`/buyer/...`)은 C의 리허설이 쓰므로 코드에 남아 있지만 `LEGACY_BUYER_SCREENS=0`이면 404이고, 시연 실행기(`serve_demo`)는 그 값을 기본으로 준다(`commerce/services/merchant_api/main.py`, `serve_demo.py`).

중앙 공개 카탈로그는 목표 설계다. `commerce/services/central_api`는 `/healthz`만 있고, 공개 snapshot을 만들거나 받는 코드는 없다(D0033의 홈 링크 저장·조회 함수는 C의 `fl_coordinator/auth.py`에 있으나 그것을 서비스하는 중앙 경로가 없다). 시연에서는 게이트웨이(`gateway.py`)의 고정된 가게 목록(`/stores`)이 그 자리를 대신한다.

위 그림은 서비스 실행 구조다. 사전 모델 학습은 화면과 별도의 [실험 경로](model-lab.md)로 수행하고 검증한 release를 초기 모델로 설치한다(D0018). 서비스 startup에 처음부터의 모델 학습을 넣지 않는다.

### 판매자 서버의 의미와 운영 가정

FL 클라이언트는 **판매자별 데이터·추천·학습을 처리하는 실행 환경**이다. 손님·직원·사장님이 화면을 여는 브라우저와 구분한다. A/B/C는 개발 분업이며 판매자 1/2/3이나 물리 컴퓨터에 각각 대응하지 않는다.

- 실제 운영 시나리오는 판매자가 관리하는 서버 환경(매장 PC)이 있고, 플랫폼 중앙 운영자는 그 환경의 원자료·메모리를 직접 읽을 권한이 없다고 가정한다. 기존 판매자 서버·PC 또는 판매자가 관리하는 클라우드 환경을 사용할 수 있으며 물리 장비 한 대씩을 필수로 요구하지 않는다.
- 기존 데이터는 해당 판매자 환경에 준비한다. 새 주문은 처음부터 해당 판매자 서버에서 처리·저장하고, 같은 환경에서 특징 계산·추천·로컬 학습·개인화를 수행한다. 중앙으로 원자료를 옮겨 계산하는 구조가 아니다.
- 중앙은 보호 집계·공통 모델 배포를 담당한다(공개 카탈로그는 목표 설계). 공통 모델은 학습의 결과이므로 중앙에 보관할 수 있다. "중앙에 어떤 학습 정보도 없다"고 설명하지 않는다.
- 플랫폼 운영자가 모든 판매자 서버의 관리자 권한을 가진 배포에서는 폴더·프로세스·컨테이너 분리만으로 운영자에게 거래를 숨겼다고 주장할 수 없다. 보호 집계는 원자료 저장 환경의 접근 통제를 대신하지 않는다.
- 서버의 조달·설치·운영 서비스는 이번 팀프로젝트의 확정 범위 밖이다. 매장 PC가 꺼져 있으면 그 매장은 그날 라운드에 출석하지 않는다(D0029). 이 운영 부담이 해결된 것으로 표현하지 않는다.

### 실험실 실행과 시연

| 단계 | 배치와 계산 위치 | 확인 범위 |
| --- | --- | --- |
| 기본 모델 실험 | 한 PC에서 판매자별 데이터·학습 상태를 분리하고 필요하면 순차 계산 | FL·개인화 알고리즘과 모델 품질·비용 |
| 화면 시연 | `serve_demo`가 가게마다 판매자 앱 프로세스(포트 8100+i, 개별 DB·모델 경로)를 띄우고 `gateway`가 한 주소로 묶는다. 터널(cloudflared)로 열 때는 입장 코드를 건다. FL은 꺼져 있다 | 주문→로컬 추천·개인화 연결, 외부 접속 |
| 연합학습 시연 | `commerce/deploy/fl_demo.py`만 FL을 켠다: 판매자 앱 여러 개와 coordinator를 한 PC에 띄워 보호 라운드(합성 입력)와 리허설 R1~R9를 돈다 | 라운드·보호 집계·모델 교체 연결과 중앙 프로그램의 비잔류 |
| 선택적 여러 PC 시연 | 판매자 실행 환경 일부를 다른 컴퓨터에 배치 | 주소·인증·통신·호스트/쿠키 설정을 포함한 연결 확인 |

다른 컴퓨터에서 브라우저만 접속해도 계산은 접속 대상 판매자 서버에서 한다. 여러 PC 시연은 전제 조건이 아니며 주소만 바꾸면 완성된다고 가정하지 않는다. `run_local.py`(C)는 중앙·coordinator·판매자를 함께 띄우는 런처이고, 화면 시연은 기동이 느린 실제 모델 때문에 `serve_demo`를 쓴다. 한 PC 실험은 그 PC 관리자에 대한 데이터 격리를 증명하지 않는다. 보호 모드의 최소 참여 수는 물리 PC 수가 아니라 논리적 판매자 수이며 선택 프로토콜의 조건도 충족해야 한다.

## 2. 중앙과 외부가 알아도 되는 것

| 정보 | 중앙 허용 | 위치·처리 |
| --- | --- | --- |
| 판매자 접속 위치·공개 상품 텍스트·공개 상품 ID | 허용(목표 설계) | 공개 카탈로그. 판매 실적·재고·고객 연결은 제외. 아직 구현하지 않았다 |
| 주문·바스켓·추천(손님 정보는 받지 않음) | 금지 | 해당 판매자 DB·화면에만 |
| 상품별 관계·고객 시퀀스·임베딩 캐시 | 금지 | 판매자 특징 DB |
| 개인화 가중치·개인화 검증 결과 | 금지 | 해당 판매자의 모델 저장소 |
| 개별 평문 모델 업데이트·개별 검증 손실 | 최종 경로에서 금지 | 판매자 FL client가 보호한 뒤 제출 |
| 집계 결과·공동 모델·집계 지표 | 허용 | 모델 registry, 운영 로그 |
| 참여 seller·라운드·버전·성공/실패 | 최소 허용 | 운영 메타데이터. 활동 정보가 일부 보인다는 한계 명시 |

중앙이 아닌 외부 서비스로 나가는 경로가 둘 있다. 둘 다 키가 없으면 아무것도 보내지 않는다.

| 경로 | 조건 | 나가는 것 |
| --- | --- | --- |
| 챗봇(`chatbot.py`, 구매자 화면) | `CHATBOT_MODE=auto`(기본)에서 `anthropic` 패키지와 `ANTHROPIC_API_KEY`(또는 `ANTHROPIC_AUTH_TOKEN`)가 있을 때 | 손님 질문과 공개 매장 데이터(상품·가격·리뷰·공동구매·매장 안내) 도구 결과가 Anthropic API로 간다. 고객의 주문 내역·개인 추천 도구는 `CHATBOT_ALLOW_CUSTOMER_DATA=true`일 때만 열린다(팀 결정 사항, 기본 꺼짐) |
| 사업자등록 진위확인(`nts_client.py`, 판매자 가입) | `NTS_SERVICE_KEY`가 있을 때 | 사업자등록번호·개업일·대표자명이 공공데이터포털(`api.odcloud.kr`)로 간다. 키가 없으면 형식만 확인하는 mock이다 |

주문이 B로 가는 규칙(`pos_service.py`):

- 손님 정보는 받지 않는다(D0036, 2026-11-17 회의). POS와 키오스크 모두 전화번호·회원·포인트 적립·학습 동의가 없고, 가게 DB에 회원 표가 없다. 그 전에 만든 가게 DB는 앱이 시작할 때 회원 표와 열을 지운다.
- 매장 결제는 구매자 필드가 없는 `purchase_event.v2`로 B에 간다(D0037). 가게 DB의 주문 표에만 결제마다 다른 `guest-<ticket>` ID가 남고 B에는 가지 않는다. 바스켓은 B의 기록에 들어가지만 두 방문이 이어지지 않는다. 이미 v1로 보낸 지난 주문은 다시 보내지 않는다(같은 ID의 다른 본문은 DUPLICATE_EVENT). 추천 입력은 담은 메뉴뿐이다(`cart_picks.py`: 담은 메뉴를 `recommendation_request.v2`로 보내고 B의 `kiosk_cart` base가 점수를 낸다, interfaces.md §4.2).
- 판매자 앱의 기본 variant는 `kiosk_cart`(모델 G, architecture_version 3, D0038·D0039)다. 지난 모델(architecture_version 1·2, 같은 손님의 다음 방문으로 학습)에는 이 가게의 학습 예제가 없었고, 모델 G는 장바구니로 학습한다. 마감 뒤 맞춤 학습(`personalization`)은 text 계열에만 있고 kiosk_cart에는 없다(NOT_FOUND).
- 환불해도 완료 주문과 purchase_event는 남는다. purchase_event에 철회가 없기 때문이며 화면에 그렇게 적는다.
- 일일 마감(`POST /pos/{s}/close`)이 학습 하루의 끝이다. 하루 합계를 남기고 같은 PC에서 개인화 학습(`personalization.start`)을 바로 돌린다. 라운드 전송 자체는 C의 FL client가 한다.

보호 집계는 여러 입력의 합을 서버가 얻고 개별 입력을 숨기는 방식이다. 참여자가 많다는 사실, HTTPS, 업데이트 삭제만으로 이를 대신하지 않는다. [Secure Aggregation 원 논문](https://research.google/pubs/practical-secure-aggregation-for-privacy-preserving-machine-learning/)의 보장도 선택 프로토콜·참여/이탈·공모 가정 아래 성립한다.

개별 gradient에서 학습 데이터를 복원한 연구가 있으므로 업데이트를 원본과 무관한 안전한 값으로 취급하지 않는다. 이는 모든 FL 모델에서 같은 복원이 된다는 뜻은 아니다. [Deep Leakage from Gradients](https://proceedings.neurips.cc/paper/2019/hash/60a6c4002cc7b29142def8871531281a-Abstract.html)

## 3. 개발 모드와 최종 모드

| 모드 | 입력 | 중앙이 보는 것 | 상태 |
| --- | --- | --- | --- |
| synthetic_plaintext | 생성한 합성 상품·고객·주문만 | 개별 delta·metrics를 일시 처리 | G3 배선 확인용. 보호 완료 아님 |
| protected | 합성 입력(`fl_demo`) 또는 판매자 원장(`real_data=True`, D0030) | 보호된 제출, 허용 집계만 | 구현됨. 서비스와 coordinator의 `FL_MODE` 기본값이다 |

공개 데이터의 실험실 FL 시뮬레이션은 이 두 서비스 모드 밖의 별도 실행 경로다. 결과는 "비보호 FL 시뮬레이션"으로 표시한다([결정](decisions.md) D0020). 시연 서버에 설치된 공통 release는 이 경로로 학습한 것이고, 보호 라운드의 산출물이 아니다.

FL client는 입력 출처를 확인한다. 보호 라운드는 합성 확인 파일이나 명시적인 `real_data=True` 가운데 하나가 있어야 시작하고, 실데이터는 보호 모드에서만 쓴다(`fl_client/lifecycle.py`). "source=synthetic" 문자열만 바꾸어 우회하는 구조를 만들지 않는다. FL을 켜는 코드는 `fl_demo.py` 한 곳이고 판매자 앱은 환경변수로만 받는다(D0025).

보호 집계는 C가 D0026으로 정했다: 표준 암호 프리미티브(X25519 → HKDF-SHA256 → ChaCha20)로 만든 쌍별 마스킹이며 이탈 복구(비밀 분산·이중 마스킹)가 없다. 최소 참여 3곳(D0029), 재요청·제외·폐기 규칙(D0035), 같은 base에는 보호 합 하나, 중앙이 저장하는 것과 보장하지 않는 것은 [보호 집계](secure-aggregation.md)와 [결정](decisions.md)을 따른다. 보호 모드는 조용히 평문으로 fallback하지 않고 실패한다.

초기 위협 범위는 정상 프로토콜을 따르며 개별 정보에 관심을 갖는 중앙을 포함한다. 악성 서버의 조작, 판매자 공모, 호스트 관리자 침해에 대한 보장은 선택 구현의 지원 범위를 명시하고 별도로 검토한다. 한 PC에서 실행하는 시연은 호스트 관리자 격리를 증명하지 않는다.

집계된 모델 자체에서의 모든 추론을 없애는 보장은 별도다. 그런 보장이 필요하면 record/user 수준의 DP와 예산·품질 영향을 추가 설계해야 한다. 이번에는 "보안 이슈가 전혀 없다"라고 표시하지 않는다.

## 4. 주문 완료와 장애 복구

~~~mermaid
sequenceDiagram
  participant U as 손님·직원 (키오스크/POS)
  participant A as A 판매자 앱
  participant DB as A 주문 DB
  participant O as A outbox 전달
  participant B as B 특징·추천
  U->>A: 주문서에 메뉴 담기 (주문서는 결제 전까지 DB의 POS 주문서)
  U->>A: 결제 (합계를 채우는 마지막 결제)
  A->>DB: 주문 1건 생성 → 수락 → 완료를 한 번에, completed + purchase_event + outbox를 한 트랜잭션으로 커밋
  O->>B: ingest_purchase_event(event)
  B->>B: 중복 키 확인·이벤트·feature_epoch 원자 반영
  B-->>O: 영속 반영 성공
  O->>DB: 전달 완료 표시
  Note over O,B: 실패하면 pending으로 남고 기동 시·5분마다·다음 주문 완료 때 같은 ID로 재전달
  U->>A: 추천 띠 갱신 (담은 메뉴 기준 모델 예측)
  A->>B: predict_local
  B-->>A: 로컬 점수·모델 버전
  A-->>U: 추천 표시
~~~

POS·키오스크에서는 주문의 요청·수락·완료가 결제 순간에 한 번에 일어난다(`pos_service.pay`). 이전 구매자 화면의 "판매자가 수락 후 완료" 흐름은 legacy 경로에만 남아 있다. A DB의 미전달 행은 성공 전까지 남는다. 재전달은 앱 기동 시 백그라운드 스레드가 한 번, 그 뒤 5분마다, 그리고 주문 완료·상품 등록 때 다시 시도한다(추천 요청 때는 밀린 상품 전달만). B가 같은 ID를 다른 본문으로 거절하면(DUPLICATE_EVENT) 그 행은 격리(quarantined)되어 다시 보내지 않는다. outbox 삭제/retention은 소비 완료 확인 이후에만 한다. 카탈로그 변경도 source_seq를 가진 로컬 outbox로 전달하고 기동 시 미전달 변경을 재생한다. B가 답하지 못하면 A는 자기 집계(산 횟수·인기순)로 화면을 채우고 그렇게 표시한다.

## 5. 학습과 서빙

~~~mermaid
flowchart LR
  Event[완료 구매 이벤트] --> Feature[B 특징 snapshot]
  Text[상품 텍스트] --> NLP[B frozen NLP]
  NLP --> Input[상품 표현·구매 시퀀스]
  Feature --> Input
  Base[검증된 공통 base] --> Train[전체 추천 가중치의 FL 학습 복사본]
  Feature --> Train
  Train --> Secure[C 보호 집계]
  Secure --> Release[variant별 공통 release]
  Release --> Check[B 해시·manifest 검증]
  Check -->|원자 설치| Base
  Base --> Personal[로컬 복사본의 query/scorer만 개인화]
  Feature --> Personal
  Personal --> Validate[로컬 검증·base 일치 확인]
  Validate --> Tail[현재 base의 개인화 모델]
  Base --> Live[서빙 모델 선택]
  Tail --> Live
  Input --> Live
~~~

이 흐름을 text_only/text_relation별로 적용한다. 고정 NLP를 제외한 해당 variant의 추천 가중치는 FL에서 모두 공유하며, 관계를 해석하는 MLP도 공유한다. 실제 관계 값·상품 벡터·고객 이력은 로컬이다.

진행 중 학습은 화면의 서빙 객체를 수정하지 않는다. FL는 지정된 공통 base에서 시작하며 개인화 결과를 집계에 넣지 않는다. 새 base 설치 후에는 공통 모델로 서비스하고, 새 base에서 개인화가 검증되면 전환한다. 설치 실패 시 이전 정상 서빙을 유지한다. 개인화는 일일 마감이 시작하고(§2), 라운드 참여는 C client가 매장 영업 주기에 맞춰 한다(D0029·D0034).

구매는 feature_epoch, FL는 base_model_version, 개인화는 personalization_revision을 갱신한다. 실제 추천 model_version은 선택한 공통/개인화 모델을 식별한다. 이 세 변화를 하나의 학습 완료로 표시하지 않는다.

## 6. 화면과 검증 범위

화면은 모두 판매자 origin에서 제공한다: 키오스크(`/kiosk/{s}/`), POS(`/pos/{s}/...`), 사장님 웹(`/seller/{s}/...`). 손님 계정은 없고, 직원·사장님 로그인은 매장 자체 계정이다. 데모의 단순 로그인은 인증 완성으로 주장하지 않는다. 외부 자원으로는 글꼴(Pretendard, jsDelivr CDN) 하나를 불러오고 실패하면 시스템 글꼴을 쓴다. 중앙 스크립트는 없다.

중앙 공개 목록(상품 목록과 판매자 홈 링크, D0033)은 목표 설계다. 홈 링크는 운영자가 판매자를 등록할 때 정하고 판매자가 보낸 데이터로 바뀌지 않는다는 규칙까지 정했지만, 공개 snapshot을 게시·교체하는 중앙 경로는 아직 없다.

주문 ID는 판매자 origin의 URL에 넣을 수 있고, 고객 ID는 넣지 않는다. 둘 다 중앙의 URL·로그에는 넣지 않는다([결정](decisions.md) D0040). 사장님 웹의 손님 상세 화면은 없앴다(D0036). 이전 버전의 쪽지·리뷰 답글·비교 화면 주소에는 아직 고객 ID가 들어간다(OQ23). 중앙으로는 가지 않지만 판매자 앱의 접속 로그를 켜면 로그에 남으므로, 고객 ID 규칙을 모두 지킨다고 적지 않는다.

비교 화면(`/seller/{s}/compare`)도 판매자 origin에서 제공한다. 사장님 메뉴에는 `LAB_SCREENS=1`일 때만 보이고, `LEGACY_BUYER_SCREENS=0`(시연)이면 `LAB_SCREENS` 없이는 404다(기본값 `1`에서는 주소를 알면 열린다). A가 B compare_local을 한 번 호출하면 B는 같은 이력·카탈로그·후보와 짝지은 checkpoint를 고정해 네 결과를 반환한다. 준비되지 않은 개인화는 이유를 표시한다. 이벤트 원장은 한 번만 갱신하며 비교 결과를 중앙 분석 서버로 전송하지 않는다. 세부 화면/시나리오는 [comparison.md](comparison.md)를 따른다.

세션 쿠키는 한 호스트에서 판매자별 이름(`<role>_session_<seller_id>`, `session.py`)으로 나눈다. 런처와 게이트웨이가 모든 판매자를 같은 호스트에 띄우고 브라우저는 쿠키를 포트로 격리하지 않기 때문이다([RFC 6265 §8.5](https://httpwg.org/specs/rfc6265.html#weak-confidentiality)). 호스트별 쿠키 구성은 쓰지 않는다. 로그인한 사용자의 POST 폼은 세션에 묶인 CSRF 토큰을 확인한다.

G2는 주문 왕복과 중앙 DB·로그·쿠키 요청을 검사한다. 고객 ID·주문 ID·개별 추천은 중앙에 허용하지 않는다. G4는 별도로 보호 집계 서버의 입력·출력·로그·임시파일 경계를 검사한다.

관련 미확정 사항과 완료 증거는 [열린 구현 항목](open-questions.md)를 확인한다.
