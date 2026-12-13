# 오이시장: 연합학습 기반 소상공인 키오스크 추천

동네 식당 키오스크에서 손님이 장바구니에 담은 메뉴를 보고 함께 주문할 메뉴를 추천하는 시스템.
주문 기록은 매장 PC 밖으로 나가지 않고, 여러 매장이 각자 학습한 모델 가중치만 모아 공통 추천 모델을 만듦.

2026년 동국대학교 종합설계2 **전여경** 팀, 기업 멘토 (주)하렉스인포텍

<p align="center">
  <img src="docs/images/readme/kiosk.png" width="340" alt="키오스크 주문 화면. 장바구니에 담은 메뉴를 보고 위쪽에 함께 고르면 좋은 메뉴가 뜸">
</p>

## 왜 만들었나

- **데이터 불균형.** 프랜차이즈는 전국 주문 기록을 갖지만, 동네 가게는 자기 가게 주문 몇 건뿐이라 추천 모델을 학습할 데이터가 없음.
- **데이터 공유 거부.** 손님 주문 기록은 매장의 자산이자 개인정보라 다른 가게나 서버로 내보내기 어려움.
- **매장마다 다른 메뉴명.** 같은 메뉴도 가게마다 이름이 달라, 모은다 해도 바로 함께 학습할 수 없음.

## 어떻게 동작하나

![구매 기록은 매장 밖으로 나가지 않는다](docs/images/readme/federated.png)

1. **매장 PC에서 추천.** 손님이 메뉴를 담으면 매장 PC가 그 장바구니로 함께 주문할 메뉴 4개를 추천. 손님 ID와 개인정보는 쓰지 않음.
2. **매장 PC에서 학습.** 각 매장 PC가 자기 가게 주문으로 공통 모델을 학습. 영업 마감 때 그날까지의 주문으로 가게에 맞게 한 번 더 학습하는 장치도 있지만, 키오스크 모델에서는 기본으로 끔.
3. **가중치만 모아 공통 모델.** 학습으로 바뀐 가중치에 난수를 더해 가린 채 서버로 보내고, 서버는 모든 매장 값을 더해 난수가 서로 지워진 평균만 얻음. 새 공통 모델은 모든 매장에 다시 배포.

추천 한 번은 아래 순서로 계산함. 메뉴는 매장별 번호가 아니라 이름의 뜻과 매장 안 판매 특성으로 표현하므로, 메뉴판이 다른 가게도 한 모델로 함께 학습하고 오늘 연 가게도 첫날부터 추천을 받음.

![추천 한 번의 흐름](docs/images/readme/pipeline.png)

그림의 메뉴 이름 벡터(TF-IDF)는 아래 결과를 잰 연구용 모델의 방식. 저장소에 들어간 모델 G는 사전학습 MiniLM 이름 벡터를 씀([모델 설계](docs/design/model.md)).

## 결과

공개 배달 주문 데이터 두 곳(Delivery Hero 스톡홀름 식당, Meituan 베이징 식당)에서, 기존 매장의 과거 주문을 0건이나 3건만 남겨 가상의 새 매장을 만들고 평가함. 평가 매장은 스톡홀름 912~915곳, 베이징 2,384~2,387곳(seed마다 조금 다름).
적중률은 손님이 담은 메뉴로 추천한 4개 안에 같은 주문의 다른 메뉴가 들어 있는 비율(매장 메뉴 30개 기준).

![새 매장 추천 적중률](docs/images/readme/result_first_day.png)

- 주문이 한 건도 없는 개업 첫날, 우리 모델의 적중률은 스톡홀름 31.6%, 베이징 30.7%로 기존 HAREX 방식(23.7%, 21.9%)의 1.3~1.4배.
- 매장 혼자 학습한 경우 대비 우리 모델의 적중률은 주문 0건에서 8.6~8.8%p, 주문 3건에서 1.0~2.4%p 높음. 주문이 적은 가게일수록 연합학습의 이득이 큼.

