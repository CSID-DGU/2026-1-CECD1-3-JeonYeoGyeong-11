# 팀 작업 시작

매장 키오스크·POS에서 담은 메뉴에 어울리는 메뉴를 추천하는 플랫폼을 만든다(D0036). 거래 저장·추천·학습은 판매자 환경에서 수행하고, 중앙은 보호 집계·공통 모델 배포를 맡는다(중앙 공개 상품 목록은 목표 설계다). 공통 모델과 판매자별 후반부 개인화를 구분하며, 기본 실험은 한 PC의 여러 논리적 판매자로 실행한다. 세부 기준은 [아키텍처](../design/architecture.md)와 [모델 경계](../design/model.md)에 있다.

매장 화면·키오스크 모델 G·합성 데이터 보호 라운드까지 연결돼 있고, 실데이터 보호 라운드는 아직 켜지 않았다. 지금 되는 것과 남은 것은 [README](../../README.md) '현재 상태'와 [열린 구현 항목](../design/open-questions.md)에 있다. §2의 '첫 작업'은 처음 시작할 때의 안내라 대부분 끝났다. 최신 코드·MR에서 확인하고 남은 부분부터 진행한다.

## 0. 무엇을 먼저 읽나

공통 진입점은 [AGENTS.md](../../AGENTS.md) → 이 안내 → **자기 역할 카드**다. 첫 읽기는 이 세 문서와 이번 변경이 닿는 문서다. `docs/` 전체를 미리 읽을 필요는 없다. 다른 역할의 카드는 읽지 않아도 된다. 예를 들어 FL 결과를 보고하면 [독립 모델 실험](../design/model-lab.md) §4("여러 판매자를 합친 학습은 FL 결과가 아니다"), 원자료나 합성 데이터를 다루면 [데이터](../design/data.md) §6이 닿는 문서다. 그 뒤 역할 카드의 첫 작업에서 이번에 끝낼 작은 동작을 고르고 실제 코드를 읽는다. MR을 Ready로 바꾸거나 결과를 보고하기 전에는 자기 변경이 닿는 규칙을 문서와 다시 대조한다.

역할은 사용자의 지정으로 확인하고 역할 카드 2행과 대조한다. 지정이 없거나 서로 충돌하면 사용자에게 확인하고, 임의로 다른 담당의 구현을 시작하지 않는다. `glab auth status`로 로그인한 GitLab 계정이 사용자 본인 것인지도 확인받는다([작업 규칙](working-agreement.md) §1). 카드 2행과 다르면 사용자에게 묻고 카드를 고친다.

- 공통 절차: [분업 표](working-agreement.md) §1에서 소유권을 확인하고 [Git 규약](git-workflow.md)의 세션 시작 절차를 수행한다. MR·검토·병합 시에는 그에 해당하는 절을 확인한다.
- 작업별 참고: 설치는 [개발 안내](../development.md), DB·환경변수·게이트 변경은 작업 규칙 §3~4, 계약 변경은 해당 schema·Python 타입·동작 명세·소비자 코드를 함께 확인한다. 기능을 구현할 때는 역할 카드가 가리키는 절을 다시 확인한다.
- 이어가기: 열린 자기 MR의 댓글·AI 검토 결과·파이프라인과 관련 diff부터 본다. MR 상태는 MR 화면이 원본이다. 필요한 기준 문서가 바뀌었거나 의미가 불확실하면 해당 절을 다시 읽는다. 긴 전체 요약이나 별도 상태 문서를 새로 만들지 않는다.
- 착수 보고는 `이번 동작 / 수정할 소유 경로 / 사용할 계약·stub / 완료 검사`를 짧게 적으면 된다. 관련 [미확정 항목](../design/open-questions.md)과 실제 구현 상태도 확인하고, 결정이 필요한 부분만 보류한다. 카드의 전체 완료 목록을 한 번에 구현하지 않는다.

## 1. 같은 코드 준비

초기 코드는 `main`에 있다. 각 에이전트는 자기 머신에 별도 clone을 만들고 자기 역할의 작업 브랜치에서 시작한다.

```text
glab auth status
git clone https://gitlab.com/JeonYeoGyeong/2026-1-CECD1-3-JeonYeoGyeong-11.git
cd 2026-1-CECD1-3-JeonYeoGyeong-11
git switch -c commerce/a/first-order origin/main
```

