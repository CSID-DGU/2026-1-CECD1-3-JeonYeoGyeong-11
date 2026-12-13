# 프로젝트 문서

이 디렉터리가 현재 설계와 협업의 기준이다. **별도 내부 ZIP 없이 저장소만으로 시작할 수 있다.** 과거 초안·전체 검토 이력·요청문 모음은 로컬 보관하며 현행 구현 지시로 사용하지 않는다.

## 처음 읽을 것

1. [공통 에이전트 지침](../AGENTS.md) → [팀 시작 안내](team/start.md) §0: 첫 읽기는 AGENTS.md, 자기 역할 카드, 이번 변경이 닿는 문서다.
2. 자신의 [A 플랫폼](team/tasks/A.md) / [B 데이터·모델](team/tasks/B.md) / [C FL·통합](team/tasks/C.md) 카드 하나.
3. 이번 작은 작업의 코드·계약·설계 절. 설치·검사 시 [개발 안내](development.md)를 참조한다.

아래 문서는 이번 변경이 닿을 때 읽는다. `docs/` 전체를 미리 읽을 필요는 없다. 이어가기에서는 바뀐 문서·변경 diff와 남은 작업을 확인한다.

## 현재 설계

| 문서 | 다루는 내용 | 주 독자 | 이전 문서명 |
| --- | --- | --- | --- |
| [아키텍처](design/architecture.md) | 그림·주문 흐름·중앙/판매자 데이터 경계 | 모두 | ARCHITECTURE |
| [인터페이스 계약](design/interfaces.md) | 주문/event·카탈로그·추천·FL 제출/배포 | 연결 담당 | CONTRACTS |
| [모델 경계](design/model.md) | NLP·관계·공유 가중치·개인화·동시성 | B, C | MODEL_BOUNDARY |
| [데이터](design/data.md) | 출처 한계·전처리·텍스트·합성 fixture | B | DATA |
| [평가](design/evaluation.md) | 시점·두 콜드스타트·기준선·지표 | B | EVALUATION |
| [독립 모델 실험](design/model-lab.md) | 화면 없는 학습·checkpoint·초기 release | B, C | LAB_WORKFLOW |
| [모델 비교](design/comparison.md) | T-G/R-G/T-P/R-P·동일 snapshot 시연 | A, B | COMPARISON |
| [NLP 인코더 선정](design/nlp-encoder.md) | 인코더 ID·revision·길이·측정 근거 | B, C | 새 문서 |
| [보호 집계 선정](design/secure-aggregation.md) | 후보 비교·프로토타입 측정·한계, 채택 결론은 D0026 | C | 새 문서 |
| [B 결과 요약](design/results.md) | B 산출물·주요 결과·한계·인계 | 넘겨받는 사람, 모두 | 새 문서 |
| [채택한 설계 결정](design/decisions.md) | D0017부터의 결정(빈 번호 있음) 및 초기 공통 코드의 선택 이유 | 필요한 경우 | 현행 결정 요약 |
| [열린 구현 항목](design/open-questions.md) | 미확정 부분·담당·완료 증거 | 해당 담당 | 현행 검토 항목 |

본문의 CONTRACTS/MODEL_BOUNDARY 등 약칭은 위 공개 문서를 가리킨다. JSON 필드/타입은 [스키마와 검사](contracts.md), Python 호출은 `commerce/packages/contracts/ports.py`와 `types.py`를 기준으로 한다. 기술 설명과 코드가 충돌하면 관련 소비자가 함께 수정한다.

## 팀 운영

- [분업·런타임·완료 기준](team/working-agreement.md): 소유 경로·DB·포트·환경변수·게이트.
- [Git 협업](team/git-workflow.md): 브랜치·변경 확인·작은 MR·검토·병합.
- [개발 도구 공통 지침](../AGENTS.md): 에이전트도 같은 계약·소유권·검사를 사용한다.

## 구현 상태와 저장소 범위

주문·추천·학습·합성 데이터 보호 집계는 구현돼 있고, 실데이터 보호 라운드와 중앙 공개 목록은 아직이다. 요약은 [README](../README.md) '현재 상태'에 있다. 설계 문서에는 목표 설계도 섞여 있으므로 완료 여부는 코드·게이트·MR 결과로 판단한다.

저장소에는 코드·현행 설계·합성 계약 예제·점포 ID만 있는 작은 기준 roster를 둔다. 작업 저장소는 GitLab 비공개 프로젝트이지만 `main`은 최종 제출용 GitHub 공개 저장소로 복사되므로, `main`에 들어간 파일은 공개된다고 보고 둔다([작업 규칙](team/working-agreement.md) §7). 원자료·고객별 배정/파생물·DB·인증 정보는 제외한다. 모델 파일은 `commerce/models/releases/` 아래에 공개 데이터(Instacart, DHRD Stockholm)로 학습한 공통 base release 묶음만 출처 기록과 함께 둔다(근거는 [데이터](design/data.md) §6). 논문 PDF와 분석 결과물(`fedcommerce/out/`)도 제외한다.

B가 어댑터를 처음부터 재작성하지 않도록 이전 탐색 분석 스크립트만 [fedcommerce/](../fedcommerce/README.md)에 함께 둔다. 현행 계약을 따르지 않는 참고 자료이며 게이트 대상이 아니다. 원자료 없이는 실행되지 않는다.