![연합학습과 중앙 학습 비교](docs/images/readme/result_new_store.png)

- 스톡홀름 새 매장(주문 0건과 3건의 평균)에서 우리 모델의 적중률(36.2%)은 주문 원본을 한곳에 모아 학습한 경우(37.8%)의 약 96%.

한계도 그대로 둠. 모두 검증 기간 결과이고, 학습은 가중치를 가리지 않은 연합학습 시뮬레이션으로 진행. 베이징의 매장 혼자 학습 대비 이득(8.8%p, 1.0%p)은 최종 모델 직전의 연합학습 모델로 잰 값. 결과 숫자는 모두 메뉴 이름을 TF-IDF로 표현한 연구용 모델로 잰 값이고, 저장소의 모델 G(MiniLM)로 다시 잰 값이 아님. 숫자의 출처와 구간은 [결과 요약](docs/design/results.md) §6. 그 매장에서 처음 함께 팔리는 메뉴 조합은 우리 모델이 HAREX 방식보다 낮게 맞힘(적중률 10% 대 25~26%).

## 현재 상태

매장 화면, 추천 모델, 합성 데이터의 보호 연합학습이 이어져 동작합니다. 실제 매장 주문으로 하는 보호 연합학습은 아직 켜지 않았습니다.

| 영역 | 되는 것 | 아직인 것 |
| --- | --- | --- |
| 매장 서비스 | POS·키오스크·사장님 화면, 주문 저장과 추천 모델로의 전달 | JSON 주문 API의 호출자 인증, 중앙 공개 카탈로그 |
| 추천 모델 | 담은 메뉴로 추천하는 키오스크 모델 G와 학습된 공통 base | G의 최종 test 평가. 지금 숫자는 모두 탐색 결과입니다 |
| 연합학습 | 라운드 운영, 새 공통 모델 배포·설치, 매장별 업데이트를 가리는 보호 집계(합성 데이터) | 실제 매장 주문 연결(`real_data`) |

- 저장소의 학습된 모델은 공개 데이터로 돌린 **비보호 FL 시뮬레이션** 결과입니다. 보호 연합학습의 성능이 아닙니다.
- 보호 집계는 중앙이 정해진 절차를 따른다고 가정합니다. 가정과 한계는 [보호 집계](docs/design/secure-aggregation.md)에 있습니다.
- 남은 결정은 [열린 구현 항목](docs/design/open-questions.md), 측정 결과는 [결과 요약](docs/design/results.md)에 있습니다.

## 데이터와 평가

- **키오스크 모델 G:** 공개 배달 주문 데이터 DHRD의 스톡홀름 매장으로 학습했습니다. 근거 숫자는 [결과 요약](docs/design/results.md) §6에 있습니다.
- **실험실 비교:** Instacart와 Dunnhumby를 판매자 단위로 나눈 시뮬레이션입니다. 나눈 판매자를 실제 독립 기업의 자료로 해석하지 않으며, 식료품 중심이라 모든 업종으로 일반화하지 않습니다.
- **시연 매장:** 식당 6곳의 메뉴와 주문은 모두 만든 데이터입니다. 실제 결제는 없습니다.

## 시연 화면

맨 위 키오스크 화면은 분식집에서 떡볶이를 담은 직후로, 위쪽 띠에 함께 고르면 좋은 메뉴 4개가 뜸. 음식 사진 출처는 [사진 출처](commerce/apps/static/menu/credits.md).

| 매장 POS | 사장님 화면 |
|:---:|:---:|
| <img src="docs/images/readme/pos.png" width="420" alt="매장 POS 테이블 현황. 오른쪽에 키오스크로 들어온 주문이 보임"> | <img src="docs/images/readme/owner.png" width="420" alt="사장님 오늘 매출 화면"> |
| 테이블 주문, 주방 화면, 영수증, 일일 마감. 키오스크 주문도 같은 목록에 들어옴 | 매출, 메뉴 관리, 메뉴 조합, 연합학습 참여 현황 |