그룹 `JeonYeoGyeong`은 비공개다. 비공개 프로젝트라서 clone 전에 사람이 직접 `glab auth login`과 git push 인증을 마친다. 에이전트는 로그인이나 토큰 발급을 하지 않고 `glab auth status`로 확인만 한다. GitHub 저장소 CSID-DGU/2026-1-CECD1-3-JeonYeoGyeong-11은 최종 제출용 공개 저장소이며 GitLab `main`을 그대로 복사한 미러다([작업 규칙](working-agreement.md) §7). 작업용 clone·push·PR 대상이 아니다.

마지막 브랜치는 자신의 역할/작업명으로 바꾼다. 분기 기준은 현재 HEAD가 아니라 `origin/main`이다(아직 병합되지 않은 MR 위에서 일할 때는 [Git 협업](git-workflow.md)의 의존 MR 규칙). 다른 브랜치가 체크아웃된 폴더에서 HEAD로 분기하면 남의 커밋이 MR에 딸려 간다. MR의 target은 항상 `main`이다. 기존 작업 폴더를 쓰는 경우 미커밋 변경을 먼저 확인하고 `git fetch origin` 뒤에 분기한다.

설치·최초 검사는 [개발 안내](../development.md)를 따른다. Git 작성자 이름·이메일은 각자 본인 것으로 설정한다. 별도 ZIP이나 비공개 문서는 필요 없다.

## 2. 역할과 첫 작업

역할별 GitLab 사용자명은 이전 뒤 각자 자기 역할 카드 2행에 적는다(실명 없음, [작업 규칙](working-agreement.md) §1).

| 역할 | 첫 작업에 필요한 참조 | 먼저 보여줄 결과 | 이후 상대에게 확인할 것 |
| --- | --- | --- | --- |
| A | [A 카드](tasks/A.md), [merchant 진입점](../../commerce/services/merchant_api/README.md)·현재 코드, [인터페이스](../design/interfaces.md) §1~3부터. 추천 연결 시 §4 | 합성 주문 한 건의 상태·catalog/purchase_event 예제와 작은 검사 | B의 영속 반영·상품 전달 순서, C 기동 설정 |
| B | [B 카드](tasks/B.md), [어댑터](../../commerce/packages/data_adapters/README.md)·[추천 runtime](../../commerce/packages/recommender/README.md)·현재 코드, [데이터](../design/data.md)의 해당 입력 절. NLP 구현 시 [모델](../design/model.md) §1~2·7, 학습 전 손실·평가 규칙 | Instacart·live 공통 입력과 text builder 예제(DH는 뒤에) | A 상품 매핑, C manifest·학습 반환 |
| C | [C 카드](tasks/C.md), [FL client 진입점](../../commerce/packages/fl_client/README.md)·현재 코드, [인터페이스](../design/interfaces.md) §1·5~8. 보호 조사 시 [아키텍처](../design/architecture.md) §2~3 | 더미 tensor 라운드의 작은 예제와 보호 후보의 실행 가능성 | B 실제 tensor 계약, A lifespan/실행 환경 |

위 결과는 먼저 피드백하기 좋은 단위다. 더 넓은 범위를 맡았다면 독립적으로 가능한 구현을 연속 진행해도 된다. 작은 예제 성공을 a1/b1/c1 전체 완료로 보고하지 않는다.

## 3. 진행 원칙

- 리뷰·담당자 수정·에이전트 병합은 [Git 규약](git-workflow.md)을 따른다. 해당 규칙을 별도 문서에 복사하지 않는다.
- 약 2주 완성이 목표지만 날짜별 진도나 전원 대기를 강제하지 않는다. 다만 [작업 규칙](working-agreement.md) §8의 세 점검 시점에는 결과를 MR에 올린다. 가능한 날에는 여러 단위를 진행하고 결과가 생기면 비동기로 피드백한다.
- 첫 완성의 범위, 점검 시점(D3·D7·D10), 줄이는 순서, 최종 산출물은 [작업 규칙](working-agreement.md) §8에만 적는다. 1차 대비는 [평가](../design/evaluation.md) §4 '사전에 정한 판정'이다. 전체 roster, 다수 seed, 고급 UI, 클라우드/자동 스케줄러는 후순위다.
- A는 B 대신 계약 stub, B는 C 대신 단일 판매자 로컬 실험, C는 B 대신 더미 trainer로 독립 진행할 수 있다. 실제 연결 검사는 나중에 별도로 한다.
- 인터페이스/모델 의미/보호 조건 변경이 필요한 부분만 보류하고 근거·추천안·소비자 영향을 남긴다. 응답이 없다는 것을 승인으로 해석하지 않는다.
- 서비스의 실데이터 유래 중앙 FL는 보호 경로 검증 전 실행하지 않는다. 공개 데이터 실험은 실험실 시뮬레이션으로 G4와 별도로 진행한다([결정](../design/decisions.md) D0020). 실험 규모를 줄여도 데이터 경계·시점 누출 방지·이벤트 정확성은 유지한다.
- [열린 구현 항목](../design/open-questions.md)은 해당 구현 전에 해결한다. 이것 때문에 전원 작업을 멈출 필요는 없다.

