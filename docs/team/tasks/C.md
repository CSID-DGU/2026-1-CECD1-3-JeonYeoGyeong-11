# C 작업 카드 — 계약·FL·통합
GitLab 사용자명: 이전 뒤 적는다 (GitHub: ziwoo0120, 이전 jiwoo0120·zzziwoo0120) ([작업 규칙](../working-agreement.md) §1) · 실행 기준 [D0017~D0021](../../design/decisions.md) · 약어는 [팀 시작 안내](../start.md) §5

## 목표와 소유
A/B가 독립 구현해도 연결되는 계약과 실행 환경을 제공하고 최종 개별 업데이트 보호 집계를 완성한다.
소유: commerce/packages/contracts/, commerce/packages/fl_client/, commerce/services/fl_coordinator/, commerce/deploy/, commerce/tools/, commerce/tests/e2e/.
첫 읽기는 [팀 시작 안내](../start.md) §0에 따라 AGENTS.md, 이 카드, 이번 변경이 닿는 문서다. 아래는 기능별로 볼 곳이다: 환경·게이트는 [작업 규칙](../working-agreement.md), 집계·배포는 [인터페이스 계약](../../design/interfaces.md), 실제 모델 연결은 [모델 경계](../../design/model.md) §4~8, 보호 전제는 [아키텍처](../../design/architecture.md).
지속 작업: [Git 협업](../git-workflow.md)에 따라 작업별 브랜치와 Draft MR을 사용한다. 시작 때 B의 manifest/학습 API와 A의 실행 훅 변경을 확인한다. CI(`.gitlab-ci.yml`)를 바꾸거나 사람이 GitLab 보호 설정을 바꾸면 같은 MR에서 [Git 협업](../git-workflow.md) 'CI와 저장소 설정' 절을 갱신한다. 보호 설정은 사람이 웹에서 바꾸고 에이전트는 설정 API를 부르지 않는다. 설정값을 읽는 것만으로 강제된다고 적지 않고 실제로 막히는지 확인한다.

## 첫 작업 두 갈래
아래는 피드백을 거쳐 나눠 수행할 초기 순서다. 먼저 [팀 시작 안내](../start.md)의 C 첫 작업을 확인하고, 전체 coordinator와 보호 집계를 한 번에 구현하지 않는다.