## 시스템 구성

```mermaid
flowchart LR
  subgraph store["매장 PC (가게마다 하나)"]
    K["키오스크"] --> M["판매자 서버"]
    P["POS"] --> M
    O["사장님 화면"] --> M
    M --> DB[("주문 기록")]
    DB --> R["추천 엔진"]
    R --> M
    R --> C["연합학습 클라이언트"]
  end
  C -- "가린 가중치" --> S["연합학습 서버"]
  S -- "새 공통 모델" --> C
```

주문 기록, 메뉴 조합 통계, 학습 데이터는 모두 매장 PC 안에 있음. 서버와 주고받는 것은 가린 가중치와 공통 모델뿐.

## 실행 방법

Python 3.11, 저장소 루트에서 실행.

```powershell
python -m pip install -r commerce\requirements-lock.txt
python -m commerce.services.merchant_api.restaurant_dataset --stores 6 --now today
python -m commerce.services.merchant_api.serve_demo --merchants 6
```

- 두 번째 명령은 시연용 식당 6곳의 주문 기록을 만들며 15분쯤 걸림.
- 서버가 뜨면 가게마다 주소가 출력됨. 키오스크는 사장님 화면 설정에서 켠 가게에서만 열림. N번 가게: 키오스크 `http://127.0.0.1:810N/kiosk/merchant-N/`, POS `http://127.0.0.1:810N/pos/merchant-N/`, 사장님 화면 `http://127.0.0.1:810N/seller/merchant-N/today`.
- 시연 계정은 `owner-N`, 비밀번호 `demo-pass-1234`.
- 공통 모델을 설치하지 않으면 추천은 그 가게의 판매 통계(인기 메뉴, 함께 팔린 메뉴)로만 나옴. 공통 모델 설치와 시연 순서는 [시연 안내](commerce/services/merchant_api/DEMO.md).
- 연합학습 라운드만 따로 보려면 `python -m commerce.deploy.fl_demo`. 아래 명령은 작은 모델로 보호 라운드를 두 번 돌리고 전체 흐름을 확인함([로컬 실행](commerce/deploy/README.md)).

```text
python -m commerce.deploy.fl_demo --mode protected --rounds 2 --rehearse
```

## 팀

