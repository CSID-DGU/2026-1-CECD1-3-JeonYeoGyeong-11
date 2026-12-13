# 연합 커머스 플랫폼

매장마다 주문 기록을 자기 PC에 둔 채 공통 추천 모델을 함께 학습하는 팀프로젝트입니다(플랫폼 이름: 오이시장). 손님이 키오스크나 POS에서 메뉴를 담으면 같이 고를 메뉴를 추천합니다. 키오스크와 POS 주문에서는 손님의 개인정보를 받지 않습니다.

작업은 gitlab.com의 비공개 그룹 저장소 https://gitlab.com/JeonYeoGyeong/2026-1-CECD1-3-JeonYeoGyeong-11 에서 합니다. **최종 제출은 GitHub 공개 저장소 CSID-DGU/2026-1-CECD1-3-JeonYeoGyeong-11입니다.** GitLab `main`을 push mirror로 GitHub `main`에 계속 복사하므로, GitHub에서는 PR을 열거나 직접 push하지 않습니다. 2026-10-13까지의 PR·이슈 기록은 GitHub에 그대로 남아 있습니다([작업 규칙](docs/team/working-agreement.md) §7).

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

## 구조

```mermaid
flowchart LR
  Guest[손님] -->|메뉴 담기| Store[매장 키오스크 · POS]
  Store --> Local[(매장 PC의 주문 기록)]
  Local --> Recommend[매장 안 추천 · 학습]
  Recommend -->|같이 고를 메뉴| Store
  Recommend -->|가려진 업데이트| Aggregate[중앙 집계]
  Aggregate -->|새 공통 모델| Recommend
```

- **서비스:** 매장마다 주문을 처리하고 완료된 주문을 자기 PC에 남깁니다. 추천도 그 PC에서 계산합니다.
- **모델:** 메뉴 이름의 텍스트 벡터와 그 매장의 주문 통계로, 담은 메뉴에 더할 메뉴를 고릅니다([모델 경계](docs/design/model.md) §9).
- **학습:** 여러 매장이 공통 가중치를 연합학습으로 만듭니다. 매장별 개인화 장치도 있지만 모델 G에서는 기본으로 끕니다.
- **데이터 경계:** 주문 기록과 특징은 매장 PC를 떠나지 않습니다. 보호 라운드에서 중앙은 매장별 업데이트가 아니라 합만 봅니다.

## 데이터와 평가

- **키오스크 모델 G:** 공개 배달 주문 데이터 DHRD의 스톡홀름 매장으로 학습했습니다. 근거 숫자는 [결과 요약](docs/design/results.md) §6에 있습니다.
- **실험실 비교:** Instacart와 Dunnhumby를 판매자 단위로 나눈 시뮬레이션입니다. 나눈 판매자를 실제 독립 기업의 자료로 해석하지 않으며, 식료품 중심이라 모든 업종으로 일반화하지 않습니다.
- **시연 매장:** 식당 6곳의 메뉴와 주문은 모두 만든 데이터입니다. 실제 결제는 없습니다.

## 시연 실행

- 식당 6곳의 POS·키오스크·사장님 화면: [시연 순서](commerce/services/merchant_api/DEMO.md) 0절.
- 모델 설치: [모델 release](commerce/models/releases/README.md) '설치'. 키오스크 추천에는 `dhrd-se-g-fit76-s0`(`kiosk_cart`)이 필요합니다. 없으면 같이 팔린 횟수로 추천합니다.
- 합성 데이터 연합학습과 전체 흐름 리허설: [로컬 실행](commerce/deploy/README.md). 아래 명령은 작은 모델로 보호 라운드를 두 번 돌리고 전체 흐름을 확인합니다.

```text
python -m commerce.deploy.fl_demo --mode protected --rounds 2 --rehearse
```

## 개발 시작

**사람과 에이전트 모두 [AGENTS.md](AGENTS.md)를 먼저 읽습니다.** 공통 규칙·소유권·검사 기준이 거기 있고, 도구별 지시 파일(`CLAUDE.md` 등)은 그 문서를 가리키는 포인터일 뿐입니다. 이후 순서는 [팀 시작 안내](docs/team/start.md) → 자기 역할 카드이며, 설계 문서를 미리 다 읽을 필요는 없습니다.

전체 목록은 **[문서 목차](docs/README.md)**에 있습니다.

- 처음 참여: [AGENTS.md](AGENTS.md) → [팀 시작 안내](docs/team/start.md) → 자기 역할 카드. 이 저장소의 `main`이 공동 기준이며 작업은 `commerce/a|b|c/<작업명>` 브랜치에서 하고 MR의 target은 `main`입니다.
- 설치·호출 규격: [개발 안내](docs/development.md).
- 설계 그림: [아키텍처](docs/design/architecture.md).
- 미확정 내용: [열린 구현 항목](docs/design/open-questions.md).

팀원과 개발 도구는 저장소의 같은 문서를 사용합니다. 별도 내부 ZIP은 필요 없습니다.

## 검사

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

## 구성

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