1. contracts 게이트와 fixture를 확인하고 합성 stub trainer로 round → 제출 → 균등 평균 → release를 연결한다. stub trainer(가짜 B runtime)는 `commerce/tests/e2e/`에 두고 자기 `create_client`에 직접 넘긴다. A의 `build_context`는 거치지 않는다([개발 안내 §상대 모듈을 대체하는 방법](../../development.md#상대-모듈을-대체하는-방법)). c1에만 쓰는 검증 코드(npz 길이·해시, 라운드 상태)도 `fl_coordinator/`·`fl_client/` 아래 둔다. `contracts/`는 세 역할이 함께 쓰는 계약이라 바꿀 때마다 A·B를 MR에 @로 알리고 검토하는 AI가 A·B의 사용 코드까지 확인해야 하므로, A·B도 쓰는 것만 둔다. 더미 tensor는 `shared_model_manifest.v1/valid/dummy_tensors_for_round_bringup.json` fixture의 이름·shape를 기준으로 만든다. 그 fixture의 `manifest_hash`는 형태 예시이므로 `ids.manifest_hash`로 다시 계산한다.
2. 동시에 최종 보호 집계 구현의 타당성을 먼저 확인한다. 허용하는 구현 범위와 이탈 허용 0은 [결정](../../design/decisions.md) D0021이다. 기존 검증된 구현·정확한 버전·환경 호환·위협 가정·참여 하한(이탈 허용 0)·메시지·양자화·실패 조건을 작은 예제로 검토한다.

보호 방식 선정 기록은 C 첫 산출물이다. 조사 내용은 `docs/design/` 아래 새 문서에 두고, 채택 결론은 사람이 결정한 뒤 [결정 요약](../../design/decisions.md)에 D 번호로 올린다. G3까지 다 만든 뒤 처음 검토하지 않는다. 선정 전에도 합성 평문 c1과 A/B 계약 작업은 진행 가능하다.
라이브러리 미지원/예산 초과면 근거와 대안을 팀에 보고한다. “메모리만 썼으므로 안전”으로 목표를 낮추지 않는다.

## c1 산출물
- Bearer seller 인증(인증 실패는 401 `UNAUTHENTICATED`, D0031), round config, round_submission/npz 검증, 재시도 멱등성. FL client의 합성 평문 활성화는 합성 입력 확인 파일이 있을 때만이다(D0025).
- 사전 고정 cohort 전원 완료 또는 전체 폐기. 지각 이월 없음.
- 실제 npz 전송 길이/해시와 개별 tensor 크기를 구분한 제한.
- immutable model release, latest/manifest/weights, 신규 판매자 설치.
- coordinator 재시작 시 진행 합성 라운드 폐기, 개별 delta 미저장.

더미 평균 검증 c1과 B 실모델 g3를 구분한다. G3에는 미참여·비중복 카탈로그의 네 번째 판매자가 필요하다.

## 통합 실행
run_local.py와 호환 의존성·환경 예제를 소유한다. 중앙/coordinator/판매자 health를 순서대로 확인하고 종료를 처리한다.
판매자별 origin을 분리하고 루프백 해석·쿠키 범위를 확인한다. REGISTRY_DIR는 디렉터리, AUTH_FILE은 파일.
A는 lifespan hook, B는 runtime API를 제공한다. C가 다른 소유자의 DB를 직접 변경하지 않는다.

[독립 모델 실험](../../design/model-lab.md)과 D0018에 따라 집계 모듈을 HTTP 앱과 분리하고 B의 실험 실행기에서도 재사용한다. 초기 학습 release의 로컬 import/검증/registry 등록을 제공한다. G4 보호 모듈 테스트는 A 화면 없이 합성 입력으로 실행할 수 있으며, 서비스 전체 비잔류는 A 연결 후 추가 검사한다.

## 공통 모델과 개인화 분리
D0019/[모델 비교](../../design/comparison.md)을 따른다. FL_MODEL_VARIANT는 한 실행 동안 고정하고 text_only/text_relation/kiosk_cart(키오스크 모델 G, D0038·D0039)마다 registry·라운드·인증 설정을 분리한다. text_only/text_relation 비교는 먼저 순차 실행하고 두 공통 release를 판매자에 미리 설치한다. shape가 같더라도 architecture/variant가 다른 제출은 c1에서 거부한다.
B train_round는 round_config의 공통 base에서 시작해야 한다. C는 B의 서빙 state_dict나 개인화 경로를 읽어 제출물을 만들지 않는다. 개인화 결과·개별 검증 결과·로컬 식별자는 중앙 등록/집계 대상이 아니다.
새 공통 버전 설치 후 옛 개인화 사용 중단과 새 base에서의 재개를 g3에서 B와 확인한다. A 비교 화면에 필요한 metadata는 판매자 내부 반환 객체이며 중앙 수집 API를 추가하지 않는다.

## G4 완료 조건
선정 기록 → 보호 프로토콜 schema/fixture → 합성 보호 집계 → 실패/재시도 검사 → 실제 데이터 경로 활성화 순서다.
중앙이 개별 평문 delta/loss를 읽지 않음, min 참여와 이탈 조건, round/model 일관성, replay/중복 거부, 비밀 폐기, 같은 cohort 결과의 반복 부분 공개 방지, 양자화 오차를 확인한다.
고객 거래가 중앙 HTTP/log/temp/DB에 없는지도 A/B와 함께 확인한다.
프로토콜이 보장하지 않는 악성 서버/공모/최종 모델 추론은 결과에 한계를 명시한다.
보호 집계·암호 코드(G4: FL_MODE=protected 보호 집계 코드, cryptography를 쓰는 코드, FL 보호 설정 기본값, g4 selfcheck)를 바꾸는 MR은 AI 검토에 더해 작성자와 다른 역할의 사람 한 명(C가 쓴 MR이면 A 또는 B)이 확인하고 MR의 Approve를 눌러야 병합한다([Git 협업](../git-workflow.md) '누가 검토하나').


공통 시작점: [팀 시작 안내](../start.md). 최초에 담당 카드와 해당 계약을 읽고, 이어갈 때는 관련 diff·검사·남은 작업만 확인한다.