| 이름 | 맡은 부분 | 한 일 |
|---|---|---|
| 이건 ([@DGUCSE-geonlee22](https://github.com/DGUCSE-geonlee22)) | 판매자 앱 | 사장님 화면, POS와 키오스크의 주문 및 결제 화면 개발. 구매 기록을 추천 엔진으로 넘기는 연결과 추천 화면 연결, 외부 접속 관문, 시연용 가게 데이터 제작, 시연 서버 운영 |
| 이민성 ([@2-mean](https://github.com/2-mean)) | 추천 모델 | 관련 연구 조사, 추천 실험 설계와 분석, 키오스크 장바구니 추천 모델 개발. 매장 PC의 추천 기능 구현, 팀 개발 규칙과 자동 검사 환경 정리 |
| 이지우 ([@zzziwoo0120](https://github.com/zzziwoo0120)) | 연합학습 | 매장과 서버 사이 데이터 형식 정의, 연합학습 서버와 클라이언트 개발. 매장별 학습 결과를 안전하게 모으는 기능 구현, 통합 테스트 |

발표 자료와 보고서는 셋이 함께 작성.

![프로젝트 수행 과정과 역할](docs/images/readme/timeline.png)

- 지도교수 권세진 교수님, 기업 멘토 박종일 상무님((주)하렉스인포텍)

## 개발

### 개발 시작

**사람과 에이전트 모두 [AGENTS.md](AGENTS.md)를 먼저 읽습니다.** 공통 규칙·소유권·검사 기준이 거기 있고, 도구별 지시 파일(`CLAUDE.md` 등)은 그 문서를 가리키는 포인터일 뿐입니다. 이후 순서는 [팀 시작 안내](docs/team/start.md) → 자기 역할 카드이며, 설계 문서를 미리 다 읽을 필요는 없습니다.

전체 목록은 **[문서 목차](docs/README.md)**에 있습니다.

- 처음 참여: [AGENTS.md](AGENTS.md) → [팀 시작 안내](docs/team/start.md) → 자기 역할 카드. 이 저장소의 `main`이 공동 기준이며 작업은 `commerce/a|b|c/<작업명>` 브랜치에서 하고 MR의 target은 `main`입니다.
- 설치·호출 규격: [개발 안내](docs/development.md).
- 설계 그림: [아키텍처](docs/design/architecture.md).
- 미확정 내용: [열린 구현 항목](docs/design/open-questions.md).

팀원과 개발 도구는 저장소의 같은 문서를 사용합니다. 별도 내부 ZIP은 필요 없습니다.

### 검사

Python 3.11 가상환경에서 개발 의존성을 준비한 뒤 프로젝트 루트에서 실행합니다.

```text
python -m pip install -r commerce/requirements-lock.txt
python -m commerce.tools.gate contracts
python -m commerce.tools.gate scaffold
python -m commerce.tools.gate docs
python -m commerce.tools.gate policy
python -m commerce.tools.gate business
python -m commerce.deploy.run_local --smoke --merchants 2
```

성공하면 종료 코드 0과 다음 형식의 요약이 출력됩니다. 개수는 실행 시 집계합니다.

```text
CONTRACTS OK: schemas=<n> fixtures=<n> failures=0
```

`contracts`는 입력 형태와 의미 규칙을, `scaffold`는 객체 연결을 검사합니다. `business`는 역할별 게이트(`a1`·`b1`·`b2`·`c1`)와 통합 게이트(`g2`·`g3`·`g4`)를 모두 돌려 실패가 없는지 봅니다. 게이트의 종료 코드 3은 구현된 검사는 통과했지만 남은 항목이 있다는 뜻이고, 남은 항목은 출력에 나옵니다. 로컬 smoke는 서비스를 기동했다가 종료합니다. 이 검사들은 모델 품질이나 실데이터 보호를 증명하지 않습니다.

### 구성

```text
├── .gitlab/                     MR · 이슈 템플릿
├── .gitlab-ci.yml               CI 파이프라인 (job scaffold)
├── AGENTS.md                    에이전트 공통 규칙 · 기준 문서
├── CLAUDE.md                    AGENTS.md 포인터
├── README.md                    프로젝트 소개 · 시작 안내
│
├── docs/                        설계 · 협업 문서
│   ├── README.md                문서 목차
│   ├── contracts.md             계약 목록 · 게이트 위치
│   ├── development.md           설치 · 호출 규격 · 모듈 대체 방법
│   ├── design/                  아키텍처 · 인터페이스 · 모델 · 데이터 · 평가
│   └── team/                    시작 안내 · 작업 규칙 · Git 규약
│       └── tasks/               역할 카드 A · B · C
│
├── commerce/                    프로젝트 코드
│   ├── apps/                A   키오스크 · POS · 사장님 화면 (buyer는 이전 버전)
│   ├── services/
│   │   ├── central_api/     A   중앙 공개 카탈로그
│   │   ├── merchant_api/    A   판매자 서비스
│   │   └── fl_coordinator/  C   라운드 집계 · 모델 배포
│   ├── packages/
│   │   ├── data_adapters/   B   두 출처 · live 입력 변환
│   │   ├── recommender/     B   NLP · 관계 · 추천 runtime
│   │   ├── contracts/       C*  스키마 · 픽스처 · 검증기 · 공용 ID
│   │   └── fl_client/       C   판매자 FL client
│   ├── evaluation/          B   화면 없는 학습 · 평가 실행기
│   ├── models/releases/     B   학습된 공통 base release 묶음
│   ├── deploy/              C   로컬 실행 런처
│   ├── tools/               C*  게이트 진입점
│   └── tests/e2e/           C   통합 검사
│
└── fedcommerce/                 이전 탐색 분석 · 참고용
```

`A` `B` `C`는 그 경로를 **작성하는** 담당입니다. 루트의 `.gitlab/`·`.gitlab-ci.yml`·AGENTS.md와 `docs/team/`의 프로세스 문서는 팀이 함께 유지합니다. `*`는 세 역할이 모두 쓰는 경로라, 바꿀 때 영향받는 역할을 MR에 @로 알리고 검토하는 AI가 그 역할의 사용 코드까지 확인합니다([Git 협업](docs/team/git-workflow.md) '누가 검토하나'). 예를 들어 계약은 C가 쓰지만 A·B가 그대로 쓰기 때문에, C가 바꿀 때는 A·B에 알리고 A·B의 사용 코드까지 검토받습니다. 이것은 팀 약속이며 GitLab Free는 승인을 강제하지 않습니다. GitLab이 막는 것은 [Git 협업](docs/team/git-workflow.md) 'CI와 저장소 설정'에 있습니다.

소유 경로의 기준은 [작업 규칙](docs/team/working-agreement.md) §1입니다. 다른 역할이 쓰는 계약·동작과 requirements·lock·CI·검사 도구를 바꿀 때 누구에게 알리고 무엇을 확인하는지는 [Git 협업](docs/team/git-workflow.md) '누가 검토하나'에 있습니다.

기존 Graph-FL 연구는 Git 이력에 보존합니다. [fedcommerce/](fedcommerce/README.md)의 이전 탐색 분석 스크립트는 B의 출발점으로만 공개한 참고 자료이며 현행 계약을 따르지 않고 게이트 대상도 아닙니다.

원자료·개인별 파생 데이터·DB·인증 정보는 저장소에 포함하지 않습니다. 모델 파일은 `commerce/models/releases/` 아래에 공개 데이터(Instacart 2017, DHRD Stockholm)로 학습한 공통 base release 묶음만 출처 기록과 함께 둡니다. 이 묶음도 GitHub 공개 저장소로 복사됩니다. 가중치에는 원자료 행이 없고, 데이터 이용 조건(Instacart "as-is, 비상업적 사용", DHRD MIT)에 맞는 비상업 학교 과제라서 허용합니다. Dunnhumby로 학습한 모델은 두지 않습니다([데이터](docs/design/data.md) §6).

## 개발 기록

2026년 10월 팀원의 GitHub 계정에 문제가 생겨 GitLab으로 옮겨 작업을 마치고, 완성본을 이 저장소로 옮김. 그 기간의 MR 목록은 [개발 기록](docs/history/gitlab-mr-log.md).

작업은 gitlab.com의 비공개 그룹 저장소 https://gitlab.com/JeonYeoGyeong/2026-1-CECD1-3-JeonYeoGyeong-11 에서 합니다. **최종 제출은 GitHub 공개 저장소 CSID-DGU/2026-1-CECD1-3-JeonYeoGyeong-11입니다.** GitLab `main`을 push mirror로 GitHub `main`에 계속 복사하므로, GitHub에서는 PR을 열거나 직접 push하지 않습니다. 2026-10-13까지의 PR·이슈 기록은 GitHub에 그대로 남아 있습니다([작업 규칙](docs/team/working-agreement.md) §7).

## 참고

- HAREX GCI: 메뉴 이름의 의미 벡터로 여러 매장을 함께 학습하는 선행 연구(AAAI 2024). 이 저장소의 HAREX 방식은 공개 논문을 다시 구현한 것으로, 실제 HAREX 시스템이 아님.
- Delivery Hero Recommendation Dataset (MIT), Meituan Takeout Recommendation Dataset (CC BY 4.0), Instacart Market Basket Analysis (비상업 이용).
