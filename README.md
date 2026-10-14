# 연합 커머스 플랫폼

판매자별 거래 데이터를 로컬에 보관하면서 공통 추천 모델을 학습하는 팀프로젝트입니다. 서로 다른 상품 목록을 가진 판매자와 구매 이력이 없는 신상품을 대상으로 추천·학습·서비스 연결을 검증합니다.

작업은 gitlab.com의 비공개 그룹 저장소 https://gitlab.com/JeonYeoGyeong/2026-1-CECD1-3-JeonYeoGyeong-11 에서 합니다. **최종 제출은 GitHub 공개 저장소 CSID-DGU/2026-1-CECD1-3-JeonYeoGyeong-11입니다.** GitLab `main`을 push mirror로 GitHub `main`에 계속 복사하므로, GitHub에서는 PR을 열거나 직접 push하지 않습니다. 2026-10-13까지의 PR·이슈 기록은 GitHub에 그대로 남아 있습니다([작업 규칙](docs/team/working-agreement.md) §7).

## 현재 상태

현재 구현된 범위는 **JSON 계약 스키마·검증기, A/B/C 공통 Python 인터페이스와 서비스 기동 뼈대**입니다. 구매·판매 서비스, 추천 모델 학습, 연합학습과 보호 집계는 개발 예정이며 성능·보안 검증이 완료된 상태가 아닙니다.

## 목표 구조

```mermaid
flowchart LR
  Buyer[구매자] --> Seller[판매자 서비스]
  Seller --> Local[(로컬 주문·고객 이력)]
  Local --> Recommend[로컬 추천·학습]
  Recommend --> Seller
  Recommend --> Protect[보호된 모델 업데이트]
  Protect --> Aggregate[중앙 집계]
  Aggregate --> Model[공통 모델 배포]
  Model --> Recommend
  Seller -->|공개 상품 정보| Catalog[중앙 공개 카탈로그]
```

- **서비스:** 판매자별 주문 처리와 완료 거래 기록, 로컬 추천.
- **모델:** 고정 텍스트 표현과 로컬 구매 관계를 결합한 다음 구매 상품 예측.
- **학습:** 공통 추천 가중치의 연합학습과 판매자별 후반부 개인화.
- **데이터 경계:** 거래·고객 이력·특징은 로컬 보관. 최종 학습 경로에서는 개별 평문 업데이트를 중앙에 전달하지 않는 보호 집계를 목표로 합니다.

## 데이터와 평가 계획

Dunnhumby와 Instacart를 판매자 단위로 분할한 시뮬레이션을 사용합니다. 점포·가상 client 분할을 실제 독립 기업의 관측 자료라고 해석하지 않습니다. 두 출처 모두 식료품 중심이므로 모든 업종으로의 이전 효과를 가정하지 않습니다.

텍스트 기반 모델과 관계 결합 모델을 각각 학습하고 개인화 전후를 비교합니다. FL 효과는 같은 구조의 로컬 단독 학습과 비교하며, 신규 판매자와 구매 무이력 상품을 별도로 평가할 계획입니다. 초기 실행은 작은 고정 표본부터 시작합니다.

## 개발 시작

**사람과 에이전트 모두 [AGENTS.md](AGENTS.md)를 먼저 읽습니다.** 공통 규칙·소유권·검사 기준이 거기 있고, 도구별 지시 파일(`CLAUDE.md` 등)은 그 문서를 가리키는 포인터일 뿐입니다. 이후 순서는 [팀 시작 안내](docs/team/start.md) → 자기 역할 카드이며, 설계 문서를 미리 다 읽을 필요는 없습니다.

전체 목록은 **[문서 목차](docs/README.md)**에 있습니다.

- 처음 참여: [AGENTS.md](AGENTS.md) → [팀 시작 안내](docs/team/start.md) → 자기 역할 카드. 이 저장소의 `main`이 공동 기준이며 작업은 `commerce/a|b|c/<작업명>` 브랜치에서 하고 MR의 target은 `main`입니다.
- 설치·호출 규격: [개발 안내](docs/development.md).
- 설계 그림: [아키텍처](docs/design/architecture.md).
- 미확정 내용: [열린 구현 항목](docs/design/open-questions.md).

팀원과 개발 도구는 저장소의 같은 문서를 사용합니다. 별도 내부 ZIP은 필요 없습니다.

## 계약·뼈대 검사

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

이 검사는 입력 형태와 일부 의미 규칙을 확인합니다. 실제 주문 복구·모델 품질·보호 집계 동작을 검증하는 것은 아닙니다. `scaffold`는 객체 연결과 미구현 경계를 검사하고, 로컬 smoke는 health-only 프로세스를 기동했다가 종료합니다. 업무 게이트는 담당이 selfcheck를 추가하기 전까지 `NOT_IMPLEMENTED`와 종료 코드 3을 반환하고, `business`는 그중 실패가 없는지만 봅니다.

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
│   ├── apps/                A   구매자 · 판매자 화면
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

원자료·개인별 파생 데이터·DB·인증 정보는 저장소에 포함하지 않습니다. 모델 파일은 `commerce/models/releases/` 아래에 Instacart 2017로 학습한 공통 base release 묶음만 출처 기록과 함께 둡니다. 이 묶음도 GitHub 공개 저장소로 복사됩니다. 가중치에는 원자료 행이 없고, Instacart의 원 이용 조건("as-is, 비상업적 사용")에 맞는 비상업 학교 과제라서 허용합니다. Dunnhumby로 학습한 모델은 두지 않습니다([데이터](docs/design/data.md) §6). 구현이 진행되면 재현 방법과 측정 결과를 해당 변경과 함께 갱신합니다.
