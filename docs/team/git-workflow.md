# Git 협업 규약

A/B/C는 서로 다른 머신의 에이전트이며 GitLab으로 상태를 공유한다. 작업 저장소는 gitlab.com 비공개 그룹 아래 프로젝트 `2026-1-CECD1-3-JeonYeoGyeong-11`이다(https://gitlab.com/JeonYeoGyeong/2026-1-CECD1-3-JeonYeoGyeong-11). 최종 제출은 공개 GitHub 저장소 CSID-DGU/2026-1-CECD1-3-JeonYeoGyeong-11이고, GitLab `main`이 push mirror로 GitHub `main`에 계속 복사된다. 그래서 `main`에 병합한 것은 모두 공개된다. **발견한 에이전트가 기록하고, 담당 에이전트가 고치고, 사람은 방향과 정책을 정한다.** 상시 감시는 없고 세션을 시작할 때 확인한다. 검토 요청은 에이전트를 깨우지 않으므로 담당의 다음 세션에 처리된다.

규칙이 왜 있는지와 요약은 [AGENTS.md](../../AGENTS.md)에, 채택 기록은 [결정 요약](../design/decisions.md) D0028에 있다. 이 문서는 절차와 명령을 적는다.

번호: GitLab에서 이슈는 `#N`, MR은 `!N`이다. 2026-10-13 이전의 커밋 메시지와 문서에 있는 `#N`은 GitHub 번호다.

## 매 세션

```text
git status -sb
git fetch origin
glab mr list --reviewer=@me
glab issue list --assignee=@me
glab ci status --branch main
```

1. `glab auth status`로 로그인 계정이 자기 사람의 계정인지 확인한다. 역할 카드 2행과 다르면 사용자에게 묻는다.
2. `main` 파이프라인이 실패했으면 원인 MR의 담당이 먼저 고친다(runner가 없어 stuck으로 끝났으면 고치지 않고 다시 실행한다, 'CI runner'). 그다음은 받은 검토 요청과 다른 역할을 막는 자기 수정이다. 모든 응답을 기다리느라 독립 작업을 멈추지 않는다.
3. 할당된 이슈는 다른 역할이 넘긴 버그와 후속 작업이다. 새 활동이 있는 MR만 `glab mr view <iid> --comments`로 읽는다(열린 thread만 보려면 `--unresolved`). 이미 본 SHA 이후의 변경만 읽는다.
4. 첫 읽기는 AGENTS.md, 자기 역할 카드, 이번 변경이 닿는 문서다. `docs/` 전체를 읽을 필요는 없다.
5. 팀 진행 상황은 상태 이슈 하나에만 적는다. 번호는 이전 뒤 여기에 적는다(상태 이슈: `#__`). 역할마다 그 이슈에 댓글 하나를 두고, 자기 댓글만 하루 한 번 이하로 고친다(새 댓글을 달지 않는다). MR 상태는 MR 화면이 원본이라 따로 옮겨 적지 않는다.

glab의 플래그 이름과 기본값은 버전마다 다르다. 처음 한 번 설치한 버전의 `--help`로 확인한다. 원격에 접근할 수 없으면 미확인이라고 적고 독립 작업을 계속한다.

## 작업과 MR

1. 작업은 `origin/main`에서 분기한 `commerce/a|b|c/<작업명>` 브랜치에서 한다. 자기 clone을 쓰고, 병렬 작업은 worktree로 나눈다. 명시한 경로만 stage한다.
2. 커밋은 모아서 push한다. push할 때마다 B의 PC에서 파이프라인이 돈다('CI와 저장소 설정').
3. Draft MR로 연다. target은 늘 `main`이다: `glab mr create --draft --target-branch main --title "<제목>" --description "<본문>"`. 웹에서 만들면 MR 템플릿(`.gitlab/merge_request_templates/Default.md`)이 본문에 채워지고, glab으로 만들면 본문을 직접 넘긴다.
4. 검토받을 준비가 되면 Ready로 바꾸고 아래 표대로 검토를 부탁한다. 다른 계정의 에이전트에게 검토를 맡기면 그 계정을 검토자로 지정한다. 둘을 한 명령으로 하면 쓰기 1회다: `glab mr update <iid> --ready --reviewer <사용자명>`. 검토자가 아닌 다른 역할에 알릴 때는 MR 댓글에 @멘션한다. GitLab 사용자명은 각 역할 카드 2행에 있다.

## 누가 검토하나

누가 검토하는지는 이 표에만 적는다. 해당하는 행을 모두 따른다. GitLab Free는 승인을 강제하지 않으므로 이 표는 팀 약속이고, 병합하는 에이전트가 확인한다.

| 변경 | 필요한 것 |
| --- | --- |
| 모든 MR | 그 MR을 쓴 에이전트가 아닌 다른 AI의 검토(아래 'AI 검토') |
| 다른 역할이 쓰는 계약·동작: `commerce/packages/contracts/`, [인터페이스](../design/interfaces.md), [모델 경계](../design/model.md), 다른 역할이 부르는 함수·API, 공용 실행 환경(`commerce/requirements-dev.txt`·lock), `.gitlab-ci.yml`, `commerce/tools/` | AI 검토 + 영향받는 역할을 MR에 @로 알린다. 검토하는 AI가 그 역할의 사용 코드까지 확인한다. 그 역할 사람의 확인은 기다리지 않는다. CI는 B의 PC에서 돌므로 `.gitlab-ci.yml`을 바꾸면 B는 늘 영향받는 역할이다 |
| 보호 집계·암호 코드(G4): FL_MODE=protected 보호 집계 코드, cryptography를 쓰는 코드, FL 보호 설정 기본값(`FLClientConfig`·`FL_MODE`·`FL_ENABLED`), g4 selfcheck | AI 검토 + 작성자와 다른 역할의 사람 한 명(C가 쓴 MR이면 A 또는 B)이 확인하고 Approve |
| lock(`commerce/requirements-lock.txt`) | AI 검토 + 작성자가 아닌 팀원 한 명이 자기 PC의 새 venv에 다시 설치해 게이트가 통과하는지 확인. CI는 B의 PC에서 같은 venv를 다시 쓰므로 이 확인을 대신하지 않는다 |
| 결정: 계약·모델 방향·보안 원칙·역할 분담·이 규칙을 바꾸는 결정. [결정 요약](../design/decisions.md)에 새 D를 만들거나 기존 D의 결론을 바꿈 | AI 검토 + 사람 각자가 그 MR의 Approve를 누름. 에이전트가 남의 동의를 대신하지 않는다. 기존 D에 수치·사실만 덧붙이는 것은 보통 MR이다 |

- 사람의 확인과 동의는 Approve 버튼이다(D0028, 2026-10-15). 그 사람이 직접 누르고, 동의 문구를 댓글로 적지 않는다. 마지막으로 내용을 바꾼 push보다 뒤에 누른 Approve만 유효하다(그 뒤 깨끗한 `main` 합치기는 괜찮다). 내용이 바뀌면 작성자가 다시 부탁하고 사람은 Revoke approval 후 다시 누른다. 이 규칙이 `main`에 병합되기 전에 남긴 동의·확인 댓글은 그대로 유효하고, 이 규칙을 넣는 MR(!78)부터 Approve로 받는다. GitLab이 작성자 계정의 자기 MR Approve를 막으면 그 작성자의 사람은 동의 댓글을 남긴다. 그 밖의 MR에서는 Approve가 필요 없다.
- 자기 검사는 검토가 아니다. 작성 세션이 자기 MR을 검토한 것은 AI 검토로 치지 않는다. 한 계정은 한 역할만 맡는다.
- 원자료(Dunnhumby·Instacart)에서 나온 결과표는 집계값만 쓴다(개별 행·실제 ID 없음). 작성자가 MR 체크리스트로 확인하고 AI 검토가 다시 본다. C가 따로 볼 필요는 없다([데이터](../design/data.md) §6).
- 병합 뒤라도 영향받는 역할이 문제를 말하면 담당이 고친다.
- [열린 항목](../design/open-questions.md)의 '이미 열린 구현 선택'(인코더 ID·예산 등), 사소한 구현 선택, 합의된 계약으로 되돌리는 버그 수정은 담당이 정하고 MR에 근거를 남긴다.

역할 사이에서 확인할 것:
- A ↔ B: 주문 이벤트·상품 전달·추천 호출과 응답, 평가 지표의 입력 형식
- B ↔ C: 모델 manifest·학습·가중치 전달·설치
- A ↔ C: 기동·환경변수·수명주기
- 공통 JSON 계약과 실행 환경: C가 조정한다. 바꾸면 세 역할 모두 영향받는 역할이다

## AI 검토

- 검토자는 그 MR을 쓴 에이전트가 아닌 다른 AI다. 다른 팀원의 에이전트이거나, 같은 사람이 새로 연 검토 전용 세션(작성 세션의 대화를 이어받지 않은 것)이면 된다.
- diff가 [AGENTS.md](../../AGENTS.md)의 규칙(데이터·결과 표시·결정)을 지키는지 본다. 계약·동작이 바뀌면 영향받는 역할의 사용 코드까지 본다. 전체 구현을 다시 이해하거나 대신 쓰지 않는다.
- 결과는 둘 중 하나로 한 번에 남긴다.
  - 문제가 없으면 MR 댓글 하나:

    ```text
    AI 검토: <검토한 계정·세션> · <확인한 커밋 SHA 앞 8자> · 문제 없음
    ```

  - 고칠 것이 있으면 **해결 가능한 thread 하나**에 모두 모아 보낸다. 지적마다 따로 thread를 만들지 않는다. 첫 줄은 `AI 검토: <검토한 계정·세션> · <SHA 앞 8자> · 고칠 것`이고 그 아래에 목록을 적는다. 위치는 `경로:줄`로 적는다. 막지 않는 취향·제안만 있으면 thread를 열지 않고 `문제 없음` 댓글 아래에 적는다. 웹에서는 Overview 탭 댓글 상자의 Start thread로 보낸다(diff 줄마다 단 댓글은 thread가 여러 개가 된다). CLI는 `glab api -X POST "projects/:id/merge_requests/<iid>/discussions" -f body="<내용>"`이다.
- 병합 조건은 **가장 최근 AI 검토 댓글**이 지금 HEAD(또는 그 뒤로 깨끗한 `main` 합치기만 있음)에 대해 `문제 없음`인 것이다. 앞의 검토가 `고칠 것`이었으면 그 뒤에 `문제 없음` 검토가 새로 있어야 한다.
- 고친 뒤에는 다시 AI 검토를 받는다. 같은 검토자가 아니어도 된다. 작성자가 `고쳤음` 같은 댓글을 따로 쓰지 않는다. 새 AI 검토 댓글의 SHA가 기록이다. 다시 검토하는 AI는 앞 thread의 항목이 고쳐졌는지 확인한다.
- **thread 해결.** 남이 연 thread를 해결할 때는 그 thread에 확인한 SHA 앞 8자를 적고 연 사람을 @로 알린 뒤 해결한다. 연 사람은 동의하지 않으면 다시 열 수 있다. 자기가 연 thread는 그냥 해결한다. 보통은 다시 검토한 AI가 고친 것을 확인하고 해결한다. CLI는 아래와 같다. 첫 줄은 thread의 `id`를 찾는 읽기이고, 나머지 두 줄이 쓰기 2회다.

  ```text
  glab api "projects/:id/merge_requests/<iid>/discussions"
  glab api -X POST "projects/:id/merge_requests/<iid>/discussions/<discussion_id>/notes" -f body="<SHA 앞 8자>에서 확인함 @<연 사람>"
  glab api -X PUT "projects/:id/merge_requests/<iid>/discussions/<discussion_id>" -F resolved=true
  ```

- 검토 뒤에 `main`을 합친 커밋만 더해졌으면 다시 받지 않는다. 충돌을 손으로 푼 `main` 합치기는 다시 받는다. 확인 방법은 '병합'의 명령이다.
- lock 확인 댓글에도 확인한 SHA 앞 8자를 적는다. 예: `lock 확인: <OS / Python> · <SHA 앞 8자> · 게이트 통과`.

## 문제 전달

- 병합된 코드의 문제나 별도 작업은 담당 계정에 할당한 이슈로 남긴다: 재현 / 기대·실제 동작 / 위반한 계약 / 막힌 작업.
- 사람의 결정이 필요하면 선택지·추천안·영향을 적고 그 부분만 보류한다.
- 담당이 없다고 다른 역할의 구현을 넘겨받지 않는다. 넘겨받는 것은 사람이 정한다. 합의된 계약의 stub으로 진행하고 실제 연결 검사가 남았다고 표시한다. 상대에 맞춰 계약이나 stub을 몰래 바꾸지 않는다. 침묵은 승인이 아니다.

## 병합

조건:
- Draft가 아니다.
- 파이프라인(`scaffold`)이 통과했다.
- 가장 최근 AI 검토 댓글이 `문제 없음`이고, 그 SHA가 지금 HEAD이거나 그 뒤로 깨끗한 `main` 합치기만 있다(아래 명령으로 확인).
- 해결되지 않은 thread가 없다.
- 해당하면 '누가 검토하나' 표의 확인이 있다: G4 사람의 Approve, lock 재설치 확인 댓글, D를 바꾸는 MR이면 사람 각자의 Approve. Approve는 MR 활동의 'approved this merge request' 시각이 마지막으로 내용을 바꾼 push보다 뒤여야 한다.

검토 뒤에 더해진 커밋을 확인한다.

```text
git fetch origin
git merge-base --is-ancestor <검토한 SHA> origin/<브랜치>
git log --first-parent --no-merges --format=%h <검토한 SHA>..origin/<브랜치>
git log --first-parent --merges --format=%h <검토한 SHA>..origin/<브랜치>
```

- 둘째 명령은 종료 코드 0이어야 한다(검토한 커밋이 브랜치 이력에 있다). PowerShell은 `$LASTEXITCODE`, bash는 `$?`로 본다.
- 셋째 명령의 결과가 비어 있어야 한다. 비어 있지 않으면 검토 뒤에 다른 커밋이 더해진 것이므로 다시 AI 검토를 받는다.
- 넷째 명령이 낸 merge 커밋 `<m>`마다 아래 두 명령을 실행한다. 첫 명령은 종료 코드 0(합친 쪽이 `main`이다), 둘째 명령은 출력 없음(Git이 자동으로 합친 결과 그대로이고, 충돌을 손으로 풀거나 다른 변경을 더하지 않았다)이어야 한다. 하나라도 어긋나면 다시 AI 검토를 받는다. `--remerge-diff`는 Git 2.36 이상에 있다.

```text
git merge-base --is-ancestor <m>^2 origin/main
git show --remerge-diff --format= <m>
```

모두 맞으면 병합한다.

```text
glab mr merge <iid> --auto-merge=false --sha <확인한 HEAD SHA>
```

- 병합은 작성자가 한다. 작성자가 MR에 `통과하면 병합해도 됨`이라고 적었으면 검토한 쪽이 해도 된다.
- `--auto-merge=false`를 늘 붙인다. `glab mr merge`는 파이프라인이 돌고 있으면 기본으로 자동 병합을 예약한다. 검토 전에는 자동 병합도 예약하지 않는다. 파이프라인이 아직 돌고 있거나 대기 중이면 기다렸다가(조회는 10분 이상 간격) 다시 실행한다.
- `--sha`는 확인한 HEAD를 고정한다. 그 뒤에 새 커밋이 올라오면 병합되지 않는다. 대화형 확인을 넘길 수 없으면 `--yes`를 더한다.
- 병합 방식은 Merge commit이다(semi-linear·fast-forward가 아니다). GitLab이 브랜치를 최신 `main`에 맞추라고 요구하지 않으므로 rebase가 필요 없다. squash와 rebase는 쓰지 않는다. `glab mr rebase`와 웹의 Rebase 버튼도 쓰지 않는다.
- 병합을 연달아 하지 않는다('GitLab 쓰기 간격').
- `main`에 병합되면 파이프라인이 다시 돌고, 미러가 GitHub `main`에 복사한다. 파이프라인이 실패하면 원인 MR의 담당이 바로 고치거나 revert MR을 연다. runner가 없어 stuck으로 끝난 실패는 예외다(아래 'CI runner'). runner가 켜진 뒤 Build > Pipelines에서 실패한 그 `main` 파이프라인을 열어 job을 Retry한다(`glab ci retry <job-id>`). 같은 화면의 New pipeline은 workflow 규칙에 막힌다.
- `main` 직접 push, force push, 공개 이력 rebase·amend, 보호 우회, 알 수 없는 변경을 지우는 `reset --hard`·`clean -fd`를 하지 않는다. 다른 담당의 브랜치에 push하지 않는다. MR 화면의 Apply suggestion·Rebase·Resolve conflicts 버튼도 남의 브랜치에 커밋을 만들므로 누르지 않는다.

## main을 합칠 때

브랜치를 늘 최신 `main`에 맞출 필요는 없다. 다음 경우에만 자기 브랜치에서 `git merge origin/main`을 하고 push한다.
- 충돌이 날 때
- 이 MR이나 그 사이의 `main`이 계약·lock·CI(`.gitlab-ci.yml`)·검사 도구(`commerce/tools/`)를 바꿨을 때
- 이 MR이 의존하는 MR이 병합됐을 때(아래 '의존 MR 쌓기')

rebase로 공개 이력을 다시 쓰지 않는다. `main`에서 온 변경만 더한 것은 다시 검토받지 않는다. 충돌을 손으로 푼 `main` 합치기는 손으로 고친 부분을 아무도 보지 않았으므로 다시 AI 검토를 받는다. GitHub에서 main 합치기 69번 가운데 55%는 main 쪽과 겹치는 파일이 없었다.

## 해당할 때만

**의존 MR 쌓기.** 아직 병합되지 않은 MR 위에서 일해야 하면 그 MR 브랜치에서 분기하되 target은 `main`으로 두고 Draft로 연다. 본문에 `Depends on !N`을 적는다. 한 단계까지만 쌓는다. 의존 MR이 병합되면 `git merge origin/main`으로 diff에 자기 변경만 남긴 뒤 Ready로 바꾼다. 의존 MR보다 먼저 병합하지 않는다.

**계약 변경.** schema·함수·반환 타입·오류·모델 버전 변경은 생산자·소비자 영향, fixture, 동작 설명을 함께 올린다. optional 필드 추가도 strict v1에서 자동 호환이 아니다. 기존 경로를 깨면 호환 전환이나 MR 순서를 먼저 정한다. 한 MR에 두 소유자의 변경이 꼭 필요하면 각자 자기 부분을 쓴다. C의 조정은 남의 구현을 대신 고칠 권한이 아니다.

**충돌과 회귀.** 자기 범위의 충돌은 담당이 해결하고 다시 검사한다. 다른 소유자 구현의 충돌은 그 담당에게 넘기고, 어느 동작을 택할지 미정이면 사람에게 올린다. 통합 회귀는 원인 MR·재현·담당을 기록하고 담당이 수정 MR이나 revert MR로 복구한다.

**원자료·비밀을 push했을 때.** 파일을 지우는 커밋을 더해도 브랜치 이력에 남고, 병합하면 `main` 이력을 거쳐 공개 GitHub에 복사된다. 그래서 그 MR은 병합하지 않는다. `origin/main`에서 새 브랜치를 만들어 그 파일을 뺀 변경만 옮기고 새 MR을 연다. 사람에게 바로 알려 옛 브랜치를 지우고 MR을 닫게 한다(브랜치를 지워도 MR diff에 남으므로 필요하면 Owner가 그 MR을 지운다). 비밀이었으면 사람이 그 토큰·키를 폐기한다. 에이전트는 force push로 이력을 고치지 않는다. policy 게이트는 MR 범위에서 추가됐다 지운 파일도 잡는다.

## GitLab 쓰기 간격

GitHub에서 팀 계정 셋이 자동화로 오인돼 숨겨졌다. 짧은 시간에 몰린 쓰기가 원인으로 보인다. GitLab도 기준을 공개하지 않고 대량 활동을 막는다. 아래 숫자는 GitLab이 정한 값이 아니라 여유를 둔 팀 규칙이다.

- 쓰기는 push, 브랜치·MR·이슈 생성, 댓글, 승인, 병합, 라벨·담당자·검토자 변경, thread 해결을 모두 말한다.
- 한 번에 하나씩 하고, 앞의 결과를 확인한 뒤 다음 쓰기를 한다. 사이에 1분 이상 두고, 계정당 시간당 20번 이하로 한다.
- 만든 지 30일이 안 된 계정은 3분 이상 두고 시간당 10번 이하로 한다. 이전 직후에는 모든 계정이 새 계정이므로 이 기준이 실제 규칙이다.
- 리뷰 지적은 모아서 한 번에 보낸다. MR·브랜치를 미리 여러 개 만들어 두지 않는다. 브랜치는 MR을 열 때 push한다. 병합도 연달아 하지 않는다.
- 같은 상태 조회(`glab mr list`, `glab ci status` 등)를 10분보다 자주 반복하지 않는다. 실시간 감시 옵션이나 반복 조회 루프를 쓰지 않는다.
- 실패한 쓰기는 한 번만 다시 시도한다. 또 실패하거나 HTTP 429가 오면 멈추고 사람에게 알린다.
- CAPTCHA, 차단, 본인 확인 요구(GitLab 본인 확인 화면 포함)가 보이면 에이전트는 멈추고 사람에게 알린다. 사람이 처리한다. 에이전트는 CAPTCHA를 풀지 않는다.
- 계정 만들기·토큰 발급·로그인(`glab auth login`)은 사람이 한다. 한 사람에 한 계정이다. 에이전트는 토큰 값을 보거나 옮기지 않는다.

## CI와 저장소 설정

GitLab Free가 강제하는 것은 세 가지다. 사람이 설정한다.
- `main` 보호: Allowed to push and merge = No one, Allowed to merge = Maintainers(Owner 포함), Allowed to force push = 끔.
- 파이프라인 통과: Pipelines must succeed 켬, Skipped pipelines are considered successful 끔. 파이프라인은 `.gitlab-ci.yml`의 job `scaffold`다. lock을 설치하고 gate contracts·scaffold·docs·policy·business, smoke 실행, `commerce/tools` 단위 테스트를 차례로 돌린다. target이 `main`인 MR과 `main` push에서 돈다.
- thread 해결: All threads must be resolved 켬.

병합 설정: Merge method = Merge commit(semi-linear·fast-forward가 아니다. 브랜치를 최신으로 맞추라고 요구하지 않아 rebase가 필요 없다), Squash commits when merging = Do not allow, Delete source branch 기본 켬, Auto-cancel redundant pipelines 켬.

그룹과 멤버: 그룹은 비공개다. A·B·C 세 사람 모두 Owner다. 한 계정이 막혀도 다른 두 사람이 관리할 수 있다. 아래 runner 때문에 멤버는 팀 세 사람만 둔다.

**CI runner.** 파이프라인은 B의 PC(Windows 11, Docker 없음)에 등록한 GitLab Runner로 돈다. shell 실행기·PowerShell이고 태그는 `jyg-pc`다. runner는 B의 사용자 계정으로, 관리자 권한(UAC 승격) 없이 실행한다. GitLab이 제공하는 instance runner는 끈다. 그래서 무료 월 400분을 쓰지 않는다(GitHub 실측으로는 월 1,000분 이상 필요할 수 있었다, 추정).
- PC가 꺼져 있으면 파이프라인은 대기했다가 PC가 켜지면 돈다. 그동안은 병합할 수 없다. 급하면 B에게 알린다.
- 대기가 길면(약 1시간) GitLab이 job을 실패로 끝낸다(`stuck_or_timeout_failure`, `stuck_pending_no_matching_runners` 등). 도는 중에 runner가 꺼져도 실패로 끝난다. 이것은 코드 문제가 아니다. 되돌리거나 고치지 말고, runner가 켜진 뒤 한 번 다시 실행한다(쓰기 1번). MR은 작성자가 MR의 Pipelines 탭에서 Run pipeline을, `main`은 병합한 사람이 Build > Pipelines에서 실패한 파이프라인의 job을 Retry한다(New pipeline은 workflow 규칙에 막힌다).
- 패키지는 runner의 영구 venv에 lock을 설치해 다시 쓴다(torch를 매번 새로 받지 않으려고). 그래서 CI 통과는 새 venv에 lock을 설치해 본 확인이 아니다('누가 검토하나'의 lock 행).
- **보안.** 팀원 MR의 CI 코드(`.gitlab-ci.yml`과 그것이 실행하는 게이트·테스트·스크립트)가 검토 전에 B의 PC에서 B의 사용자 권한으로 실행된다. 그래서 멤버는 팀 세 사람만 두고, checkout 밖에 있는 B의 파일(원자료·토큰 등)을 읽거나 무언가를 밖으로 올려 보내는 코드를 CI에 넣지 않는다. runner 등록·토큰·설정은 B가 한다.

**GitHub 미러(최종 제출).** 최종 제출은 공개 GitHub 저장소 CSID-DGU/2026-1-CECD1-3-JeonYeoGyeong-11이다. GitLab 프로젝트의 push mirror가 보호 브랜치만, 곧 `main`만 GitHub `main`에 복사한다. 이를 위해 사람이 GitHub `main` 보호를 풀고, 미러용 GitHub 토큰(이 저장소만, 쓰기)을 GitLab 미러 설정에 넣는다. GitHub에는 아무도 직접 push하거나 PR을 열지 않는다. GitHub 쪽이 갈라지면 미러가 실패한다.

팀 약속(GitLab Free가 강제하지 않음): AI 검토 댓글, G4 사람 Approve, lock 재설치 확인, D 동의 Approve, `--sha` 고정과 검토 전 자동 병합 금지, main을 합칠 때, 쓰기 간격. Free에는 필수 승인과 CODEOWNERS 강제가 없다. 파이프라인이 초록이어도 이것들이 지켜졌다는 증거가 아니므로 병합하는 에이전트가 확인한다.

**설정은 사람만 바꾼다.** Maintainer와 Owner는 보호를 풀 수 있고(GitHub의 enforce_admins 같은 설정이 없다), 에이전트는 사람의 토큰으로 움직인다. 그래서 저장소·그룹 설정(보호 브랜치, 병합 조건, 멤버, 공개 여부, 미러, runner)은 사람이 웹에서 바꾼다. 에이전트는 설정 API를 부르지 않는다(`glab api`로 프로젝트·보호 브랜치·병합·미러 설정을 바꾸는 요청 포함). GitLab 본인 확인 화면이 나오면 에이전트는 멈추고 사람이 처리한다. 설정이나 CI를 바꾸면 이 절을 같은 MR에서 고친다. 설정값을 읽는 것만으로 강제된다고 적지 않고, 시험 MR로 실제로 막히는지 확인한다. 확인한 것(2026-10-14): `.gitlab-ci.yml`이 없는 브랜치의 MR(!75·!76)은 파이프라인이 없어 GitLab이 병합 불가(`ci_must_pass`)로 막았다.

검사가 실패하면 담당이 원인을 고친다. 게이트를 우회하거나 통과 조건을 느슨하게 만들지 않고, 정책을 바꿔야 할 때만 사람이 정한다. 원자료·고객별 배정표·전처리 이벤트·DB·실행 기록·인증 정보·로컬 보관 파일은 올리지 않는다. 학습된 모델은 `commerce/models/releases/<model_version>/`에만, Instacart 2017로 FL 학습한 공통 base만 둔다(AGENTS.md 규칙 C).