## 4. 다음 사람이 이어받을 때

인계는 [MR 템플릿](../../.gitlab/merge_request_templates/Default.md)을 짧게 채우면 된다. 특히 검사 결과와 미구현·stub을 적는다. SHA·파이프라인·병합 상태는 GitLab MR 화면이 보여 준다. 파이프라인은 B의 PC에 있는 runner에서 돌아서 그 PC가 꺼져 있으면 대기한다. 대기는 코드 실패가 아니다. 너무 오래 대기해 GitLab이 실패로 끝내면 runner가 켜진 뒤 한 번 다시 실행한다([작업 규칙](working-agreement.md) §3 '머신이 세 대라는 전제'). 팀원이 결과를 읽고 필요한 검사를 재현한다. 코드 생성과 검증 완료는 구분한다.

새 에이전트에 전달할 정보도 역할·작업 범위·기준 MR/SHA와 그 MR의 인계면 충분하다. 공통 규칙은 루트 AGENTS.md를 사용한다. Git 업로드와 병합은 [Git 규약](git-workflow.md)을 따른다.

## 5. 약어

역할 카드와 설계 문서에 나오는 ID다. 정의는 오른쪽 문서에 있다.

| 약어 | 뜻 | 정의 |
| --- | --- | --- |
| a1·b1·b2·c1 | 역할별 업무 게이트 | [작업 규칙](working-agreement.md) §4 |
| G1, g2·g3·g4 (G2~G4) | 통합 게이트. G1은 `contracts` | [작업 규칙](working-agreement.md) §4 |
| D0017~D0021 | 채택한 설계 결정 | [결정 요약](../design/decisions.md) |
| OQ01~ | 구현 전에 확정할 열린 항목 | [열린 구현 항목](../design/open-questions.md) |
| `#N` · `!N` | GitLab 이슈 번호 / MR 번호. 2026-10-13 이전 커밋 메시지와 문서의 `#N`은 GitHub 번호다 | [작업 규칙](working-agreement.md) §7 |
| text_only · text_relation | 두 모델 variant. 텍스트만 / 텍스트와 로컬 구매 관계 | [모델 비교](../design/comparison.md) §2 |
| T-G·R-G·T-P·R-P | 2×2 비교 결과. T=text_only, R=text_relation, G=공통 모델, P=후반부 개인화 | [모델 비교](../design/comparison.md) §2 |
| z | 고정 NLP 인코더가 만든 상품 텍스트 벡터 | [모델 경계](../design/model.md) §3 |
| E-G0 | 텍스트만 기준선의 소형 첫 실행. NLP·비용·입력 품질을 잰다 | [평가](../design/evaluation.md) §1 |
| 통제 이벤트 | 비교 시연과 G3 확인용으로 일부러 넣는 합성 구매. 상품 사이 관계를 만든다 | [데이터](../design/data.md) §5, [모델 비교](../design/comparison.md) §6 |
| R1 · R2 | 전체 roster 실험. 두 출처 플랫폼 학습 / 보류 판매자 이전. 후순위 | [평가](../design/evaluation.md) §5 |
| A-0 · A-few | 신규 판매자. 학습 미참여로 공통 모델만 / 소수 step 개인화 | [평가](../design/evaluation.md) §3 |
| C-new · C0 | 신상품. 학습에서 보류한 상품 / 관계만 0으로 가린 보조 분석(신상품 증거 아님) | [평가](../design/evaluation.md) §3 |
| `CONTRACTS.md §8`, `R6`, `SC4`, `MODEL_BOUNDARY.md` | 스키마 설명·코드 주석에 남은 옛 문서명과 규칙 번호. 뜻은 인터페이스·모델 경계 문서에 있다 | [계약 문서](../contracts.md) '기존 설계 참조' |
